# -*- coding: utf-8 -*-
"""
配置管理模块
- 所有可配置参数集中在此，方便用户修改
- 配置保存在程序目录下 config.json
- 退出时自动清除临时缓存
"""

import json
import os
import sys

# ============================================================
# 默认下载源列表（用户可在界面中增删，也可直接在此修改）
# 格式说明：{doi} 会被替换为 DOI
# 程序会按顺序尝试，第一个成功即停止
# 排序依据：实测成功率 > 资源库规模 > 访问量 > 反爬强度
# ============================================================
DEFAULT_SOURCES = [
    # ===== 第一梯队：高成功率 + 超大资源库 + 直连无反爬 =====
    "https://europepmc.org/articles/{doi}?pdf=render",   # Europe PMC（PMC全文库，数百万OA论文，实测成功率最高）
    "https://www.frontiersin.org/articles/{doi}/pdf",    # Frontiers（100+OA期刊，直连稳定）
    "https://res.mdpi.com/d_attachment/{doi}",           # MDPI CDN（400+期刊，CDN直连无反爬）
    "https://www.mdpi.com/{doi}/pdf",                    # MDPI主站（备用，有反爬时CDN已先成功）
    "https://www.nature.com/articles/{doi}.pdf",         # Nature（顶级期刊，curl_cffi可下）
    "https://arxiv.org/pdf/{doi}",                       # arXiv（200万+预印本，物理/CS/数学）
    "https://www.biorxiv.org/content/{doi}v1.full.pdf",  # bioRxiv（生物医学预印本）
    "https://www.medrxiv.org/content/{doi}v1.full.pdf",  # medRxiv（医学预印本）
    "https://www.ncbi.nlm.nih.gov/pmc/utils/oa/oa.fcgi?id={doi}",  # PMC OA API（与Europe PMC同源）
    "https://link.springer.com/content/pdf/{doi}.pdf",   # Springer（大型出版社，部分OA）
    "https://journals.plos.org/plosone/article/file?id={doi}&type=printable",  # PLOS（7本OA期刊）
    "https://www.pnas.org/doi/pdf/{doi}",                # PNAS（顶级OA）
    # ===== 第二梯队：中等成功率 + 专业领域OA出版社 =====
    "https://elifesciences.org/articles/{doi}.pdf",      # eLife
    "https://downloads.hindawi.com/journals/{doi}.pdf",  # Hindawi PDF直链
    "https://www.hindawi.com/journals/{doi}/",           # Hindawi（备用）
    "https://www.degruyter.com/document/doi/{doi}/pdf",  # De Gruyter
    "https://iopscience.iop.org/article/{doi}/pdf",      # IOP Science
    "https://journals.asm.org/doi/pdf/{doi}",            # ASM微生物学会
    "https://chemrxiv.org/doi/pdf/{doi}",                # ChemRxiv化学预印本
    "https://journals.biologists.com/{doi}",             # Company of Biologists
    "https://journals.aps.org/prl/pdf/{doi}",            # APS物理学会
    "https://preprints.org/?doi={doi}",                  # Preprints.org
    # ===== 第三梯队：OA聚合搜索 + 数据仓库（资源库大但需解析页面） =====
    "https://core.ac.uk/search?q={doi}",                 # CORE（2亿+OA论文聚合）
    "https://doaj.org/search/articles?source=%7B%22query%22%3A%7B%22query_string%22%3A%7B%22query%22%3A%22{doi}%22%7D%7D%7d",  # DOAJ（2万+OA期刊索引）
    "https://explore.openaire.eu/search/find?keyword={doi}",  # OpenAIRE（欧盟OA聚合）
    "https://www.base-search.net/Search/Results?lookfor={doi}",  # BASE（3亿+文档）
    "https://zenodo.org/record/{doi}",                   # Zenodo（CERN数据仓库）
    "https://figshare.com/articles/{doi}",               # figshare
    "https://datadryad.org/stash/dataset/{doi}",         # Dryad
    "https://osf.io/preprints/{doi}",                    # OSF Preprints
    "https://hal.science/{doi}/document",                # HAL法国开放科学
    # ===== 第四梯队：中文学术站点 =====
    "https://link.cnki.net/doi/{doi}",                   # 知网DOI解析
    "https://www.cnki.net/kcms/detail/detail.aspx?doi={doi}",
    "https://d.wanfangdata.com.cn/periodical/{doi}",     # 万方
    "https://s.wanfangdata.com.cn/paper?q={doi}",
    "http://qikan.cqvip.com/Qikan/Search/Index?key={doi}",  # 维普
    "https://www.sciengine.com/doi/{doi}",               # Science China
    "https://engine.scichina.com/publisher/scp/journal/{doi}",  # 科学出版社
    "https://pubscholar.cn/paper/{doi}",                 # PubScholar公益学术
    "https://sci-net.xyz/{doi}",                         # Sci-Net
    "https://www.ablesci.com/paper/{doi}",               # 科研通
    "https://www.ablesci.com/search?q={doi}",
    "https://www.pidantuan.com/{doi}",                   # 皮旦团
    "https://spis.hnlat.com/scholar?q={doi}",            # 纬度学术
    "https://www.blyun.com/search?sw={doi}",             # 百链学术
    # ===== 第五梯队：拉美/非洲OA（区域性，命中率低） =====
    "https://www.scielo.br/j/{doi}",                     # SciELO巴西
    "https://www.scielo.org.mx/{doi}",                   # SciELO墨西哥
    "https://www.redalyc.org/busquedaArticuloFiltros.oa?q={doi}",  # Redalyc
    "https://www.ajol.info/index.php/index/search?query={doi}",   # AJOL非洲
    # ===== 第六梯队：机构知识库（命中率低但偶尔有惊喜） =====
    "https://www.repository.cam.ac.uk/handle/{doi}",     # Cambridge
    "https://dash.harvard.edu/handle/{doi}",             # Harvard DASH
    "https://dspace.mit.edu/handle/{doi}",               # MIT DSpace
    "https://escholarship.org/doi/{doi}",                # eScholar
    "https://digitalcommons.unl.edu/cgi/viewcontent.cgi?article={doi}",  # Digital Commons
    "https://spiral.imperial.ac.uk/handle/{doi}",        # Imperial College
    "https://ora.ox.ac.uk/objects/{doi}",                # Oxford ORA
    "https://discovery.ucl.ac.uk/id/eprint/{doi}",       # UCL Discovery
    "https://www.duo.uio.no/handle/{doi}",               # Oslo DUO
    "https://helda.helsinki.fi/handle/{doi}",            # Helsinki
    "https://www.zora.uzh.ch/id/eprint/{doi}",           # Zurich ZORA
    "https://edoc.ub.uni-muenchen.de/{doi}",             # Munich edoc
    "https://publishup.uni-potsdam.de/frontdoor/index/index/docId/{doi}",  # Potsdam
    "https://www.rug.nl/research/portal/files/{doi}",    # Groningen
    "https://pure.tue.nl/ws/files/{doi}",                # Eindhoven
    "https://repository.upenn.edu/edoc/{doi}",           # UPenn
    "https://deepblue.lib.umich.edu/handle/{doi}",       # Michigan
    "https://kb.osu.edu/handle/{doi}",                   # Ohio State
    "https://repositories.lib.utexas.edu/handle/{doi}",  # UT Austin
    # ===== 中国期刊官网（OA，可能有免费PDF） =====
    "https://www.chinaagrisci.com/Jwk_zgnykxen/EN/{doi}",  # 中国农业科学(英文版)
    "https://www.chinacrops.org/Jwk_zwxb/EN/{doi}",         # 作物学报(英文版)
    # ===== 第七梯队：需登录/反爬强的出版社（403概率高，放后面） =====
    "https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}",  # Wiley（TLS指纹反爬）
    "https://www.tandfonline.com/doi/pdf/{doi}",         # Taylor & Francis（反爬）
    "https://www.sciencedirect.com/science/article/pii/{doi}/pdfft",  # ScienceDirect（反爬）
    "https://ieeexplore.ieee.org/stampPDF/getPDF.jsp?tp=&arnumber={doi}",  # IEEE
    "https://dl.acm.org/doi/pdf/{doi}",                  # ACM
    "https://journals.sagepub.com/doi/pdf/{doi}",        # SAGE
    "https://www.emerald.com/insight/content/doi/{doi}/full/pdf",  # Emerald
    "https://www.worldscientific.com/doi/pdf/{doi}",     # World Scientific
    "https://www.ingentaconnect.com/content/{doi}",      # Ingenta Connect
    "https://www.liebertpub.com/doi/pdf/{doi}",          # Mary Ann Liebert
    "https://www.omicsdi.org/dataset/{doi}",             # OmicsDI
    # ===== 第八梯队：Sci-Hub镜像（Cloudflare验证码，最后尝试） =====
    "https://sci-hub.ru/{doi}",
    "https://sci-hub.ren/{doi}",
    "https://sci-hub.st/{doi}",
    "https://sci-hub.se/{doi}",
    "https://sci-hub.wf/{doi}",
    "https://sci-hub.yt/{doi}",
    # ===== DOI解析（最终手段） =====
    "https://doi.org/{doi}",
]

