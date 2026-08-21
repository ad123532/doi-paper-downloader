# -*- coding: utf-8 -*-
"""文献求助数据管理模块"""
import os, json, time
from config import get_app_dir

# 默认求助网站（从下载源中筛选有网页检索/求助功能的站点）
DEFAULT_HELP_SITES = [
    # ── 一、文献传递 / 互助社区 ──
    {
        "name": "全国图书馆参考咨询联盟",
        "url": "http://www.ucdrs.net/search?sw={doi}",
        "desc": "免费文献传递，注册后申请，1-2天到邮箱",
        "need_email": True
    },
    {
        "name": "科研通(Ablesci)",
        "url": "https://www.ablesci.com/",
        "desc": "学术文献互助社区，积分求助，站内搜索DOI",
        "need_email": False
    },
    {
        "name": "小木虫论文求助",
        "url": "http://muchong.com/bbs/search.php?wd={doi}&fid=0",
        "desc": "论坛发帖求助，网友互助",
        "need_email": False
    },
    {
        "name": "百链学术(读秀)",
        "url": "https://www.duxiu.com/search?sw={doi}",
        "desc": "读秀/百链文献传递，需机构登录",
        "need_email": True
    },
    {
        "name": "纬度学术",
        "url": "https://spis.hnlat.com/",
        "desc": "纬度学术搜索，需校园网IP或机构账号，打开后在站内搜索DOI",
        "need_email": False
    },
    # ── 二、免费全文直接获取 ──
    {
        "name": "Sci-Hub",
        "url": "https://sci-hub.ru/{doi}",
        "desc": "免费获取付费论文PDF，镜像可能变化",
        "need_email": False
    },
    {
        "name": "Sci-Hub镜像(ren)",
        "url": "https://sci-hub.ren/{doi}",
        "desc": "Sci-Hub备用镜像",
        "need_email": False
    },
    {
        "name": "Sci-Net",
        "url": "https://sci-net.xyz/{doi}",
        "desc": "Sci-Hub衍生站，免费全文",
        "need_email": False
    },
    {
        "name": "PubMed",
        "url": "https://pubmed.ncbi.nlm.nih.gov/?term={doi}",
        "desc": "生物医学文献检索，部分免费全文",
        "need_email": False
    },
    {
        "name": "arXiv",
        "url": "https://arxiv.org/search/?query={doi}&searchtype=all",
        "desc": "预印本搜索，物理/数学/计算机等",
        "need_email": False
    },
    {
        "name": "bioRxiv",
        "url": "https://www.biorxiv.org/search/{doi}",
        "desc": "生物预印本搜索",
        "need_email": False
    },
    {
        "name": "medRxiv",
        "url": "https://www.medrxiv.org/search/{doi}",
        "desc": "医学预印本搜索",
        "need_email": False
    },
    {
        "name": "ChemRxiv",
        "url": "https://chemrxiv.org/engage/chemrxiv/search-dashboard?query={doi}",
        "desc": "化学预印本搜索",
        "need_email": False
    },
    # ── 三、中文学术站点 ──
    {
        "name": "知网检索",
        "url": "https://kns.cnki.net/kns8s/defaultresult/index?kw={doi}",
        "desc": "CNKI知网检索，需登录/机构访问",
        "need_email": False
    },
    {
        "name": "万方数据",
        "url": "https://s.wanfangdata.com.cn/paper?q={doi}",
        "desc": "万方中文学术数据库",
        "need_email": False
    },
    {
        "name": "维普期刊",
        "url": "https://qikan.cqvip.com/Qikan/Search/Index?key={doi}",
        "desc": "维普中文期刊，需登录",
        "need_email": False
    },
    {
        "name": "PubScholar公益学术",
        "url": "https://pubscholar.cn/paper/{doi}",
        "desc": "公益学术平台，免费资源聚合",
        "need_email": False
    },
    # ── 四、学术搜索引擎 ──
    {
        "name": "百度学术",
        "url": "https://xueshu.baidu.com/s?wd={doi}",
        "desc": "中文文献检索，查看免费全文链接",
        "need_email": False
    },
    {
        "name": "谷粉学术",
        "url": "https://gfsoso.99lb.net/scholar.html?q={doi}",
        "desc": "谷歌学术镜像，多源聚合，无需翻墙",
        "need_email": False
    },
    {
        "name": "谷歌学术",
        "url": "https://scholar.google.com/scholar?q={doi}",
        "desc": "全球学术搜索，需科学上网",
        "need_email": False
    },
    {
        "name": "Semantic Scholar",
        "url": "https://www.semanticscholar.org/search?q={doi}",
        "desc": "AI学术搜索，自动找OA PDF",
        "need_email": False
    },
    {
        "name": "Bohrium",
        "url": "https://www.bohrium.com/search?q={doi}",
        "desc": "玻尔学术搜索，需登录",
        "need_email": False
    },
    {
        "name": "皮旦团科学中心",
        "url": "https://www.pidantuan.com/{doi}",
        "desc": "文献互助平台，需登录",
        "need_email": False
    },
    # ── 五、学术社交网络 ──
    {
        "name": "ResearchGate",
        "url": "https://www.researchgate.net/search/publication?q={doi}",
        "desc": "可直接请求作者全文",
        "need_email": False
    },
    # ── 六、DOI解析 ──
    {
        "name": "DOI官方解析",
        "url": "https://doi.org/{doi}",
        "desc": "自动跳转到出版社页面",
        "need_email": False
    },
]

