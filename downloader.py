# -*- coding: utf-8 -*-
"""
核心下载模块
- 优先通过开放获取API（Europe PMC / OpenAlex / Unpaywall / Semantic Scholar）查找PDF
- 支持中文期刊（CNKI/万方/维普/期刊官网）下载
- 使用 curl_cffi 绕过TLS指纹反爬（Wiley/Elsevier/Oxford等）
- 支持多源URL模板顺序尝试
- 自动重试、断点续传、速度限制、代理支持
- 安全检查（不跳转危险页面）
"""

import os
import re
import sys
import json
import time
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from bs4 import BeautifulSoup
from urllib.parse import urljoin, quote, urlparse
from config import DEFAULT_HEADERS, get_cache_dir, LOGIN_REQUIRED_SITES

# ── 修复：curl_cffi/libcurl 不支持中文路径，将CA证书复制到无中文路径 ──
def _fix_ca_bundle():
    """将certifi的CA证书复制到临时目录（无中文路径），设置环境变量"""
    try:
        import certifi
        ca_src = certifi.where()
        ca_dst = os.path.join(tempfile.gettempdir(), "doi_downloader_cacert.pem")
        # 如果目标不存在或源文件更新，则复制
        need_copy = True
        if os.path.exists(ca_dst):
            try:
                if os.path.getmtime(ca_dst) >= os.path.getmtime(ca_src):
                    need_copy = False
            except OSError:
                pass
        if need_copy:
            shutil.copy2(ca_src, ca_dst)
        os.environ["CURL_CA_BUNDLE"] = ca_dst
        os.environ["REQUESTS_CA_BUNDLE"] = ca_dst
    except Exception:
        pass

_fix_ca_bundle()

# ── 优先使用 curl_cffi 绕过TLS指纹反爬，不可用时回退到 requests ──
try:
    from curl_cffi import requests as curl_requests
    _HAS_CURL_CFFI = True
except ImportError:
    import requests as curl_requests
    _HAS_CURL_CFFI = False

# 保留 requests 用于异常类型判断
try:
    import requests as _std_requests
except ImportError:
    _std_requests = None


# ── 域名级熔断：同一域名在本进程内反复超时/被拒后快速跳过，避免每篇DOI重复等待 ──
_DOMAIN_LOCK = threading.Lock()
# domain -> {"net": int, "deny": int, "open_until": float}
_DOMAIN_HEALTH = {}
_DOMAIN_NET_THRESHOLD = 3      # 网络层失败(超时/连接/DNS/SSL)3次后短时熔断
_DOMAIN_DENY_THRESHOLD = 3     # 403/429/反爬页3次后熔断更久
_DOMAIN_TTL_NET = 300          # 网络熔断5分钟
_DOMAIN_TTL_DENY = 1200        # 反爬熔断20分钟
# 高价值OA/CDN域名：即使偶发超时也不做网络熔断（避免误伤慢但可用的源）
_DOMAIN_NET_WHITELIST = frozenset([
    'link.springer.com', 'mdpi-res.com', 'www.mdpi.com', 'www.frontiersin.org',
    'journals.plos.org', 'www.nature.com', 'europepmc.org',
    'www.ebi.ac.uk', 'pmc.ncbi.nlm.nih.gov', 'www.ncbi.nlm.nih.gov',
    'api.openalex.org', 'api.unpaywall.org', 'api.crossref.org', 'doi.org',
    'www.scielo.br', 'www.ncbi.nlm.nih.gov', 'cdn.elifesciences.org',
])


def _domain_of(url):
    try:
        return (urlparse(url).netloc or '').lower()
    except Exception:
        return ''


def domain_circuit_open(url):
    """该域名是否处于熔断打开状态（应直接跳过请求）"""
    d = _domain_of(url)
    if not d:
        return False
    with _DOMAIN_LOCK:
        h = _DOMAIN_HEALTH.get(d)
        return bool(h and h.get('open_until', 0) > time.time())


def record_domain_outcome(url, kind):
    """记录域名请求结果。kind: ok / net / deny / notfound"""
    d = _domain_of(url)
    if not d:
        return
    now = time.time()
    with _DOMAIN_LOCK:
        h = _DOMAIN_HEALTH.setdefault(d, {"net": 0, "deny": 0, "open_until": 0.0})
        if kind == "ok":
            h["net"] = 0
            h["deny"] = 0
            h["open_until"] = 0.0
        elif kind == "net":
            if d in _DOMAIN_NET_WHITELIST:
                return
            h["net"] += 1
            if h["net"] >= _DOMAIN_NET_THRESHOLD:
                h["open_until"] = now + _DOMAIN_TTL_NET
        elif kind == "deny":
            h["deny"] += 1
            if h["deny"] >= _DOMAIN_DENY_THRESHOLD:
                h["open_until"] = now + _DOMAIN_TTL_DENY
        # notfound(404) 是文章级结果，不熔断域名


# 闭源文献可安全跳过的 OA 出版商/索引/高校机构库主机特征
_OA_ONLY_KEYWORDS = (
    'europepmc', 'frontiersin', 'mdpi', 'nature.com', 'arxiv', 'biorxiv', 'medrxiv',
    'ncbi.nlm.nih', 'plos.org', 'pnas.org', 'elifesciences', 'hindawi', 'degruyter',
    'iopscience', 'journals.asm', 'chemrxiv', 'biologists.com', 'preprints.org',
    'core.ac.uk', 'openaire', 'base-search', 'zenodo', 'figshare', 'datadryad',
    'osf.io', 'hal.science', 'scielo', 'redalyc', 'ajol.info',
    '.edu', '.ac.uk', '.edu.au', '.ac.nz', '.ac.jp', '.ac.kr', '.edu.cn',
)


def _is_oa_only_host(host):
    h = (host or '').lower()
    return any(k in h for k in _OA_ONLY_KEYWORDS)


def _is_bare_doi_redirect(url):
    """doi.org 链接只是跳转页，不是直接PDF，不应作为OA直链下载"""
    d = _domain_of(url)
    return d in ('doi.org', 'dx.doi.org')


def _norm_pdf_url(url):
    """规范化PDF URL用于去重（去fragment、末尾斜杠，host小写）"""
    try:
        p = urlparse(url)
        host = (p.netloc or '').lower()
        path = (p.path or '').rstrip('/')
        return f"{host}{path}?{p.query}" if p.query else f"{host}{path}"
    except Exception:
        return (url or '').rstrip('/')


def clean_doi(raw):
    """从任意文本/URL中提取标准DOI（与gui.py中相同）"""
    if not raw:
        return ""
    raw = str(raw).strip()
    # 统一Unicode连字符/破折号为ASCII连字符
    raw = _normalize_hyphens(raw)
    m = re.search(r'(?:doi\.org/|dx\.doi\.org/|doi[:\s]*)(10\.\d{4,9}/\S+)', raw, re.I)
    if m:
        return _strip_doi_suffix(m.group(1))
    m = re.search(r'(10\.\d{4,9}/\S+)', raw)
    if m:
        return _strip_doi_suffix(m.group(1))
    c = raw
    for prefix in ("https://doi.org/", "http://doi.org/",
                   "https://dx.doi.org/", "http://dx.doi.org/",
                   "doi:", "DOI:", "DOI："):
        c = c.replace(prefix, "")
    c = c.strip()
    if re.match(r'^0\.\d{4,9}/', c):
        c = '1' + c
    return _strip_doi_suffix(c)

def _normalize_hyphens(s):
    """将各种Unicode连字符/破折号统一为ASCII连字符"""
    for ch in ('\u2010', '\u2011', '\u2012', '\u2013', '\u2014', '\u2015',
               '\u2212', '\uFE63', '\uFF0D'):
        s = s.replace(ch, '-')
    return s

def _strip_doi_suffix(doi):
    """智能去除DOI首尾的标点符号，保留配对括号"""
    doi = doi.strip()
    while doi and doi[0] in '([{（【《':
        doi = doi[1:].lstrip()
    while doi and doi[-1] in '.,;:，。；：、([{（【《)]）】》"\'':
        if doi[-1] in ')]）】》':
            close_ch = doi[-1]
            open_map = {')': '(', ']': '[', '）': '（', '】': '【', '》': '《'}
            open_pair = open_map.get(close_ch)
            if open_pair and open_pair in doi:
                break
        doi = doi[:-1]
    return doi


class DownloadResult:
    """单个DOI的下载结果"""
    def __init__(self, doi):
        self.doi = doi
        self.success = False
        self.filepath = ""
        self.title = ""
        self.authors = ""
        self.year = ""
        self.journal = ""
        self.error = ""
        self.source_used = ""
        self.file_size = 0
        self.landing_url = ""