# 需要登录的站点关键词（访问时会提醒用户）
LOGIN_REQUIRED_SITES = [
    "cnki.net", "kns.cnki.net", "link.cnki.net",  # 知网
    "wanfangdata.com.cn", "d.wanfangdata.com.cn",  # 万方
    "cqvip.com", "qikan.cqvip.com",                # 维普
    "blyun.com",                                   # 百链
    "spis.hnlat.com",                              # 纬度
    "ablesci.com",                                 # 科研通
    "pidantuan.com",                               # 皮旦团
    "bohrium.com",                                 # Bohrium
    "tandfonline.com",                             # Taylor & Francis
    "onlinelibrary.wiley.com",                     # Wiley
    "sciencedirect.com",                           # ScienceDirect
    "ieeexplore.ieee.org",                         # IEEE
    "dl.acm.org",                                  # ACM
    "journals.sagepub.com",                        # SAGE
    "emerald.com",                                 # Emerald
    "ingentaconnect.com",                          # Ingenta
    "worldscientific.com",                         # World Scientific
]

# ============================================================
# 默认请求头（模拟浏览器，可自行修改 User-Agent）
# ============================================================
DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.9,"
              "image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}

# ============================================================
# 默认设置（优化：更短超时、更少重试、更高并发）
# ============================================================
DEFAULT_SETTINGS = {
    "save_path": os.path.join(os.path.expanduser("~"), "Desktop", "文献PDF"),
    "naming_pattern": "{title}",          # 文件命名规则
    "request_interval": 1,                # 请求间隔（秒）
    "max_retries": 2,                     # 单个源最大重试次数
    "timeout": 20,                        # 请求超时（秒）
    "concurrent_downloads": 3,            # 并发下载数
    "speed_limit": 0,                     # 速度限制 KB/s，0=不限
    "theme": "light",                     # light / dark
    "sources": DEFAULT_SOURCES,
    "cache_dir": "",                      # 缓存目录，空=程序目录下temp
    "proxy": "",                          # 代理地址
    "auto_clear_cache": True,             # 退出自动清除缓存
}


def get_app_dir():
    """获取程序所在目录（兼容打包后的exe）"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def get_config_path():
    """获取配置文件路径"""
    return os.path.join(get_app_dir(), "config.json")


def get_cache_dir():
    """获取临时缓存目录"""
    return os.path.join(get_app_dir(), "temp_cache")


def load_config():
    """加载配置，不存在则返回默认配置"""
    path = get_config_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            cfg = DEFAULT_SETTINGS.copy()
            cfg.update(saved)
            # 如果保存的源数量与默认不同，更新为新的默认源
            if len(cfg.get("sources", [])) != len(DEFAULT_SOURCES):
                cfg["sources"] = DEFAULT_SOURCES
            return cfg
        except Exception:
            return DEFAULT_SETTINGS.copy()
    return DEFAULT_SETTINGS.copy()


def save_config(cfg):
    """保存配置到文件"""
    path = get_config_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def clear_cache():
    """清除临时缓存目录"""
    cache = get_cache_dir()
    if os.path.exists(cache):
        import shutil
        try:
            shutil.rmtree(cache, ignore_errors=True)
        except Exception:
            pass