# 状态定义
STATUS_PENDING = "待求助"
STATUS_REQUESTED = "已求助"
STATUS_RECEIVED = "已收到"
STATUS_FAILED = "未找到"
STATUS_CANCELLED = "已取消"

ALL_STATUSES = [STATUS_PENDING, STATUS_REQUESTED, STATUS_RECEIVED, STATUS_FAILED, STATUS_CANCELLED]

STATUS_COLORS = {
    STATUS_PENDING: "#86909C",
    STATUS_REQUESTED: "#4D6BFE",
    STATUS_RECEIVED: "#00B42A",
    STATUS_FAILED: "#F53F3F",
    STATUS_CANCELLED: "#C9CDD4",
}


def get_help_path():
    return os.path.join(get_app_dir(), "help_requests.json")


def load_help_data():
    """加载求助数据，返回 {email, sites, records}"""
    path = get_help_path()
    default = {
        "email": "",
        "sites": DEFAULT_HELP_SITES[:],
        "records": []
    }
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if "records" not in data:
            data["records"] = []
        if "email" not in data:
            data["email"] = ""
        # 合并默认网站：将默认列表中有但用户列表中没有的网站追加进去
        # 同时更新已有网站的URL（修复旧版错误链接）
        existing_names = {s.get("name", ""): s for s in data.get("sites", [])}
        sites = data.get("sites", [])
        for ds in DEFAULT_HELP_SITES:
            if ds["name"] not in existing_names:
                sites.append(ds)
            else:
                # 更新已有网站的URL和描述（修复旧版错误链接）
                existing = existing_names[ds["name"]]
                if existing.get("url") != ds["url"]:
                    existing["url"] = ds["url"]
                if existing.get("desc") != ds["desc"]:
                    existing["desc"] = ds["desc"]
        data["sites"] = sites
        return data
    except Exception:
        return default


def save_help_data(data):
    path = get_help_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def add_help_record(data, doi, title, site_name, email, note=""):
    record = {
        "id": str(int(time.time() * 1000)),
        "doi": doi,
        "title": title or "",
        "site_name": site_name,
        "email": email or data.get("email", ""),
        "status": STATUS_REQUESTED,
        "request_time": time.strftime("%Y-%m-%d %H:%M"),
        "receive_time": "",
        "note": note
    }
    data["records"].insert(0, record)
    save_help_data(data)
    return record


def update_record_status(data, record_id, status, note=None):
    for r in data["records"]:
        if r["id"] == record_id:
            r["status"] = status
            if status == STATUS_RECEIVED:
                r["receive_time"] = time.strftime("%Y-%m-%d %H:%M")
            if note is not None:
                r["note"] = note
            save_help_data(data)
            return True
    return False


def delete_records(data, indices):
    """按索引列表删除记录"""
    indices_set = set(indices)
    data["records"] = [r for i, r in enumerate(data["records"]) if i not in indices_set]
    save_help_data(data)


def add_site(data, name, url, desc="", need_email=False):
    site = {"name": name, "url": url, "desc": desc, "need_email": need_email}
    data["sites"].append(site)
    save_help_data(data)
    return site


def delete_site(data, index):
    if 0 <= index < len(data["sites"]):
        data["sites"].pop(index)
        save_help_data(data)
        return True
    return False


def build_help_url(site, doi=""):
    """根据网站模板生成求助URL"""
    url = site.get("url", "")
    if doi:
        url = url.replace("{doi}", doi)
    return url
