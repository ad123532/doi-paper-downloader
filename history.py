# -*- coding: utf-8 -*-
"""
历史记录与崩溃恢复模块
- 下载历史保存在本地 history.json
- 崩溃时自动保存当前任务队列
- 退出时可选择清除记录
"""

import json
import os
import time
from config import get_app_dir


def get_history_path():
    return os.path.join(get_app_dir(), "history.json")


def get_crash_path():
    return os.path.join(get_app_dir(), "crash_recovery.json")


def load_history():
    """加载下载历史"""
    path = get_history_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []
    return []


def save_history(history):
    """保存下载历史"""
    path = get_history_path()
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(history, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def add_history_record(record):
    """添加一条历史记录"""
    history = load_history()
    record['time'] = time.strftime("%Y-%m-%d %H:%M:%S")
    history.insert(0, record)
    # 最多保留500条
    history = history[:500]
    save_history(history)


def delete_history_records(indices):
    """删除指定索引的历史记录（索引为当前显示顺序，从0开始）"""
    history = load_history()
    # 从大到小排序删除，避免索引偏移
    for i in sorted(indices, reverse=True):
        if 0 <= i < len(history):
            history.pop(i)
    save_history(history)


def clear_history():
    """清空历史记录"""
    path = get_history_path()
    if os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


def save_crash_queue(doi_list, settings):
    """崩溃前保存当前任务队列"""
    path = get_crash_path()
    try:
        data = {
            'doi_list': doi_list,
            'settings': settings,
            'time': time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def load_crash_queue():
    """加载崩溃时的任务队列"""
    path = get_crash_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def clear_crash_queue():
    """清除崩溃恢复文件"""
    path = get_crash_path()
    if os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass
