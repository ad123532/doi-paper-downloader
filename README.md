# DOI 文献批量下载工具

免费开源的学术文献 PDF 批量下载桌面工具，输入 DOI 即可自动从 88+ 个学术源检索并下载全文。

## 功能

- 批量 DOI 输入 / Excel / TXT 导入，一键下载
- 88+ 下载源自动尝试：Europe PMC、OpenAlex、Unpaywall、DOAJ、MDPI、Frontiers、Nature、BMC、各高校机构库等
- 中文期刊支持：知网/万方/维普 DOI 识别、中国期刊官网自动发现
- 断点续传、失败重试、并发下载、网速限制
- 元数据导出：BibTeX、GB/T 7714、CSV
- 浅色/深色主题，商务极简界面
- 崩溃自动恢复任务队列
- 完全离线可用，不采集隐私数据

## 快速开始

```bash
# 1. 安装依赖
pip install -r requirements.txt

# 2. 运行
python main.py
```

### 打包为 EXE

```bash
pip install pyinstaller
build.bat
```

## 使用

1. 粘贴 DOI（每行一个，或从 Word/Excel 直接复制）
2. 点击「添加到队列」→ 自动验证文献信息
3. 点击「开始下载」→ 自动多源尝试
4. 右键可复制引用、在浏览器中打开、重新下载

## 文件命名

在设置中自定义，支持 `{title}` `{authors}` `{year}` `{doi}` `{journal}` 变量。

## 隐私

- 不采集文档、浏览记录、剪贴板等任何本地数据
- 无后台驻留、无静默上传
- 缓存退出自动清除
- 仅访问文献源接口，权限最小化

## 技术栈

Python 3.8+ · tkinter · curl_cffi（TLS 指纹模拟）· BeautifulSoup4 · openpyxl

## 项目结构

```
main.py            入口
gui.py             界面
downloader.py      下载引擎
config.py          下载源配置
history.py         历史记录与崩溃恢复
help_request.py    文献求助
```

## 协议

[MIT](LICENSE) — 仅用于下载合法开放获取文献，请遵守出版商版权条款。