class DOIDownloader:
    """
    DOI文献下载器
    用法：
        dl = DOIDownloader(sources, settings)
        result = dl.download("10.1038/s41586-020-2649-2")
    """

    def __init__(self, sources, settings, progress_callback=None, log_callback=None):
        self.sources = sources
        self.settings = settings
        self.progress_cb = progress_callback
        self.log_cb = log_callback
        self._stop_flag = threading.Event()
        self._pause_flag = threading.Event()

        # 使用 curl_cffi 模拟Chrome浏览器绕过TLS指纹反爬
        if _HAS_CURL_CFFI:
            self.session = curl_requests.Session(impersonate="chrome120")
        else:
            self.session = curl_requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

        proxy = settings.get("proxy", "")
        self.proxies = {"http": proxy, "https": proxy} if proxy else {}
        if proxy:
            self.session.proxies = self.proxies

        os.makedirs(get_cache_dir(), exist_ok=True)

    def stop(self):
        self._stop_flag.set()

    def close(self):
        """Release HTTP connection pools after a batch finishes."""
        try:
            self.session.close()
        except Exception:
            pass

    def pause(self):
        self._pause_flag.set()

    def resume(self):
        self._pause_flag.clear()

    def _wait_if_paused(self):
        while self._pause_flag.is_set() and not self._stop_flag.is_set():
            time.sleep(0.5)

    def _log(self, msg, level="info"):
        if self.log_cb:
            self.log_cb(msg, level)

    def _safe_filename(self, name):
        # 去除HTML标签（Crossref标题可能含<i></i><sub></sub>等）
        name = re.sub(r'<[^>]+>', '', name)
        # 统一Unicode连字符/破折号为ASCII连字符
        for _ch in ('\u2010','\u2011','\u2012','\u2013','\u2014','\u2015','\u2212','\uFE63','\uFF0D'):
            name = name.replace(_ch, '-')
        # 替换Windows非法字符和控制字符（换行、制表符等）
        name = re.sub(r'[\\/:*?"<>|\r\n\t]', ' ', name)
        # 合并多个空格
        name = re.sub(r'\s+', ' ', name)
        # 清理括号内多余空格：( xxx ) → (xxx)
        name = re.sub(r'([\(\[])\s+', r'\1', name)
        name = re.sub(r'\s+([\)\]])', r'\1', name)
        name = name.strip('. ')
        return name[:200] if name else "untitled"

    # ── OA API 查找 ──────────────────────────────────
    def _find_oa_pdf_europepmc(self, doi):
        """通过 Europe PMC API 查找开放获取PDF"""
        try:
            r = self.session.get(
                "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
                params={"query": f"DOI:{doi}", "format": "json", "pageSize": 5},
                timeout=8,
            )
            if r.status_code != 200:
                return None, None
            results = r.json().get("resultList", {}).get("result", [])
            for res in results:
                pmcid = res.get("pmcid", "")
                if pmcid:
                    pdf_url = f"https://europepmc.org/articles/{pmcid}?pdf=render"
                    return pdf_url, f"Europe PMC ({pmcid})"
        except Exception:
            pass
        return None, None

    def _find_oa_pdf_openalex(self, doi):
        """通过 OpenAlex API 查找OA PDF，同时缓存OA状态。
        优先返回机构库PDF（repository），因为出版社链接可能403。
        """
        try:
            r = self.session.get(
                f"https://api.openalex.org/works/https://doi.org/{quote(doi, safe='/')}",
                timeout=15,
                headers={"Accept": "application/json"},
            )
            if r.status_code != 200:
                return None, None
            data = r.json()
            # 缓存OA状态供后续判断使用
            oa = data.get("open_access", {})
            self._oa_status_cache = "oa" if (oa.get("is_oa") or oa.get("any_repository_has_fulltext")) else "closed"

            # 收集所有locations中的PDF链接，按优先级排序
            repo_pdfs = []   # 机构库PDF（优先，通常无反爬）
            pub_pdfs = []    # 出版社PDF（可能403）
            other_pdfs = []  # 其他

            # 已知会403的出版社域名（降低优先级）
            BLOCKED_DOMAINS = ('onlinelibrary.wiley.com', 'apsjournals.apsnet.org',
                               'www.science.org', 'www.sciencedirect.com',
                               'link.springer.com', 'www.tandfonline.com',
                               'pubs.acs.org', 'www.pnas.org')

            all_locations = []
            if data.get("best_oa_location"):
                all_locations.append(data["best_oa_location"])
            for loc in data.get("oa_locations", []):
                if loc and loc not in all_locations:
                    all_locations.append(loc)
            for loc in data.get("locations", []):
                if loc and loc not in all_locations:
                    all_locations.append(loc)

            for loc in all_locations:
                pdf_url = loc.get("pdf_url") or ""
                if not pdf_url:
                    continue
                host_type = loc.get("host_type", "")
                url_lower = pdf_url.lower()
                is_blocked = any(d in url_lower for d in BLOCKED_DOMAINS)
                if host_type == "repository" and not is_blocked:
                    repo_pdfs.append((pdf_url, loc.get("repository_name", "机构库")))
                elif is_blocked:
                    pub_pdfs.append((pdf_url, host_type or "publisher"))
                else:
                    other_pdfs.append((pdf_url, host_type or "OA"))

            # 缓存所有候选URL供download方法在首个失败后尝试
            self._oa_extra_urls = []
            for url, host in repo_pdfs[1:]:
                self._oa_extra_urls.append((url, f"OpenAlex ({host})"))
            for url, host in other_pdfs:
                self._oa_extra_urls.append((url, f"OpenAlex ({host})"))
            for url, host in pub_pdfs:
                self._oa_extra_urls.append((url, f"OpenAlex ({host})"))

            # 返回优先级最高的
            if repo_pdfs:
                return repo_pdfs[0][0], f"OpenAlex ({repo_pdfs[0][1]})"
            if other_pdfs:
                return other_pdfs[0][0], f"OpenAlex ({other_pdfs[0][1]})"
            if pub_pdfs:
                return pub_pdfs[0][0], f"OpenAlex ({pub_pdfs[0][1]})"
        except Exception:
            pass
        return None, None

    def _quick_oa_check(self, doi):
        """快速检测DOI是否为开放获取。返回 'oa' / 'closed' / 'unknown'"""
        try:
            r = self.session.get(
                f"https://api.openalex.org/works/https://doi.org/{quote(doi, safe='/')}",
                timeout=15,
                headers={"Accept": "application/json"},
            )
            if r.status_code != 200:
                return "unknown"
            data = r.json()
            oa = data.get("open_access", {})
            if oa.get("is_oa") or oa.get("any_repository_has_fulltext"):
                return "oa"
            for loc in data.get("locations", []):
                if loc.get("pdf_url") and loc.get("is_oa"):
                    return "oa"
            return "closed"
        except Exception:
            return "unknown"

    def _find_oa_pdf_unpaywall(self, doi):
        """通过 Unpaywall API 查找OA PDF，优先机构库"""
        try:
            r = self.session.get(
                f"https://api.unpaywall.org/v2/{quote(doi, safe='/')}",
                params={"email": "researcher@example.com"},
                timeout=15,
            )
            if r.status_code != 200:
                return None, None
            data = r.json()
            if not data.get("is_oa"):
                return None, None

            BLOCKED_DOMAINS = ('onlinelibrary.wiley.com', 'apsjournals.apsnet.org',
                               'www.science.org', 'www.sciencedirect.com',
                               'link.springer.com', 'www.tandfonline.com',
                               'pubs.acs.org', 'www.pnas.org')

            repo_urls = []
            other_urls = []
            blocked_urls = []

            all_locs = []
            if data.get("best_oa_location"):
                all_locs.append(data["best_oa_location"])
            for loc in data.get("oa_locations", []):
                if loc and loc not in all_locs:
                    all_locs.append(loc)

            for loc in all_locs:
                u = loc.get("url_for_pdf") or loc.get("url")
                if not u:
                    continue
                host_type = loc.get("host_type", "")
                url_lower = u.lower()
                is_blocked = any(d in url_lower for d in BLOCKED_DOMAINS)
                if host_type == "repository" and not is_blocked:
                    repo_urls.append((u, loc.get("repository_institution", "机构库")))
                elif is_blocked:
                    blocked_urls.append((u, host_type))
                else:
                    other_urls.append((u, host_type or "OA"))

            # 同步到备用URL列表
            if hasattr(self, '_oa_extra_urls'):
                for u, h in repo_urls[1:] + other_urls + blocked_urls:
                    self._oa_extra_urls.append((u, f"Unpaywall ({h})"))

            if repo_urls:
                return repo_urls[0][0], f"Unpaywall ({repo_urls[0][1]})"
            if other_urls:
                return other_urls[0][0], f"Unpaywall ({other_urls[0][1]})"
            if blocked_urls:
                return blocked_urls[0][0], f"Unpaywall ({blocked_urls[0][1]})"
        except Exception:
            pass
        return None, None

    def _find_oa_pdf_semanticscholar(self, doi):
        """通过 Semantic Scholar API 查找OA PDF"""
        try:
            r = self.session.get(
                f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(doi, safe='/')}",
                params={"fields": "openAccessPdf,isOpenAccess,title"},
                timeout=15,
            )
            if r.status_code != 200:
                return None, None
            data = r.json()
            oa_pdf = data.get("openAccessPdf") or {}
            pdf_url = oa_pdf.get("url", "")
            if pdf_url:
                return pdf_url, "Semantic Scholar"
        except Exception:
            pass
        return None, None

    def _find_oa_pdf_doaj(self, doi):
        """通过 DOAJ API 查找OA PDF（无需API key）"""
        try:
            r = self.session.get(
                f"https://doaj.org/api/search/articles/{quote(doi, safe='/')}",
                params={"pageSize": 1},
                timeout=15,
            )
            if r.status_code != 200:
                return None, None
            data = r.json()
            results = data.get("results", [])
            if not results:
                return None, None
            bibjson = results[0].get("bibjson", {})
            # DOAJ链接中找PDF
            for link in bibjson.get("link", []):
                url = link.get("url", "")
                if url and (".pdf" in url.lower() or link.get("type", "").lower() == "application/pdf"):
                    return url, "DOAJ"
            # 也检查fulltext
            for link in bibjson.get("link", []):
                url = link.get("url", "")
                if url and "fulltext" in link.get("type", "").lower():
                    return url, "DOAJ"
        except Exception:
            pass
        return None, None

    # ── MDPI CDN 直连 ──────────────────────────────────
    # MDPI DOI格式: 10.3390/{abbrev}{volume}{issue:02d}{article:04d}
    # CDN格式: https://mdpi-res.com/d_attachment/{journal}/{journal}-{vol}-{art:05d}/article_deploy/{journal}-{vol}-{art:05d}.pdf
    _MDPI_JOURNAL_MAP = {
        'nu': 'nutrients', 'foods': 'foods', 'plants': 'plants',
        'antiox': 'antioxidants', 'ijms': 'ijms', 'molecules': 'molecules',
        'marinedrugs': 'marinedrugs', 'pathogens': 'pathogens',
        'microorganisms': 'microorganisms', 'toxins': 'toxins',
        'met': 'metabolites', 'agronomy': 'agronomy', 'agriculture': 'agriculture',
        'horticulturae': 'horticulturae', 'biomedicines': 'biomedicines',
        'jcm': 'jcm', 'applsci': 'applsci', 'sensors': 'sensors',
        'energies': 'energies', 'materials': 'materials', 'crystals': 'crystals',
        'nanomaterials': 'nanomaterials', 'pharmaceutics': 'pharmaceutics',
        'vaccines': 'vaccines', 'cancers': 'cancers', 'cells': 'cells',
        'genes': 'genes', 'life': 'life', 'fermentation': 'fermentation',
        'dairy': 'dairy', 'nutrients': 'nutrients', 'biomimetics': 'biomimetics',
        'membranes': 'membranes', 'polymers': 'polymers', 'separations': 'separations',
        'processes': 'processes', 'sustainability': 'sustainability',
        'land': 'land', 'water': 'water', 'forests': 'forests',
        'insects': 'insects', 'animals': 'animals', 'vetsci': 'vetsci',
        'beverages': 'beverages', 'gels': 'gels', 'colloids': 'colloids',
        'fluids': 'fluids', 'magnetochemistry': 'magnetochemistry',
        'chemosensors': 'chemosensors', 'biosensors': 'biosensors',
        'electronics': 'electronics', 'photonics': 'photonics',
        'machines': 'machines', 'robotics': 'robotics', 'symmetry': 'symmetry',
        'entropy': 'entropy', 'universe': 'universe', 'galaxies': 'galaxies',
        'minerals': 'minerals', 'metals': 'metals', 'alloys': 'alloys',
        'corros': 'corros', 'coatings': 'coatings', 'lubricants': 'lubricants',
        'catalysts': 'catalysts', 'surfaces': 'surfaces', 'textiles': 'textiles',
        'fibers': 'fibers', 'jcs': 'jcs', 'jof': 'jof', 'joitmc': 'joitmc',
        'jta': 'jta', 'jzbg': 'jzbg', 'jmp': 'jmp', 'jmse': 'jmse',
        'jcs': 'jcs', 'jerph': 'jerph', 'ijerph': 'ijerph',
        'education': 'education', 'societies': 'societies', 'humanities': 'humanities',
        'religions': 'religions', 'arts': 'arts', 'languages': 'languages',
        'heritage': 'heritage', 'historicenv': 'historicenv',
        'buildings': 'buildings', 'infrastructures': 'infrastructures',
        'smartcities': 'smartcities', 'urban': 'urban', 'planning': 'planning',
        'adm': 'adm', 'laws': 'laws', 'economies': 'economies',
        'accounting': 'accounting', 'risks': 'risks', 'fintech': 'fintech',
        'jrfm': 'jrfm', 'ijfs': 'ijfs', 'beverages': 'beverages',
        'gastroent': 'gastroent', 'diseases': 'diseases', 'medicina': 'medicina',
        'medsci': 'medsci', 'diagnostics': 'diagnostics', 'clinpract': 'clinpract',
        'nursing': 'nursing', 'dentistry': 'dentistry', 'pharmacy': 'pharmacy',
        'children': 'children', 'neonat': 'neonat', 'reprod': 'reprod',
        'obgyn': 'obgyn', 'andrology': 'andrology', 'geriatrics': 'geriatrics',
        'psych': 'psych', 'brainsci': 'brainsci', 'neuroglia': 'neuroglia',
        'vision': 'vision', 'audiolres': 'audiolres', 'surgery': 'surgery',
        'orthopedics': 'orthopedics', 'traumacare': 'traumacare',
        'anesthesiology': 'anesthesiology', 'emergency': 'emergency',
        'ncrna': 'ncrna', 'epigenomes': 'epigenomes', 'proteomes': 'proteomes',
        'metabolites': 'metabolites', 'bioengineering': 'bioengineering',
        'bio': 'bio', 'biomass': 'biomass', 'biochip': 'biochip',
        'biomechanics': 'biomechanics', 'bme': 'bme', 'diagnostics': 'diagnostics',
        'medicines': 'medicines', 'reports': 'reports', 'data': 'data',
        'stats': 'stats', 'computation': 'computation', 'algorithms': 'algorithms',
        'information': 'information', 'systems': 'systems', 'signals': 'signals',
        'network': 'network', 'cyber': 'cyber', 'sec': 'sec',
        'cryptography': 'cryptography', 'future': 'future', 'ai': 'ai',
        'ml': 'ml', 'bdcc': 'bdcc', 'make': 'make', 'designs': 'designs',
        'inventions': 'inventions', 'patent': 'patent', 'standards': 'standards',
        'procurement': 'procurement', 'logistics': 'logistics', 'supplychain': 'supplychain',
        'tourism': 'tourism', 'hospitality': 'hospitality', 'adm': 'adm',
        'publishing': 'publishing', 'lex': 'lex', 'merits': 'merits',
        'qubs': 'qubs', 'quantum': 'quantum', 'atoms': 'atoms',
        'condensedmatter': 'condensedmatter', 'particles': 'particles',
        'physics': 'physics', 'appmech': 'appmech', 'fluids': 'fluids',
        'acoustics': 'acoustics', 'optics': 'optics', 'climate': 'climate',
        'atmosphere': 'atmosphere', 'weather': 'weather', 'geosciences': 'geosciences',
        'geomatics': 'geomatics', 'geographies': 'geographies', 'maps': 'maps',
        'resources': 'resources', 'recycling': 'recycling', 'pollutants': 'pollutants',
        'clean': 'clean', 'environments': 'environments', 'sustainability': 'sustainability',
        'ecology': 'ecology', 'conservation': 'conservation', 'diversity': 'diversity',
        'tropicalmed': 'tropicalmed', 'pathogens': 'pathogens',
        'epidemiologia': 'epidemiologia', 'microbiolres': 'microbiolres',
        'antibiotics': 'antibiotics', 'drugresist': 'drugresist',
        'vaccines': 'vaccines', 'viruses': 'viruses', 'prions': 'prions',
        'parasitologia': 'parasitologia', 'vectors': 'vectors',
        'poultry': 'poultry', 'ruminants': 'ruminants', 'swine': 'swine',
        'equines': 'equines', 'felines': 'felines', 'canines': 'canines',
        'wildlife': 'wildlife', 'zoologisticsci': 'zoologisticsci',
        'fishes': 'fishes', 'fisheries': 'fisheries', 'aquatic': 'aquatic',
        'marine': 'marine', 'ocean': 'ocean', 'seascape': 'seascape',
        'sediment': 'sediment', 'soil': 'soil', 'agronomy': 'agronomy',
        'crops': 'crops', 'plantsci': 'plantsci', 'plantbreeding': 'plantbreeding',
        'seed': 'seed', 'horticulturae': 'horticulturae', 'floriculture': 'floriculture',
        'pomology': 'pomology', 'viticulture': 'viticulture', 'oenology': 'oenology',
        'brewing': 'brewing', 'tea': 'tea', 'coffee': 'coffee', 'cocoa': 'cocoa',
        'spices': 'spices', 'herbs': 'herbs', 'mushrooms': 'mushrooms',
        'truffles': 'truffles', 'seaweed': 'seaweed', 'algae': 'algae',
        'plankton': 'plankton', 'coral': 'coral', 'sponges': 'sponges',
        'shellfish': 'shellfish', 'crustaceans': 'crustaceans', 'mollusks': 'mollusks',
        'echinoderms': 'echinoderms', 'tunicates': 'tunicates',
        'amphibians': 'amphibians', 'reptiles': 'reptiles', 'birds': 'birds',
        'mammals': 'mammals', 'primates': 'primates', 'rodents': 'rodents',
        'carnivores': 'carnivores', 'ungulates': 'ungulates', 'marsupials': 'marsupials',
        'monotremes': 'monotremes', 'insects': 'insects', 'arachnids': 'arachnids',
        'myriapods': 'myriapods', 'crustacea': 'crustacea', 'annelids': 'annelids',
        'mollusca': 'mollusca', 'nematodes': 'nematodes', 'platyhelminthes': 'platyhelminthes',
        'cnidaria': 'cnidaria', 'porifera': 'porifera', 'bryozoa': 'bryozoa',
        'brachiopoda': 'brachiopoda', 'echinodermata': 'echinodermata',
        'chordata': 'chordata', 'hemichordata': 'hemichordata',
    }

    def _build_mdpi_cdn_url(self, doi):
        """从MDPI DOI构造CDN直链PDF URL。
        DOI格式: 10.3390/{abbrev}{volume}{issue:02d}{article:04d}
        CDN格式: https://mdpi-res.com/d_attachment/{journal}/{journal}-{vol}-{art:05d}/article_deploy/{journal}-{vol}-{art:05d}.pdf
        """
        suffix = doi.split('10.3390/')[-1].lower()
        # 按缩写长度降序匹配，避免短缩写误匹配
        for abbrev in sorted(self._MDPI_JOURNAL_MAP, key=len, reverse=True):
            if suffix.startswith(abbrev):
                rest = suffix[len(abbrev):]
                # rest格式: {volume}{issue:02d}{article:04d}
                # 文章号通常是4位，期号2位，卷号1-2位
                if len(rest) >= 7 and rest.isdigit():
                    article = rest[-4:]
                    issue = rest[-6:-4]
                    volume = rest[:-6]
                    if volume and issue.isdigit() and article.isdigit():
                        journal = self._MDPI_JOURNAL_MAP[abbrev]
                        art5 = article.zfill(5)
                        # 卷号统一补零到2位（如 horticulturae 9卷 → 09）
                        vol2 = volume.zfill(2)
                        return (f"https://mdpi-res.com/d_attachment/{journal}/"
                                f"{journal}-{vol2}-{art5}/article_deploy/"
                                f"{journal}-{vol2}-{art5}.pdf")
        return None

    # ── 中文期刊下载 ──────────────────────────────────
    def _is_chinese_doi(self, doi):
        """判断是否为中文DOI（CNKI/万方/维普等）"""
        doi_lower = doi.lower()
        # 包含 j.issn 或 j.cnki 的通常是中文期刊DOI
        if '/j.issn' in doi_lower or '/j.cnki' in doi_lower or '/cnki.' in doi_lower:
            return True
        # 常见中文DOI前缀
        chinese_prefixes = [
            '10.13995/',       # CNKI知网
            '10.13386/',       # 食品工业科技等
            '10.11866/',       # 中文OA
            '10.12677/',       # 汉斯出版社
            '10.12361/',       # 中文
            '10.16429/',       # 中文
            '10.16693/',       # 中文
            '10.16782/',       # 中文
            '10.13684/',       # 中文
            '10.13557/',       # 中文
            '10.16313/',       # 中文
            '10.16768/',       # 广东农业科学
            '10.19802/',       # 中国油料作物学报
            '10.16693/',       # 中文
            '10.16768/',       # 中文
            '10.16868/',       # 中文
            '10.16498/',       # 中文
            '10.15958/',       # 中文
            '10.16213/',       # 中文
            '10.16736/',       # 中文
            '10.16688/',       # 中文
            '10.16035/',       # 作物杂志等
        ]
        for prefix in chinese_prefixes:
            if doi_lower.startswith(prefix):
                return True
        return False

    def _resolve_chndoi(self, doi):
        """解析中文DOI（chndoi.org），返回 (landing_url, pdf_url, metadata)"""
        try:
            r = self.session.get(
                f"https://www.chndoi.org/Resolution/Handler?doi={quote(doi, safe='/')}",
                timeout=15,
            )
            if r.status_code != 200:
                return None, None, {}
            html = r.text
            # DOI未注册时页面会提示，直接返回空
            if "DOI没有注册" in html or "DOI不存在" in html or "未找到" in html:
                return None, None, {}
            soup = BeautifulSoup(html, "lxml")
            landing = None
            meta = {}

            # 提取元数据
            for td in soup.find_all("td"):
                label = td.find("label")
                if label:
                    key = label.get_text().strip().rstrip("：:")
                    val = td.get_text().replace(label.get_text(), "").strip()
                    if "题名" in key or "标题" in key:
                        meta["title"] = val
                    elif "作者" in key:
                        meta["authors"] = val.rstrip(";；")
                    elif "来源" in key or "期刊" in key:
                        meta["journal"] = val
                    elif "出版年" in key or "年" in key:
                        year_m = re.search(r'(19|20)\d{2}', val)
                        if year_m:
                            meta["year"] = year_m.group(0)

            # 没有标题说明DOI无效
            if not meta.get("title"):
                return None, None, {}

            # 查找链接（只接受具体文章页，不接受首页）
            for a in soup.find_all("a", href=True):
                href = a["href"]
                if ("cnki.net" in href or "cnki.com.cn" in href) and not landing:
                    # 排除首页链接
                    if href.rstrip("/").endswith(("cnki.net", "cnki.com.cn", "cnki.net/")):
                        continue
                    landing = href
                elif "wanfangdata" in href and not landing:
                    if href.rstrip("/").endswith("wanfangdata.com.cn"):
                        continue
                    landing = href
                elif "cqvip.com" in href and not landing:
                    if href.rstrip("/").endswith("cqvip.com"):
                        continue
                    landing = href

            return landing, None, meta
        except Exception:
            return None, None, {}

    # 中文期刊官网映射表：期刊名 → 配置
    # cnif.cn 系列(食品与发酵工业等)支持 /CN/{doi} 直接访问
    CHINESE_JOURNAL_SITES = {
        "食品与发酵工业": {
            "domain": "sf1970.cnif.cn",
            "doi_url": "http://sf1970.cnif.cn/CN/{doi}",
            "pdf_tmpl": "http://sf1970.cnif.cn/CN/article/downloadArticleFile.do?attachType=PDF&id={aid}",
        },
        "食品工业科技": {
            "domain": "spgykj.com",
            "doi_url": "http://www.spgykj.com/cn/article/doi/{doi}",
        },
        "食品科学": {
            "domain": "spkx.net.cn",
            "doi_url": "https://www.spkx.net.cn/article/doi/{doi}",
        },
    }

    def _find_chinese_journal_pdf(self, doi):
        """
        中文期刊PDF查找：
        1. chndoi.org 解析获取知网/万方链接和元数据
        2. 访问知网页面提取完整元数据（期刊名/年/卷/期/页）
        3. 用期刊映射表尝试官网开放获取PDF
        4. 尝试万方免费PDF
        返回 (pdf_url, source_name, metadata, referer) 或 (None, None, {}, None)
        """
        meta = {}
        landing = None
        referer = None

        # 1. 解析chndoi.org
        self._log("  → 解析中文DOI...", "info")
        landing, _, chn_meta = self._resolve_chndoi(doi)
        if chn_meta:
            meta.update(chn_meta)
        if landing:
            self._log(f"  → 文献页面: {landing[:60]}", "info")

        # 2. 访问知网页面提取完整元数据
        cnki_login_url = None
        cnki_html = ""
        if landing and "cnki.net" in landing:
            try:
                r = self.session.get(landing, timeout=15, allow_redirects=True)
                if r.status_code == 200:
                    if not r.encoding or r.encoding.lower() == 'iso-8859-1':
                        r.encoding = r.apparent_encoding or 'utf-8'
                    cnki_html = r.text
                    referer = r.url  # 知网页面作为备用Referer
                    page_meta = self._extract_cnki_metadata(cnki_html)
                    if page_meta:
                        for k, v in page_meta.items():
                            if v and (k not in meta or not meta[k]):
                                meta[k] = v
                    # 查找PDF下载链接（bar.cnki.net — 需登录）
                    pdf_links = re.findall(
                        r'href=["\'](https?://bar\.cnki\.net/bar/download/order\?id=[^"\']+)["\']',
                        cnki_html
                    )
                    if pdf_links:
                        cnki_login_url = pdf_links[0]
            except Exception:
                pass

        # 3. 用元数据尝试期刊官网开放获取PDF
        if meta.get('journal'):
            result = self._try_journal_by_metadata(doi, meta)
            if result:
                return result[0], result[1], meta, result[2]

        # 4. 尝试DOI前缀匹配的已知期刊官网
        result = self._try_journal_by_doi(doi, meta)
        if result:
            return result[0], result[1], meta, result[2]

        # 5. 尝试万方数据免费PDF
        if not landing or "wanfang" not in landing:
            try:
                wf_url = f"https://d.wanfangdata.com.cn/periodical/{quote(doi, safe='/')}"
                r = self.session.get(wf_url, timeout=10, allow_redirects=True)
                if r.status_code == 200 and 'html' in r.headers.get('Content-Type', ''):
                    if not r.encoding or r.encoding.lower() == 'iso-8859-1':
                        r.encoding = r.apparent_encoding or 'utf-8'
                    pdf_url = self._extract_pdf_url(r.text, r.url)
                    if pdf_url and ('wanfang' in pdf_url or '.pdf' in pdf_url.lower()):
                        return pdf_url, "万方数据", meta, wf_url
            except Exception:
                pass

        # 6. 知网PDF需登录，返回提示
        if cnki_login_url:
            meta["_landing"] = landing or f"https://doi.org/{doi}"
            return cnki_login_url, "知网(需登录)", meta, referer

        # 保存landing URL供调用方使用
        if landing:
            meta["_landing"] = landing
        return None, None, meta, referer

    def _try_journal_by_metadata(self, doi, meta):
        """根据知网提取的期刊名，尝试期刊官网PDF。返回 (pdf_url, name, referer) 或 None"""
        journal = meta.get('journal', '').strip()
        if not journal:
            return None

        site_info = None
        for jname, info in self.CHINESE_JOURNAL_SITES.items():
            if jname in journal or journal in jname:
                site_info = info
                break

        if not site_info:
            return None

        return self._fetch_journal_pdf(doi, site_info, journal)

    def _try_journal_by_doi(self, doi, meta):
        """根据DOI前缀尝试已知期刊官网（不依赖知网元数据）。返回 (pdf_url, name, referer) 或 None"""
        doi_lower = doi.lower()

        # cnif.cn 系列: 10.13995/j.cnki.11-1802/ts.* (食品与发酵工业)
        if '11-1802/ts' in doi_lower:
            return self._fetch_journal_pdf(doi, self.CHINESE_JOURNAL_SITES["食品与发酵工业"], "食品与发酵工业")

        # 食品工业科技: 10.13386/j.issn1002-0306.*
        if '10.13386/j.issn1002-0306' in doi_lower:
            return self._fetch_journal_pdf(doi, self.CHINESE_JOURNAL_SITES["食品工业科技"], "食品工业科技")

        return None

    def _fetch_journal_pdf(self, doi, site_info, journal):
        """通用：访问期刊官网文章页，提取articleID并构造PDF下载URL。
        返回 (pdf_url, source_name, referer_url) 或 None"""
        domain = site_info['domain']
        self._log(f"  → 尝试{journal}官网...", "info")

        try:
            # 用DOI直接访问文章页
            article_url = site_info['doi_url'].format(doi=quote(doi, safe='/'))
            r = self.session.get(article_url, timeout=20, allow_redirects=True)
            if r.status_code != 200:
                return None

            if not r.encoding or r.encoding.lower() == 'iso-8859-1':
                r.encoding = r.apparent_encoding or 'utf-8'

            # 1. 查找隐藏的articleID: <input id="articleId" value="29336"/>
            aid_m = re.search(r'id=["\']articleId["\'][^>]*value=["\'](\d+)["\']', r.text)
            if not aid_m:
                aid_m = re.search(r'value=["\'](\d+)["\'][^>]*id=["\']articleId["\']', r.text)
            if not aid_m:
                aid_m = re.search(r"lsdy1\(['\"]PDF['\"],\s*(\d+)\)", r.text)

            if aid_m:
                aid = aid_m.group(1)
                if 'pdf_tmpl' in site_info:
                    pdf_url = site_info['pdf_tmpl'].format(aid=aid)
                    self._log("  → 找到期刊官网PDF，下载中(可能较慢)...", "info")
                    return (pdf_url, f"{journal}官网", article_url)

            # 2. 直接查找页面上的PDF下载链接
            pdf_url = self._extract_pdf_from_journal_page(r.text, r.url, domain)
            if pdf_url:
                self._log("  → 找到期刊官网PDF，下载中(可能较慢)...", "info")
                return (pdf_url, f"{journal}官网", article_url)

        except Exception as e:
            self._log(f"  → 期刊官网尝试失败: {str(e)[:50]}", "info")

        return None

    def _extract_pdf_from_journal_page(self, html, base_url, domain):
        """从期刊官网文章页提取PDF下载链接"""
        # 直接查找 downloadArticleFile.do 链接
        pdf_m = re.search(
            r'href=["\']([^"\']*(?:downloadArticleFile|download\.do|pdfdownload)[^"\']*)["\']',
            html, re.I
        )
        if pdf_m:
            pdf_url = pdf_m.group(1)
            if pdf_url.startswith('/'):
                pdf_url = f"http://{domain}{pdf_url}"
            elif not pdf_url.startswith('http'):
                pdf_url = f"http://{domain}/{pdf_url}"
            return pdf_url

        # 查找 articleID 并构造下载链接
        id_m = re.search(r'articleID=(\d+)', base_url) or re.search(r'articleID=(\d+)', html)
        if id_m and 'cnif.cn' in domain:
            aid = id_m.group(1)
            return f"http://{domain}/CN/article/downloadArticleFile.do?attachType=PDF&id={aid}"

        # 通用PDF链接提取
        soup = BeautifulSoup(html, 'lxml')
        for a in soup.find_all('a', href=True):
            href = a['href']
            text = a.get_text().lower()
            if '.pdf' in href.lower() or 'pdf' in text or '下载' in a.get_text():
                if href.startswith('/'):
                    href = f"http://{domain}{href}"
                elif not href.startswith('http'):
                    href = f"http://{domain}/{href}"
                if '.pdf' in href.lower() or 'download' in href.lower():
                    return href

        return None

    def _extract_cnki_metadata(self, html):
        """从知网文章页提取元数据（包括期刊名/年/卷/期/页）"""
        meta = {}
        soup = BeautifulSoup(html, 'lxml')

        # 标题
        title_tag = soup.find('meta', {'name': 'citation_title'}) or soup.find('title')
        if title_tag:
            t = title_tag.get('content', '') if title_tag.name == 'meta' else title_tag.text
            t = t.split(' - ')[0].split('|')[0].strip()
            if t and len(t) > 4:
                meta['title'] = t

        # 作者
        authors = soup.find_all('meta', {'name': 'citation_author'})
        if authors:
            meta['authors'] = '; '.join([a.get('content', '') for a in authors[:5]])

        # 期刊/年份（从meta标签）
        journal_tag = soup.find('meta', {'name': 'citation_journal_title'})
        if journal_tag:
            meta['journal'] = journal_tag.get('content', '')
        date_tag = soup.find('meta', {'name': 'citation_publication_date'})
        if date_tag:
            year_m = re.search(r'(19|20)\d{2}', date_tag.get('content', ''))
            if year_m:
                meta['year'] = year_m.group(0)

        # 从页面可见文本解析期刊引用格式："期刊名 . 年份 ,卷 (期) : 起始页-结束页"
        page_text = soup.get_text()
        page_text = re.sub(r'\s+', ' ', page_text)

        # 匹配：期刊名 . 2025 ,51 (01) : 322-329
        cite_match = re.search(
            r'([\u4e00-\u9fff][\u4e00-\u9fff\w]+)\s*[\.\s]\s*((?:19|20)\d{2})\s*[,，]\s*\d+\s*[\(（](\d+)[\)）]\s*[:：]\s*(\d+)',
            page_text
        )
        if cite_match:
            if not meta.get('journal'):
                meta['journal'] = cite_match.group(1).strip()
            meta['year'] = cite_match.group(2)
            meta['issue'] = cite_match.group(3)
            meta['page'] = cite_match.group(4)

        # 如果上面没匹配到，尝试更宽松的模式
        if not meta.get('journal'):
            # 匹配 "期刊名 . 2025" 格式
            jm = re.search(r'([\u4e00-\u9fff][\u4e00-\u9fff\w]{2,20})\s*[\.\s]\s*((?:19|20)\d{2})', page_text)
            if jm:
                meta['journal'] = jm.group(1).strip()
                if not meta.get('year'):
                    meta['year'] = jm.group(2)

        # 从文本提取作者（知网格式：作者1 作者2 作者3）
        if not meta.get('authors'):
            # 在标题后查找作者列表
            title_pos = page_text.find(meta.get('title', ''))
            if title_pos >= 0:
                after_title = page_text[title_pos + len(meta.get('title', '')):title_pos + 500]
                author_m = re.match(r'\s*([\u4e00-\u9fff]{2,4}(?:\d+)?(?:[\s;；,，]+[\u4e00-\u9fff]{2,4}(?:\d+)?)*)', after_title)
                if author_m:
                    auth_str = author_m.group(1).strip()
                    # 清理数字上标
                    auth_str = re.sub(r'\d+', '', auth_str)
                    auth_list = re.split(r'[\s;；,，]+', auth_str)
                    auth_list = [a for a in auth_list if len(a) >= 2]
                    if auth_list:
                        meta['authors'] = '; '.join(auth_list[:5])

        return meta

    # ── HTML 解析 ────────────────────────────────────
    def _resolve_doi_url(self, doi):
        """通过 doi.org 重定向获取出版商真实页面URL"""
        try:
            r = self.session.get(
                f"https://doi.org/{quote(doi, safe='/')}",
                timeout=8, allow_redirects=True,
                headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
            )
            if r.status_code == 200 and r.url and r.url != f"https://doi.org/{doi}":
                return r.url
        except Exception:
            pass
        return None

    def _doi_registration_status(self, doi):
        """快速判断DOI是否已在doi.org注册（不跟随到出版商，省时）。
        返回 True=已注册(3xx/200)，False=明确404不存在，None=网络未知。"""
        try:
            r = self.session.get(
                f"https://doi.org/{quote(doi, safe='/')}",
                timeout=(5, 8), allow_redirects=False, stream=True,
                headers={"Accept": "text/html,*/*"},
            )
            code = r.status_code
            r.close()
            if code == 404:
                return False
            if code in (301, 302, 303, 307, 308, 200):
                return True
            return None
        except Exception:
            return None

    def _extract_pdf_url(self, html, base_url):
        """从HTML页面中提取PDF下载链接"""
        _PDF_BLACKLIST = re.compile(
            r'(wfdatazs|wfzs|logo|banner|guide|help|readme|template|sample|'
            r'download\.html|file/wf|about|intro|notice|announcement|'
            r'user_guide|instruction|faq|tos|privacy)', re.I
        )

        def _is_valid_pdf_url(u):
            if not u:
                return False
            if '.pdf' not in u.lower() and 'pdfdownload' not in u.lower() \
               and 'download-pdf' not in u.lower() and 'downloadarticlefile' not in u.lower() \
               and 'bar/download' not in u.lower():
                return False
            if _PDF_BLACKLIST.search(u):
                return False
            return True

        soup = BeautifulSoup(html, 'lxml')

        # embed / iframe / object
        for tag in soup.find_all(['embed', 'iframe', 'object']):
            src = tag.get('src', '') or tag.get('data', '')
            if src and _is_valid_pdf_url(src):
                if src.startswith('//'):
                    src = 'https:' + src
                elif src.startswith('/'):
                    src = urljoin(base_url, src)
                return src

        # meta citation_pdf_url
        meta = soup.find('meta', {'name': 'citation_pdf_url'})
        if meta and meta.get('content'):
            return meta['content']

        # a 标签
        for a in soup.find_all('a', href=True):
            href = a['href']
            text_lower = (a.get_text() or '').lower()
            if _is_valid_pdf_url(href) or ('pdf' in text_lower and 'download' in text_lower) \
               or ('全文' in a.get_text() or '下载' in a.get_text()):
                if href.startswith('//'):
                    href = 'https:' + href
                elif href.startswith('/'):
                    href = urljoin(base_url, href)
                elif not href.startswith('http'):
                    href = urljoin(base_url, href)
                if _is_valid_pdf_url(href):
                    return href

        # onclick
        for btn in soup.find_all(attrs={'onclick': True}):
            onclick = btn['onclick']
            pdf_match = re.search(r'["\']([^"\']*(?:\.pdf|downloadArticleFile|bar/download)[^"\']*)["\']', onclick, re.I)
            if pdf_match:
                u = pdf_match.group(1)
                if u.startswith('//'):
                    u = 'https:' + u
                elif u.startswith('/'):
                    u = urljoin(base_url, u)
                return u

        # 正则
        for pattern in [
            r'(https?://[^\s"\'<>]+\.pdf[^\s"\'<>]*)',
            r'(https?://bar\.cnki\.net/bar/download/order\?[^\s"\'<>]+)',
            r'(https?://[^\s"\'<>]*downloadArticleFile\.do[^\s"\'<>]*)',
        ]:
            for m in re.finditer(pattern, html, re.I):
                u = m.group(1)
                if _is_valid_pdf_url(u):
                    return u

        return None

    def _extract_metadata(self, html):
        """从HTML中提取文献元数据"""
        soup = BeautifulSoup(html, 'lxml')
        meta = {}

        title_tag = soup.find('meta', {'name': 'citation_title'})
        if title_tag:
            meta['title'] = title_tag.get('content', '').strip()
        else:
            t = soup.find('title')
            if t:
                meta['title'] = t.text.strip().split('|')[0].split(' - ')[0].strip()

        authors = soup.find_all('meta', {'name': 'citation_author'})
        if authors:
            meta['authors'] = '; '.join([a.get('content', '') for a in authors[:3]])
            if len(authors) > 3:
                meta['authors'] += ' et al.'

        date_tag = (soup.find('meta', {'name': 'citation_publication_date'}) or
                    soup.find('meta', {'name': 'citation_date'}) or
                    soup.find('meta', {'name': 'citation_year'}))
        if date_tag:
            date_str = date_tag.get('content', '')
            year_match = re.search(r'(19|20)\d{2}', date_str)
            if year_match:
                meta['year'] = year_match.group(0)

        journal_tag = soup.find('meta', {'name': 'citation_journal_title'})
        if journal_tag:
            meta['journal'] = journal_tag.get('content', '').strip()

        type_tag = soup.find('meta', {'name': 'citation_type'}) or soup.find('meta', {'name': 'dc.type'})
        if type_tag:
            meta['type'] = type_tag.get('content', '').strip()

        doi_tag = soup.find('meta', {'name': 'citation_doi'})
        if doi_tag:
            meta['doi'] = doi_tag.get('content', '').strip()

        return meta

    def _fetch_crossref_metadata(self, doi):
        """从 Crossref API 获取元数据（中文期刊可能404，正常）"""
        try:
            url = f"https://api.crossref.org/works/{quote(doi, safe='/')}"
            resp = self.session.get(url, timeout=8, headers={
                "User-Agent": DEFAULT_HEADERS["User-Agent"],
                "Accept": "application/json",
            })
            if resp.status_code == 200:
                data = resp.json().get("message", {})
                meta = {}
                titles = data.get("title", [])
                if titles:
                    meta["title"] = titles[0]
                authors = data.get("author", [])
                if authors:
                    names = []
                    for a in authors[:3]:
                        name = a.get("family", "")
                        given = a.get("given", "")
                        if name and given:
                            names.append(f"{given} {name}")
                        elif name:
                            names.append(name)
                    meta["authors"] = "; ".join(names)
                    if len(authors) > 3:
                        meta["authors"] += " et al."
                date_parts = data.get("published-print", {}).get("date-parts", [[]])
                if not date_parts or not date_parts[0]:
                    date_parts = data.get("published-online", {}).get("date-parts", [[]])
                if not date_parts or not date_parts[0]:
                    date_parts = data.get("issued", {}).get("date-parts", [[]])
                if date_parts and date_parts[0]:
                    meta["year"] = str(date_parts[0][0])
                containers = data.get("container-title", [])
                if containers:
                    meta["journal"] = containers[0]
                meta["type"] = data.get("type", "")
                for link in data.get("link", []):
                    if link.get("content-type") == "application/pdf":
                        meta["pdf_url"] = link.get("URL")
                return meta
        except Exception:
            pass
        return None

    def _is_login_page(self, html, url):
        """检测登录页面"""
        login_keywords = [
            '请登录', '请先登录', '用户登录', '会员登录', '机构登录', '授权登录',
            '登录后下载', '登录后查看', '用户名', '密码', '验证码',
            'login', 'sign in', 'signin', 'register', 'username', 'password',
            '请购买', '付费下载', '权限不足', '无权访问', '该资源需要',
        ]
        login_indicators = [
            'type="password"', "type='password'", 'name="password"',
            'id="password"', 'class="login', 'id="login', 'login-form', 'loginForm',
        ]
        html_lower = html.lower()[:5000]
        for kw in login_keywords:
            if kw.lower() in html_lower:
                for ind in login_indicators:
                    if ind.lower() in html_lower:
                        return True
                if 'login' in url.lower() or 'signin' in url.lower():
                    return True
        return False

    def _is_captcha_page(self, html, url):
        """检测Cloudflare/验证码页面（sci-hub等使用Turnstile）"""
        captcha_indicators = [
            'challenges.cloudflare.com',
            'cf-turnstile',
            'data-sitekey',
            'please complete the check',
            'verification',
            'waiting for verification',
            'cloudflare',
            'attention required',
            'just a moment',
            'checking your browser',
            'making sure you',
            'not a bot',
            'proof-of-work',
            'anubis',
            '请完成验证',
            '人机验证',
        ]
        html_lower = html.lower()[:3000]
        for kw in captcha_indicators:
            if kw in html_lower:
                return True
        return False

    def _download_pdf(self, url, save_path, doi, timeout_override=None, referer=None, retries=2, session=None, depth=0):
        """下载PDF，支持断点续传和速度限制。
        - timeout_override: 覆盖默认超时（秒），中文期刊等大文件建议120
        - referer: 自定义Referer头（文章页URL），不传则自动推断
        - retries: 失败重试次数
        - session: 可选的自定义session（多线程时传入独立session）
        - depth: HTML中转页提取真实PDF的递归深度（内部使用，最多1次）
        """
        http = session or self.session
        if domain_circuit_open(url):
            return False, 0, "域名暂时不可达（已熔断，稍后自动恢复）"
        timeout = timeout_override or self.settings.get("timeout", 20)
        # 大文件下载用(连接超时, 读取超时)元组；连接超时收紧到6s，死链快速失败
        if timeout <= 60:
            req_timeout = (6, timeout)
        else:
            req_timeout = (10, timeout)
        speed_limit = self.settings.get("speed_limit", 0)

        headers = dict(DEFAULT_HEADERS)
        headers["Accept"] = "application/pdf,application/octet-stream,*/*;q=0.8"
        if referer:
            headers["Referer"] = referer
        else:
            # 智能推断Referer：用URL的目录部分
            from urllib.parse import urlparse
            parsed = urlparse(url)
            path_parts = parsed.path.rsplit("/", 1)
            if len(path_parts) > 1:
                headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}{path_parts[0]}/"
            else:
                headers["Referer"] = f"{parsed.scheme}://{parsed.netloc}/"

        existing_size = 0
        temp_path = save_path + ".part"
        if os.path.exists(temp_path):
            existing_size = os.path.getsize(temp_path)
            if existing_size > 0:
                headers["Range"] = f"bytes={existing_size}-"

        for attempt in range(retries + 1):
            try:
                # 重试时重置Range头（如果之前的.part文件不完整）
                if attempt > 0 and os.path.exists(temp_path):
                    existing_size = os.path.getsize(temp_path)
                    if existing_size > 0:
                        headers["Range"] = f"bytes={existing_size}-"
                    time.sleep(1)

                resp = http.get(url, headers=headers, stream=True, timeout=req_timeout,
                                allow_redirects=True)
                final_url = getattr(resp, 'url', url) or url
                if resp.status_code not in (200, 206):
                    if resp.status_code in (301, 302, 303, 307, 308):
                        pass  # allow_redirects should handle this
                    elif resp.status_code in (401, 403, 429):
                        # 反爬/限流：重试无意义，记录域名熔断信号后直接返回
                        record_domain_outcome(final_url, 'deny')
                        resp.close()
                        return False, 0, f"HTTP {resp.status_code} (访问被拒绝/限流)"
                    elif resp.status_code == 404:
                        record_domain_outcome(final_url, 'notfound')
                        resp.close()
                        return False, 0, "HTTP 404 (未找到)"
                    else:
                        resp.close()
                        return False, 0, f"HTTP {resp.status_code}"

                # 内容类型为HTML：通常是反爬/登录/中转页，读取有限内容识别，避免把整页HTML当PDF写盘
                ctype = resp.headers.get('Content-Type', '').lower()
                first_chunk = b''
                if 'html' in ctype:
                    try:
                        first_chunk = next(resp.iter_content(65536), b'') or b''
                    except StopIteration:
                        first_chunk = b''
                if 'html' in ctype and first_chunk[:5] != b'%PDF-':
                    buf = bytearray(first_chunk)
                    if len(buf) < 300000:
                        try:
                            for _hc in resp.iter_content(65536):
                                if not _hc:
                                    break
                                buf.extend(_hc)
                                if len(buf) >= 300000:
                                    break
                        except Exception:
                            pass
                    resp.close()
                    html_text = ''
                    if buf:
                        html_text = bytes(buf).decode(resp.encoding or 'utf-8', errors='ignore')
                    if html_text and (self._is_captcha_page(html_text, final_url)
                                      or self._is_login_page(html_text, final_url)):
                        record_domain_outcome(final_url, 'deny')
                        return False, 0, "需要验证或机构登录，请用浏览器下载"
                    # 普通落地页：尝试提取真实PDF链接，仅跟随一次防止循环
                    if depth < 1 and html_text:
                        real_pdf = self._extract_pdf_url(html_text, final_url)
                        if real_pdf and real_pdf not in (url, final_url):
                            return self._download_pdf(
                                real_pdf, save_path, doi,
                                timeout_override=timeout_override,
                                referer=final_url, retries=retries,
                                session=session, depth=depth + 1)
                    return False, 0, "返回HTML页面而非PDF"

                mode = 'ab' if (existing_size > 0 and resp.status_code == 206) else 'wb'
                downloaded = existing_size if mode == 'ab' else 0

                with open(temp_path, mode) as f:
                    if first_chunk:
                        f.write(first_chunk)
                        downloaded += len(first_chunk)
                    for chunk in resp.iter_content(chunk_size=262144):
                        if self._stop_flag.is_set():
                            resp.close()
                            return False, downloaded, "用户取消"
                        self._wait_if_paused()
                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)
                            if speed_limit > 0:
                                time.sleep(len(chunk) / (speed_limit * 1024))
                resp.close()

                os.replace(temp_path, save_path)

                final_size = os.path.getsize(save_path)
                if final_size < 1024:
                    os.remove(save_path)
                    return False, 0, "文件过小，可能不是有效PDF"

                with open(save_path, 'rb') as f:
                    header = f.read(5)
                if not header.startswith(b'%PDF'):
                    os.remove(save_path)
                    return False, 0, "文件不是有效PDF格式"

                valid, reason = self._validate_pdf_file(save_path)
                if not valid:
                    os.remove(save_path)
                    return False, 0, f"内容验证失败: {reason}"

                record_domain_outcome(final_url, "ok")
                return True, final_size, ""

            except Exception as e:
                err_str = str(e)
                low = err_str.lower()
                if any(k in low for k in ("timed out", "timeout", "connection", "curl:",
                                         "ssl", "resolve", "dns", "failed to perform",
                                         "couldn't connect", "could not connect")):
                    record_domain_outcome(url, "net")
                if "timed out" in low or "timeout" in low:
                    if attempt < retries:
                        time.sleep(1)
                        continue
                    return False, 0, "下载超时"
                if "connection" in low:
                    if attempt < retries:
                        time.sleep(1)
                        continue
                    return False, 0, "连接失败"
                if attempt < retries:
                    time.sleep(0.5)
                    continue
                return False, 0, err_str[:100]

        return False, 0, "下载失败"

    def _save_response_pdf(self, resp, save_path, first_chunk=None):
        """直接保存HTTP响应为PDF"""
        try:
            temp_path = save_path + ".part"
            downloaded = 0
            with open(temp_path, 'wb') as f:
                if first_chunk:
                    f.write(first_chunk)
                    downloaded += len(first_chunk)
                for chunk in resp.iter_content(chunk_size=262144):
                    if self._stop_flag.is_set():
                        resp.close()
                        return False, 0, "用户取消"
                    self._wait_if_paused()
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
            resp.close()
            if downloaded < 1024:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
                return False, 0, "文件过小"
            with open(temp_path, 'rb') as f:
                header = f.read(5)
            if not header.startswith(b'%PDF'):
                if os.path.exists(temp_path):
                    os.remove(temp_path)
                return False, 0, "非PDF内容"
            valid, reason = self._validate_pdf_file(temp_path)
            if not valid:
                if os.path.exists(temp_path):
                    os.remove(temp_path)
                return False, 0, f"内容验证失败: {reason}"
            os.replace(temp_path, save_path)
            return True, downloaded, ""
        except Exception as e:
            return False, 0, str(e)[:100]

    def _validate_pdf_file(self, filepath):
        """验证下载的PDF是否为真实论文"""
        try:
            size = os.path.getsize(filepath)
            if size < 30 * 1024:
                return False, f"文件过小({size//1024}KB)"
            # Reading an entire multi-megabyte PDF for a light-weight sanity
            # check caused the process working set to grow with every batch.
            # The header and first 512 KiB are sufficient for this heuristic.
            with open(filepath, 'rb') as f:
                data = f.read(512 * 1024)
            if not data[:5] == b'%PDF-':
                return False, "非有效PDF文件"
            # 提取文本检查登录/错误页
            text_chunks = []
            for m in re.finditer(rb'\(([^)]{3,200})\)\s*Tj', data):
                try:
                    text_chunks.append(m.group(1).decode('utf-8', errors='ignore'))
                except Exception:
                    pass
            for m in re.finditer(rb'\(([^)]{3,200})\)', data[:200000]):
                try:
                    text_chunks.append(m.group(1).decode('utf-8', errors='ignore'))
                except Exception:
                    pass
            all_text = ' '.join(text_chunks).lower()
            suspicious = [
                '请登录', '请先登录', '用户登录', '会员登录', '机构登录',
                '验证码', 'access denied', 'forbidden',
                'page not found', '404 error', 'unavailable',
                'subscribe', 'institutional access', 'sign in to access',
                '登录后下载', '权限不足', '请购买', '付费下载',
            ]
            for kw in suspicious:
                if kw in all_text:
                    return False, f"检测到登录/权限页面(关键词:{kw})"
            return True, ""
        except Exception:
            return True, ""

    @staticmethod
    def build_landing_url(doi):
        """根据DOI前缀构造出版社直链，避免doi.org解析失败时无法打开"""
        doi_lower = doi.lower()
        # 常见出版社直链映射
        if doi_lower.startswith("10.1038/"):
            return f"https://www.nature.com/articles/{doi}"
        elif doi_lower.startswith("10.1126/"):
            return f"https://www.science.org/doi/{doi}"
        elif doi_lower.startswith("10.1002/") or doi_lower.startswith("10.1111/"):
            return f"https://onlinelibrary.wiley.com/doi/{doi}"
        elif doi_lower.startswith("10.1021/"):
            return f"https://pubs.acs.org/doi/{doi}"
        elif doi_lower.startswith("10.1073/"):
            return f"https://www.pnas.org/doi/{doi}"
        elif doi_lower.startswith("10.1080/"):
            return f"https://www.tandfonline.com/doi/full/{doi}"
        elif doi_lower.startswith("10.3390/"):
            return f"https://www.mdpi.com/{doi}"
        elif doi_lower.startswith("10.3389/"):
            return f"https://www.frontiersin.org/articles/{doi}/full"
        elif doi_lower.startswith("10.1371/"):
            return f"https://journals.plos.org/plosone/article?id={doi}"
        elif doi_lower.startswith("10.1016/"):
            return f"https://www.sciencedirect.com/science/article/pii/{doi.split('/')[-1]}"
        elif doi_lower.startswith("10.1186/"):
            return f"https://{doi.split('/')[1].split('.')[0]}.biomedcentral.com/articles/{doi}"
        elif doi_lower.startswith("10.1093/"):
            return f"https://academic.oup.com/search-results?f_ContentType=Journal&fl_SiteID=5342&q={doi}"
        # 默认使用doi.org
        return f"https://doi.org/{doi}"

    def _make_filename(self, doi, cr_meta, extra_meta=None):
        """根据命名规则生成文件名"""
        meta = dict(cr_meta or {})
        if extra_meta:
            for k, v in extra_meta.items():
                if v and (k not in meta or not meta[k]):
                    meta[k] = v
        naming = self.settings.get("naming_pattern", "{title}")
        # 作者名只取第一作者，避免文件名过长
        raw_authors = meta.get('authors', '')
        first_author = raw_authors
        if raw_authors:
            for sep in (',', ';', ' and ', '&'):
                if sep in raw_authors:
                    first_author = raw_authors.split(sep)[0].strip()
                    break
            first_author = first_author.split()[-1] if first_author.strip() else ''
        name_parts = {
            'title': meta.get('title', doi),
            'authors': first_author,
            'year': meta.get('year', ''),
            'doi': doi.replace('/', '_'),
            'journal': meta.get('journal', ''),
        }
        try:
            filename = naming.format(**name_parts)
        except (KeyError, IndexError):
            filename = meta.get('title', doi)
        return self._safe_filename(filename) + ".pdf"

    def lookup_metadata(self, doi):
        """仅查询元数据（不下载），返回 dict: title/authors/year/journal/landing_url/valid"""
        info = {"doi": doi, "valid": False, "title": "", "authors": "",
                "year": "", "journal": "", "landing_url": "", "is_oa": None}
        doi = clean_doi(doi)
        if not doi or not re.match(r'^10\.\d{4,9}/', doi):
            info["error"] = "DOI格式无效"
            return info

        is_cn = self._is_chinese_doi(doi)

        def _query_crossref():
            """Crossref元数据查询（独立session）"""
            try:
                if _HAS_CURL_CFFI:
                    s = curl_requests.Session(impersonate="chrome120")
                else:
                    s = curl_requests.Session()
                try:
                    url = f"https://api.crossref.org/works/{quote(doi, safe='/')}"
                    resp = s.get(url, timeout=15, headers={
                        "User-Agent": DEFAULT_HEADERS["User-Agent"],
                        "Accept": "application/json"})
                    if resp.status_code == 200:
                        data = resp.json().get("message", {})
                        meta = {}
                        titles = data.get("title", [])
                        if titles: meta["title"] = titles[0]
                        authors = data.get("author", [])
                        if authors:
                            names = []
                            for a in authors[:3]:
                                name = a.get("family", "")
                                given = a.get("given", "")
                                if name and given: names.append(f"{given} {name}")
                                elif name: names.append(name)
                            meta["authors"] = "; ".join(names)
                            if len(authors) > 3: meta["authors"] += " et al."
                        date_parts = data.get("published-print", {}).get("date-parts", [[]])
                        if not date_parts or not date_parts[0]:
                            date_parts = data.get("published-online", {}).get("date-parts", [[]])
                        if not date_parts or not date_parts[0]:
                            date_parts = data.get("issued", {}).get("date-parts", [[]])
                        if date_parts and date_parts[0]:
                            meta["year"] = str(date_parts[0][0])
                        containers = data.get("container-title", [])
                        if containers: meta["journal"] = containers[0]
                        return meta
                finally:
                    s.close()
            except Exception:
                pass
            return None

        def _query_openalex():
            """OpenAlex查询（独立session，获取OA状态）"""
            try:
                if _HAS_CURL_CFFI:
                    s = curl_requests.Session(impersonate="chrome120")
                else:
                    s = curl_requests.Session()
                try:
                    r = s.get(
                        f"https://api.openalex.org/works/https://doi.org/{quote(doi, safe='/')}",
                        timeout=15, headers={"Accept": "application/json"})
                    if r.status_code == 200:
                        return r.json()
                finally:
                    s.close()
            except Exception:
                pass
            return None

        def _query_chinese():
            """中文DOI解析"""
            if not is_cn: return None, None
            try:
                landing, _, cn_meta = self._resolve_chndoi(doi)
                return landing, cn_meta
            except Exception:
                return None, None

        # 并行查询三个源
        with ThreadPoolExecutor(max_workers=3) as ex:
            f_cr = ex.submit(_query_crossref)
            f_oa = ex.submit(_query_openalex)
            f_cn = ex.submit(_query_chinese)

            cr_meta = f_cr.result()
            oa_data = f_oa.result()
            cn_landing, cn_meta = f_cn.result()

        # 合并中文DOI结果
        if cn_landing:
            info["landing_url"] = cn_landing
        if cn_meta:
            info.update({k: v for k, v in cn_meta.items() if v})
            info["valid"] = True

        # 合并Crossref结果
        if cr_meta:
            for k in ("title", "authors", "year", "journal"):
                if cr_meta.get(k) and not info.get(k):
                    info[k] = cr_meta[k]
            info["valid"] = True

        # 合并OpenAlex结果
        if oa_data:
            oa = oa_data.get("open_access", {})
            info["is_oa"] = oa.get("is_oa")
            if not info.get("title") and oa_data.get("title"):
                info["title"] = oa_data["title"]
                info["valid"] = True
            if not info.get("year") and oa_data.get("publication_year"):
                info["year"] = str(oa_data["publication_year"])
            if not info.get("journal"):
                loc = oa_data.get("primary_location") or {}
                src = loc.get("source") or {}
                if src.get("display_name"):
                    info["journal"] = src["display_name"]

        # 设置landing_url
        if not info.get("landing_url"):
            info["landing_url"] = self.build_landing_url(doi)

        if not info["valid"]:
            info["error"] = "未找到该DOI"
        return info

    def download(self, doi, save_dir=None):
        """下载单个DOI的文献PDF"""
        result = DownloadResult(doi)
        doi = doi.strip()
        if not doi:
            result.error = "DOI为空"
            return result

        doi = clean_doi(doi)
        if not doi:
            result.error = "DOI格式不正确"
            return result

        save_dir = save_dir or self.settings.get("save_path", "")
        os.makedirs(save_dir, exist_ok=True)
        max_retries = self.settings.get("max_retries", 2)
        interval = self.settings.get("request_interval", 1)
        timeout = self.settings.get("timeout", 20)
        self._oa_status_cache = "unknown"  # 缓存OpenAlex OA状态，避免重复请求
        self._oa_extra_urls = []  # OpenAlex多候选PDF URL（机构库等备用）

        # 1. 获取元数据
        self._log("  获取文献元数据...", "info")
        cr_meta = self._fetch_crossref_metadata(doi)
        cn_meta = {}

        # 中文期刊元数据从chndoi获取
        if self._is_chinese_doi(doi):
            self._log("  检测到中文期刊DOI", "info")
            _, _, cn_meta = self._resolve_chndoi(doi)

        # 合并元数据
        combined_meta = dict(cr_meta or {})
        for k, v in cn_meta.items():
            if v and (k not in combined_meta or not combined_meta[k]):
                combined_meta[k] = v

        if combined_meta.get('title'):
            result.title = combined_meta['title']
            result.authors = combined_meta.get('authors', '')
            result.year = combined_meta.get('year', '')
            result.journal = combined_meta.get('journal', '')
            self._log(f"  标题: {result.title[:50]}", "info")

        # 检查文件是否已存在（避免重复下载）
        if combined_meta.get('title'):
            existing_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
            if os.path.exists(existing_path) and os.path.getsize(existing_path) > 1024:
                # 验证是否为有效PDF
                try:
                    with open(existing_path, 'rb') as _f:
                        if _f.read(5) == b'%PDF-':
                            result.success = True
                            result.filepath = existing_path
                            result.file_size = os.path.getsize(existing_path)
                            result.source_used = "本地已存在"
                            self._log(f"  ⊙ 文件已存在，跳过下载", "info")
                            return result
                except Exception:
                    pass

        # 1.5 无效DOI快速失败：非中文且Crossref无记录时，用doi.org状态权威确认（404即未注册）
        if not self._is_chinese_doi(doi) and not cr_meta:
            reg = self._doi_registration_status(doi)
            if reg is False:
                result.error = "DOI不存在或无法解析，请核对后重试"
                result.landing_url = f"https://doi.org/{doi}"
                self._log("  ✗ doi.org 返回404，该DOI未注册，跳过全部下载源", "error")
                return result

        # 2. arXiv 直连
        arxiv_match = re.match(r'10\.48550/arXiv[./](\d{4}\.\d{4,5})', doi, re.I)
        if arxiv_match:
            arxiv_id = arxiv_match.group(1)
            arxiv_pdf = f"https://arxiv.org/pdf/{arxiv_id}"
            self._log(f"  尝试 arXiv: {arxiv_id}...", "info")
            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
            try:
                resp = self.session.get(arxiv_pdf, timeout=timeout, stream=True, allow_redirects=True)
                if resp.status_code == 200 and 'pdf' in resp.headers.get('Content-Type', '').lower():
                    ok, size, err = self._save_response_pdf(resp, save_path)
                    if ok:
                        result.success = True
                        result.filepath = save_path
                        result.file_size = size
                        result.source_used = arxiv_pdf
                        result.landing_url = f"https://arxiv.org/abs/{arxiv_id}"
                        if not result.title:
                            result.title = f"arXiv:{arxiv_id}"
                        self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                        return result
                resp.close()
            except Exception:
                pass

        # 2.5 MDPI CDN直连（10.3390前缀，绕过Akamai反爬）
        if doi.startswith('10.3390/'):
            mdpi_pdf = self._build_mdpi_cdn_url(doi)
            if mdpi_pdf:
                self._log(f"  尝试 MDPI CDN...", "info")
                save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                ok, size, err = self._download_pdf(mdpi_pdf, save_path, doi)
                if ok:
                    result.success = True
                    result.filepath = save_path
                    result.file_size = size
                    result.source_used = mdpi_pdf
                    result.landing_url = f"https://doi.org/{doi}"
                    if not result.title:
                        result.title = doi
                    self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                    return result

        # 3. 中文期刊下载（优先于英文OA API，因为中文期刊不在PMC等库中）
        if self._is_chinese_doi(doi):
            self._log("  尝试中文期刊渠道...", "info")
            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
            cn_pdf_url, cn_src, cn_more_meta, cn_referer = self._find_chinese_journal_pdf(doi)
            # 保存中文期刊landing URL供失败时使用
            if cn_more_meta and cn_more_meta.get("_landing"):
                result.landing_url = cn_more_meta.pop("_landing")
            if cn_more_meta:
                for k, v in cn_more_meta.items():
                    if v and (k not in combined_meta or not combined_meta[k]):
                        combined_meta[k] = v
                        setattr(result, k, v)
                # 重新生成文件名（因为可能有新元数据）
                save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))

            if cn_pdf_url:
                self._log(f"  → {cn_src}: 找到PDF，下载中...", "info")
                if "需登录" in cn_src:
                    # 知网PDF需要登录，保留之前设置的cnki landing URL
                    if not result.landing_url:
                        result.landing_url = f"https://doi.org/{doi}"
                    self._log(f"  ⚠ {cn_src}需要机构登录，尝试其他源...", "warning")
                else:
                    ok, size, err = self._download_pdf(cn_pdf_url, save_path, doi,
                                                        timeout_override=120,
                                                        referer=cn_referer)
                    if ok:
                        result.success = True
                        result.filepath = save_path
                        result.file_size = size
                        result.source_used = cn_pdf_url
                        self._log(f"  ✓ 下载成功！{size/1024:.0f}KB ({cn_src})", "success")
                        return result
                    else:
                        self._log(f"  下载失败: {err}", "info")

        # 4. 英文OA API（并行查询，大幅提速）
        oa_sources = [
            ("Europe PMC", self._find_oa_pdf_europepmc),
            ("OpenAlex", self._find_oa_pdf_openalex),
            ("Unpaywall", self._find_oa_pdf_unpaywall),
            ("Semantic Scholar", self._find_oa_pdf_semanticscholar),
            ("DOAJ", self._find_oa_pdf_doaj),
        ]
        # 并行发起所有OA API请求（每个线程使用独立session，避免线程安全问题）
        oa_results = {}

        def _query_oa(name, func):
            """在独立线程中创建临时session查询OA，避免共享curl_cffi session的线程安全问题"""
            import types
            # 创建轻量代理对象，复制self的属性但使用独立session
            tmp = types.SimpleNamespace()
            for attr in ['settings', '_oa_status_cache', '_oa_extra_urls',
                         '_log', '_stop_flag', '_pause_flag']:
                setattr(tmp, attr, getattr(self, attr, None))
            if _HAS_CURL_CFFI:
                tmp.session = curl_requests.Session(impersonate="chrome120")
            else:
                tmp.session = curl_requests.Session()
            try:
                # 绑定方法到临时对象
                bound_func = func.__get__(tmp)
                pdf_url, src_label = bound_func(doi)
                # 同步OA状态回主对象（OpenAlex方法会设置_oa_status_cache）
                if tmp._oa_status_cache != "unknown":
                    self._oa_status_cache = tmp._oa_status_cache
                # 同步OpenAlex多候选URL
                if getattr(tmp, '_oa_extra_urls', None):
                    self._oa_extra_urls = tmp._oa_extra_urls
                return name, (pdf_url, src_label)
            except Exception:
                return name, (None, None)
            finally:
                try:
                    tmp.session.close()
                except Exception:
                    pass

        oa_executor = ThreadPoolExecutor(max_workers=5)
        future_map = {
            oa_executor.submit(_query_oa, name, func): name
            for name, func in oa_sources
        }
        try:
            for future in as_completed(future_map, timeout=9):
                try:
                    name, (pdf_url, src_label) = future.result()
                    if pdf_url and not _is_bare_doi_redirect(pdf_url):
                        oa_results[name] = (pdf_url, src_label)
                except Exception:
                    pass
        except TimeoutError:
            pass
        finally:
            # 不等待慢API线程（如Europe PMC检索），避免退出线程池时被拖到超时
            oa_executor.shutdown(wait=False, cancel_futures=True)

        # 候选URL去重（OpenAlex主候选/备用、各API之间可能重复）
        attempted_pdf_urls = set()

        def _try_candidate(pdf_url, label):
            """下载一个OA候选直链，单次尝试、不重试（还有其他候选/源）"""
            norm = _norm_pdf_url(pdf_url)
            if norm in attempted_pdf_urls or domain_circuit_open(pdf_url):
                return False, 0, "重复或熔断"
            attempted_pdf_urls.add(norm)
            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
            return self._download_pdf(pdf_url, save_path, doi, retries=0)

        # 按原优先级顺序尝试下载
        for oa_name, _ in oa_sources:
            if self._stop_flag.is_set():
                result.error = "用户取消"
                return result
            if oa_name not in oa_results:
                continue
            pdf_url, src_label = oa_results[oa_name]
            self._log(f"  → {src_label}: 下载中...", "info")
            ok, size, err = _try_candidate(pdf_url, src_label)
            if ok:
                result.success = True
                result.filepath = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                result.file_size = size
                result.source_used = pdf_url
                if not result.title:
                    result.title = doi
                self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                return result
            else:
                self._log(f"  下载失败: {err}", "info")

        # 4.5 尝试OpenAlex多候选URL（机构库等备用PDF）
        if self._oa_extra_urls:
            for extra_url, extra_label in self._oa_extra_urls:
                if self._stop_flag.is_set():
                    break
                if _is_bare_doi_redirect(extra_url):
                    continue
                self._log(f"  → {extra_label}备用: 下载中...", "info")
                ok, size, err = _try_candidate(extra_url, extra_label)
                if ok:
                    result.success = True
                    result.filepath = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                    result.file_size = size
                    result.source_used = extra_url
                    if not result.title:
                        result.title = doi
                    self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                    return result
                else:
                    self._log(f"  下载失败: {err}", "info")

        # 5. Crossref 直接PDF链接
        if cr_meta and cr_meta.get('pdf_url'):
            self._log("  尝试出版商PDF...", "info")
            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
            try:
                resp = self.session.get(cr_meta['pdf_url'], timeout=timeout, stream=True, allow_redirects=True)
                if resp.status_code == 200:
                    ok, size, err = self._save_response_pdf(resp, save_path)
                    if ok:
                        result.success = True
                        result.filepath = save_path
                        result.file_size = size
                        result.source_used = cr_meta['pdf_url']
                        self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                        return result
            except Exception:
                pass

        # 6. DOI重定向 + /pdf后缀
        self._log("  解析DOI重定向...", "info")
        real_url = self._resolve_doi_url(doi)
        if real_url:
            if not result.landing_url:
                result.landing_url = real_url
            self._log(f"  → 文献页面: {real_url[:60]}", "info")

            # 解析landing page的citation_pdf_url meta标签
            meta_pdf_url = None
            try:
                landing_resp = self.session.get(real_url, timeout=timeout, allow_redirects=True,
                                                headers={'Accept': 'text/html,*/*'})
                if landing_resp.status_code == 200 and 'html' in landing_resp.headers.get('Content-Type', '').lower():
                    landing_html = landing_resp.text
                    # citation_pdf_url
                    m = re.search(r'<meta[^>]+name=["\']citation_pdf_url["\'][^>]+content=["\']([^"\']+)["\']',
                                  landing_html, re.I)
                    if not m:
                        m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']citation_pdf_url["\']',
                                      landing_html, re.I)
                    if m:
                        meta_pdf_url = m.group(1)
                        self._log(f"  发现citation_pdf_url: {meta_pdf_url[:60]}", "info")
                    # 也检查dc.identifier或prism.publicationName中的PDF链接
                    if not meta_pdf_url:
                        m2 = re.search(r'<meta[^>]+(?:name|property)=["\'](?:dc\.identifier|prism\.doi)["\'][^>]+content=["\']([^"\']+\.pdf[^"\']*)["\']',
                                       landing_html, re.I)
                        if m2:
                            meta_pdf_url = m2.group(1)
                landing_resp.close()
            except Exception:
                pass

            # 优先尝试citation_pdf_url
            if meta_pdf_url:
                try:
                    headers = {'Accept': 'application/pdf,*/*', 'Referer': real_url}
                    resp = self.session.get(meta_pdf_url, timeout=timeout,
                                            stream=True, allow_redirects=True, headers=headers)
                    if resp.status_code == 200:
                        ct = resp.headers.get('Content-Type', '')
                        is_pdf = 'pdf' in ct.lower()
                        first_chunk = None
                        if not is_pdf:
                            first_chunk = next(resp.iter_content(65536), None)
                            is_pdf = first_chunk and first_chunk[:5] == b'%PDF-'
                        if is_pdf:
                            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                            ok, size, err = self._save_response_pdf(resp, save_path, first_chunk=first_chunk)
                            if ok:
                                result.success = True
                                result.filepath = save_path
                                result.file_size = size
                                result.source_used = meta_pdf_url
                                self._log(f"  ✓ citation_pdf_url下载成功！{size/1024:.0f}KB", "success")
                                return result
                    resp.close()
                except Exception:
                    pass

            # 根据出版社构造PDF候选URL
            pdf_candidates = []
            url_lower = real_url.lower()
            if 'onlinelibrary.wiley.com' in url_lower:
                # Wiley: epdf/pdfdirect/pdf
                for path in ('/doi/epdf/', '/doi/pdfdirect/', '/doi/pdf/', '/doi/fullpdf/'):
                    pdf_candidates.append(f'https://onlinelibrary.wiley.com{path}{doi}')
            elif 'apsjournals.apsnet.org' in url_lower:
                # APS Plant Disease
                pdf_candidates.append(f'https://apsjournals.apsnet.org/doi/pdf/{doi}?download=true')
                pdf_candidates.append(f'https://apsjournals.apsnet.org/doi/epdf/{doi}')
            elif 'link.springer.com' in url_lower:
                # Springer
                pdf_candidates.append(f'https://link.springer.com/content/pdf/{doi}.pdf')
            elif 'tandfonline.com' in url_lower:
                # Taylor & Francis
                pdf_candidates.append(real_url.rstrip('/') + '/pdf')
            else:
                # 通用后缀
                for suffix in ('/pdf', '/pdf?download=true', '?download=pdf'):
                    pdf_candidates.append(real_url.rstrip('/') + suffix)

            for pdf_candidate in pdf_candidates:
                if self._stop_flag.is_set():
                    break
                try:
                    # 对Wiley/APS使用不同impersonate尝试
                    headers = {'Accept': 'application/pdf,*/*', 'Referer': real_url}
                    resp = self.session.get(pdf_candidate, timeout=timeout,
                                            stream=True, allow_redirects=True, headers=headers)
                    if resp.status_code == 200:
                        ct = resp.headers.get('Content-Type', '')
                        if 'pdf' in ct.lower():
                            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                            ok, size, err = self._save_response_pdf(resp, save_path)
                            if ok:
                                result.success = True
                                result.filepath = save_path
                                result.file_size = size
                                result.source_used = pdf_candidate
                                self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                                return result
                        else:
                            first_chunk = next(resp.iter_content(65536), None)
                            if first_chunk and first_chunk[:5] == b'%PDF-':
                                save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                                ok, size, err = self._save_response_pdf(resp, save_path, first_chunk=first_chunk)
                                if ok:
                                    result.success = True
                                    result.filepath = save_path
                                    result.file_size = size
                                    result.source_used = pdf_candidate
                                    self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                                    return result
                    resp.close()
                except Exception:
                    pass

        # 7. 中文DOI chndoi解析（非cnki前缀但chndoi有记录的）
        if not self._is_chinese_doi(doi) and (not real_url or "chndoi.org" in real_url):
            self._log("  尝试中文DOI解析...", "info")
            cnki_url, _, chn_meta2 = self._resolve_chndoi(doi)
            if chn_meta2:
                for k, v in chn_meta2.items():
                    if v and (k not in combined_meta or not combined_meta[k]):
                        combined_meta[k] = v
                        setattr(result, k, v)
            if cnki_url:
                result.landing_url = cnki_url
                try:
                    resp = self.session.get(cnki_url, timeout=timeout, allow_redirects=True)
                    if resp.status_code == 200 and 'html' in resp.headers.get('Content-Type', ''):
                        if not resp.encoding or resp.encoding.lower() == 'iso-8859-1':
                            resp.encoding = resp.apparent_encoding or 'utf-8'
                        if not self._is_login_page(resp.text, resp.url):
                            pdf_url = self._extract_pdf_url(resp.text, resp.url)
                            if pdf_url:
                                self._log("  → 找到PDF链接，下载中...", "info")
                                save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                                ok, size, err = self._download_pdf(pdf_url, save_path, doi)
                                if ok:
                                    result.success = True
                                    result.filepath = save_path
                                    result.file_size = size
                                    result.source_used = cnki_url
                                    self._log(f"  ✓ 下载成功！{size/1024:.0f}KB", "success")
                                    return result
                except Exception:
                    pass

        # 8. URL模板并行尝试（连续线程池：全部源一次性入队，首个成功即取消其余）
        total_sources = len(self.sources)
        scihub_blocked = threading.Event()  # Sci-Hub验证码标志
        template_workers = min(10, max(4, int(self.settings.get("concurrent_downloads", 3)) * 3))
        src_timeout = self.settings.get("timeout", 20)
        src_connect_timeout = min(6, max(4, src_timeout // 3))

        # 已知对闭源文献必定403的付费墙域名（OpenAlex确认closed时跳过）
        _PAYWALL_DOMAINS = frozenset([
            'onlinelibrary.wiley.com', 'www.tandfonline.com',
            'www.sciencedirect.com', 'ieeexplore.ieee.org', 'dl.acm.org',
            'journals.sagepub.com', 'www.emerald.com',
            'www.worldscientific.com', 'www.ingentaconnect.com',
            'www.liebertpub.com',
        ])

        def _try_source(source_tmpl, idx):
            """尝试单个下载源，返回 (success, result_dict, scihub_blocked_flag)"""
            if self._stop_flag.is_set():
                return False, None, False
            self._wait_if_paused()
            url = source_tmpl.format(doi=quote(doi, safe='/'))
            mdom = re.match(r'https?://([^/]+)', url)
            site_name = mdom.group(1) if mdom else url[:40]
            # Sci-Hub镜像：一旦遇到验证码，跳过所有后续镜像
            if 'sci-hub' in site_name and scihub_blocked.is_set():
                return False, None, False
            # OpenAlex确认闭源时，跳过必定403的付费墙域名
            if self._oa_status_cache == "closed" and site_name in _PAYWALL_DOMAINS:
                return False, None, False
            # 闭源文献：跳过OA出版商/索引/高校库（合法绿色OA已由OpenAlex/Unpaywall检索），
            # 保留 Sci-Hub、中文渠道与通用源；状态为 unknown 时不跳过，保证召回
            if (self._oa_status_cache == "closed" and not self._is_chinese_doi(doi)
                    and _is_oa_only_host(site_name)):
                return False, None, False
            # 域名熔断：本进程内反复超时/被拒的域名直接跳过
            if domain_circuit_open(url):
                return False, None, False
            need_login = any(s in url for s in LOGIN_REQUIRED_SITES)
            login_tag = " [需登录]" if need_login else ""
            self._log(f"  [{idx}/{total_sources}] {site_name}{login_tag}", "info")

            # 每个线程使用独立session（curl_cffi session非线程安全）
            if _HAS_CURL_CFFI:
                local_session = curl_requests.Session(impersonate="chrome120")
            else:
                local_session = curl_requests.Session()
            local_session.headers.update(DEFAULT_HEADERS)
            if self.proxies:
                local_session.proxies.update(self.proxies)

            try:
                # 仅对 429/5xx 最多重试1次；401/403/404/网络超时立即返回（重试价值低且拖慢整体）
                for attempt in range(2):
                    if self._stop_flag.is_set():
                        return False, None, False
                    try:
                        resp = local_session.get(url, timeout=(src_connect_timeout, 10), allow_redirects=True)
                        final_u = getattr(resp, 'url', url) or url
                        if resp.status_code in (401, 403):
                            record_domain_outcome(final_u, 'deny')
                            self._log(f"  → {site_name}: 访问被拒绝({resp.status_code})", "info")
                            resp.close()
                            return False, None, False
                        if resp.status_code == 404:
                            record_domain_outcome(final_u, 'notfound')
                            self._log(f"  → {site_name}: 未找到(404)", "info")
                            resp.close()
                            return False, None, False
                        if resp.status_code == 429:
                            record_domain_outcome(final_u, 'deny')
                            resp.close()
                            if attempt == 0:
                                time.sleep(1)
                                continue
                            return False, None, False
                        if resp.status_code >= 500:
                            resp.close()
                            if attempt == 0:
                                time.sleep(0.5)
                                continue
                            return False, None, False
                        if resp.status_code != 200:
                            resp.close()
                            return False, None, False

                        content_type = resp.headers.get('Content-Type', '')
                        # 直接是PDF
                        if 'application/pdf' in content_type or 'pdf' in content_type.lower():
                            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                            ok, size, err = self._save_response_pdf(resp, save_path)
                            resp.close()
                            if ok:
                                record_domain_outcome(final_u, 'ok')
                                return True, {'filepath': save_path, 'size': size,
                                              'source': source_tmpl, 'title': doi}, False
                            return False, None, False

                        first_chunk = next(resp.iter_content(65536), None)
                        if first_chunk and first_chunk[:5] == b'%PDF-':
                            save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta))
                            ok, size, err = self._save_response_pdf(resp, save_path, first_chunk=first_chunk)
                            resp.close()
                            if ok:
                                record_domain_outcome(final_u, 'ok')
                                return True, {'filepath': save_path, 'size': size,
                                              'source': source_tmpl, 'title': doi}, False
                            return False, None, False

                        if not resp.encoding or resp.encoding.lower() == 'iso-8859-1':
                            resp.encoding = resp.apparent_encoding or 'utf-8'
                        html = resp.text
                        if self._is_login_page(html, resp.url):
                            dm = re.match(r'https?://([^/]+)', resp.url)
                            self._log(f"  ⚠ {dm.group(1) if dm else site_name} 需要登录", "warning")
                            resp.close()
                            return False, None, False
                        if self._is_captcha_page(html, resp.url):
                            record_domain_outcome(final_u, 'deny')
                            self._log(f"  → {site_name}: 需要人机验证，跳过", "info")
                            sh = 'sci-hub' in site_name
                            resp.close()
                            return False, None, sh

                        record_domain_outcome(final_u, 'ok')
                        pdf_url = self._extract_pdf_url(html, resp.url)
                        page_meta = self._extract_metadata(html)
                        # 记录landing页面
                        if not result.landing_url and resp.url and 'doi.org' not in resp.url:
                            result.landing_url = resp.url

                        # 中国期刊网showArticleFile.do流程（如chinaagrisci.com）
                        if not pdf_url and 'showArticleFile.do' in html:
                            article_id = None
                            m_id = re.search(r'id=(\d+)', html)
                            if m_id:
                                article_id = m_id.group(1)
                            if not article_id:
                                m_id = re.search(r'articleId["\s:=]+(\d+)', html)
                                if m_id:
                                    article_id = m_id.group(1)
                            if article_id:
                                base_match = re.match(r'(https?://[^/]+/[^/]+)', resp.url)
                                if base_match:
                                    base_url = base_match.group(1)
                                    show_url = base_url + '/EN/article/showArticleFile.do'
                                    try:
                                        show_resp = local_session.post(
                                            show_url,
                                            data={'attachType': 'PDF', 'id': article_id, 'json': 'true'},
                                            timeout=10,
                                            headers={'Referer': resp.url,
                                                     'X-Requested-With': 'XMLHttpRequest'})
                                        show_text = show_resp.text.strip()
                                        if show_text.startswith('[json]'):
                                            show_data = json.loads(show_text[6:])
                                            if show_data.get('status') == 1 and show_data.get('pdfUrl'):
                                                pdf_url = show_data['pdfUrl']
                                                self._log(f"  → {site_name}: showArticleFile获取PDF链接", "info")
                                    except Exception:
                                        pass

                        if not pdf_url:
                            resp.close()
                            return False, {'page_meta': page_meta}, False

                        self._log(f"  → {site_name}: 找到PDF，下载中...", "info")
                        save_path = os.path.join(save_dir, self._make_filename(doi, combined_meta, page_meta))
                        ok, size, err = self._download_pdf(pdf_url, save_path, doi,
                                                           session=local_session, retries=1,
                                                           referer=resp.url)
                        resp.close()
                        if ok:
                            return True, {'filepath': save_path, 'size': size,
                                          'source': source_tmpl, 'page_meta': page_meta}, False
                        return False, {'page_meta': page_meta}, False
                    except Exception as e:
                        low = str(e).lower()
                        if any(k in low for k in ('timed out', 'timeout', 'connection', 'curl:',
                                                 'ssl', 'resolve', 'dns', 'failed to perform',
                                                 "couldn't connect", 'could not connect')):
                            record_domain_outcome(url, 'net')
                        # 网络/解析异常不重试：同域名短时间重试价值低，交由域名熔断与其他源处理
                        return False, None, False
            finally:
                try:
                    local_session.close()
                except Exception:
                    pass
            return False, None, False

        # 连续线程池：所有源一次性入队，按完成顺序处理；首个成功/停止即取消未开始任务
        ex = ThreadPoolExecutor(max_workers=template_workers)
        future_map = {}
        try:
            for idx, src in enumerate(self.sources, 1):
                if self._stop_flag.is_set():
                    result.error = "用户取消"
                    return result
                future_map[ex.submit(_try_source, src, idx)] = (src, idx)

            for future in as_completed(future_map):
                if self._stop_flag.is_set():
                    result.error = "用户取消"
                    return result
                try:
                    success, data, sh_blocked = future.result()
                except Exception:
                    continue
                if sh_blocked:
                    scihub_blocked.set()
                if success and data:
                    result.success = True
                    result.filepath = data['filepath']
                    result.file_size = data['size']
                    result.source_used = data['source']
                    if not result.title:
                        result.title = data.get('title', doi)
                    self._log(f"  ✓ 下载成功！{data['size']/1024:.0f}KB", "success")
                    return result
                if data and 'page_meta' in data:
                    pm = data['page_meta']
                    if pm.get('title') and (not combined_meta.get('title') or
                        len(pm['title']) > len(combined_meta.get('title', ''))):
                        result.title = pm['title']
                        combined_meta['title'] = pm['title']
                    if pm.get('authors'):
                        result.authors = pm['authors']
                    if pm.get('year'):
                        result.year = pm['year']
                    if pm.get('journal'):
                        result.journal = pm['journal']
        finally:
            # 不等待仍在阻塞的慢请求；其session会在请求结束后的finally中自行关闭
            ex.shutdown(wait=False, cancel_futures=True)

        # 根据是否找到landing页面判断失败原因
        if not result.landing_url:
            result.landing_url = self.build_landing_url(doi)
        if result.landing_url:
            # 有landing页面说明文献存在但可能是付费墙，使用缓存的OA状态
            oa_check = self._oa_status_cache if not self._is_chinese_doi(doi) else "unknown"
            if oa_check == "closed":
                result.error = "付费墙文献，可右键「文献求助」获取"
            else:
                result.error = "自动下载未成功，可双击在浏览器中打开手动下载"
        else:
            result.error = "所有下载源均未找到该文献"
        self._log(f"  ✗ 下载失败: {result.error}", "error")
        return result
