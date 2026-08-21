# -*- coding: utf-8 -*-
"""
DOI 文献批量下载工具 - 主入口
直接运行此文件启动程序：python main.py
"""

import sys
import os
import logging
import threading
import traceback
from tkinter import messagebox

# 确保能导入同目录下的模块
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from gui import App as DOIDownloaderApp


def _report_fatal_error(exc_type, exc_value, exc_traceback):
    """Make pythonw failures visible and retain a diagnostic log."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    logging.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_traceback))
    try:
        messagebox.showerror("DOI downloader error",
                             "The application encountered an unexpected error.\n"
                             "Details were saved to doi_downloader.log.")
    except Exception:
        pass


def main():
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "doi_downloader.log")
    logging.basicConfig(filename=log_path, encoding="utf-8", level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(threadName)s %(message)s")
    sys.excepthook = _report_fatal_error
    threading.excepthook = lambda args: _report_fatal_error(
        args.exc_type, args.exc_value, args.exc_traceback)
    app = DOIDownloaderApp()
    app.run()


if __name__ == "__main__":
    main()
