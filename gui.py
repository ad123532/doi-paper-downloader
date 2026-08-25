# -*- coding: utf-8 -*-
"""GUI - 1:1复刻参考图设计"""
import os, sys, time, threading, ctypes, re, webbrowser, queue, traceback, logging, gc
from concurrent.futures import ThreadPoolExecutor, as_completed
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from config import load_config, save_config, DEFAULT_SOURCES, clear_cache
from downloader import DOIDownloader
from history import (load_history, add_history_record, clear_history,
                     delete_history_records,
                     save_crash_queue, load_crash_queue, clear_crash_queue)
import help_request as hr

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    try: ctypes.windll.user32.SetProcessDpiAware()
    except Exception: pass

T = {
    "sidebar": "#F7F8FA", "main": "#FFFFFF", "card": "#FFFFFF",
    "page_bg": "#F7F8FA", "topbar": "#FFFFFF", "line": "#E8EDF4",
    "search_bg": "#F2F3F5", "nav_sel": "#4D6BFE", "nav_hover": "#EBEDF0",
    "fg": "#1D2129", "fg2": "#4E5969", "fg3": "#86909C", "fg4": "#C9CDD4",
    "border": "#E5E6EB", "border2": "#F2F3F5",
    "blue": "#4D6BFE", "blue_hover": "#3D5AE8", "blue_light": "#EEF1FE",
    "green": "#00B42A", "green_bg": "#E8F8ED",
    "red": "#F53F3F", "red_bg": "#FFECE8",
    "orange": "#FF7D00", "orange_bg": "#FFF3E8",
    "btn_bg": "#F2F3F5", "btn_hover": "#E5E6EB", "input_bg": "#FFFFFF",
    # 药丸状态色
    "pill_ok_bg": "#E8F8ED", "pill_ok_fg": "#00B42A",
    "pill_blue_bg": "#E8F0FF", "pill_blue_fg": "#4D6BFE",
    "pill_warn_bg": "#FFF3E8", "pill_warn_fg": "#FF7D00",
    "pill_err_bg": "#FFECE8", "pill_err_fg": "#F53F3F",
    "pill_gray_bg": "#F2F3F5", "pill_gray_fg": "#86909C",
}
FF = "Microsoft YaHei UI" if sys.platform == "win32" else "Segoe UI"
NAV = [("download","⇩","下载任务"),("list","☰","文献列表"),
       ("library","📂","本地文库"),("history","⟲","历史记录"),("help","❓","文献求助")]


class RoundedButton(tk.Canvas):
    """Canvas绘制的圆角按钮"""
    def __init__(self, parent, text, bg, fg, font, cmd, radius=20,
                 icon=None, outline_color=None, padx=20, pady=8,
                 hover_bg=None, width=None, **kw):
        # 先计算尺寸
        self._text = text; self._bg = bg; self._fg = fg; self._font = font
        self._cmd = cmd; self._radius = radius; self._icon = icon
        self._outline = outline_color; self._padx = padx; self._pady = pady
        self._hover_bg = hover_bg or bg; self._disabled = False
        self._cur_bg = bg; self._cur_fg = fg
        req_w = self._calc_w(); req_h = self._calc_h()
        super().__init__(parent, highlightthickness=0, bd=0, bg=parent.cget("bg"),
                         width=req_w, height=req_h, **kw)
        self.bind("<Configure>", lambda e: self._render())
        self.bind("<Button-1>", lambda e: self._cmd() if not self._disabled else None)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self._render()

    def _round_rect(self, x1, y1, x2, y2, r, **kw):
        pts = [x1+r,y1, x2-r,y1, x2,y1, x2,y1+r, x2,y2-r, x2,y2, x2-r,y2, x1+r,y2, x1,y2, x1,y2-r, x1,y1+r, x1,y1]
        return self.create_polygon(pts, smooth=True, **kw)

    def _render(self):
        self.delete("all")
        w = self.winfo_width(); h = self.winfo_height()
        if w < 2: w = self._calc_w()
        if h < 2: h = self._calc_h()
        r = min(self._radius, h//2, w//2)
        if self._outline and not self._disabled:
            self._round_rect(0, 0, w, h, r, fill=self._outline)
            self._round_rect(1, 1, w-1, h-1, max(r-1,0), fill="#fff")
        else:
            self._round_rect(0, 0, w, h, r, fill=self._cur_bg)
        label = f"{self._icon}  {self._text}" if self._icon else self._text
        self.create_text(w//2, h//2, text=label, fill=self._cur_fg,
                        font=self._font, anchor="center")

    def _calc_w(self):
        t = f"{self._icon}  {self._text}" if self._icon else self._text
        tmp = tk.Label(font=self._font, text=t)
        w = tmp.winfo_reqwidth() + self._padx * 2
        tmp.destroy(); return w

    def _calc_h(self):
        tmp = tk.Label(font=self._font, text=self._text)
        h = tmp.winfo_reqheight() + self._pady * 2
        tmp.destroy(); return h

    def _on_enter(self, e):
        if not self._disabled:
            self._cur_bg = self._hover_bg
            self._render()

    def _on_leave(self, e):
        if not self._disabled:
            self._cur_bg = self._bg; self._cur_fg = self._fg
            self._render()

    def set_disabled(self, disabled):
        self._disabled = disabled
        if disabled:
            self._cur_fg = T["fg4"]
            if self._outline:
                self._cur_bg = "#fff"
            else:
                self._cur_bg = T["border2"]
        else:
            self._cur_fg = self._fg; self._cur_bg = self._bg
        self._render()

    def set_text(self, text):
        self._text = text; self._render()

def clean_doi(raw):
    """从文本中提取并清洗DOI，支持URL、doi:前缀、纯DOI等格式"""
    if not raw: return ""
    raw = str(raw).strip()
    # 统一Unicode连字符/破折号为ASCII连字符
    for _ch in ('\u2010','\u2011','\u2012','\u2013','\u2014','\u2015','\u2212','\uFE63','\uFF0D'):
        raw = raw.replace(_ch, '-')
    # 先尝试从URL或带前缀的文本中提取
    m = re.search(r'(?:doi\.org/|dx\.doi\.org/|doi[:\s]*)(10\.\d{4,9}/\S+)', raw, re.I)
    if m:
        return _strip_doi_suffix(m.group(1))
    # 直接匹配DOI
    m = re.search(r'(10\.\d{4,9}/\S+)', raw)
    if m:
        return _strip_doi_suffix(m.group(1))
    # 兜底：去除URL前缀
    c = raw
    for prefix in ("https://doi.org/", "http://doi.org/",
                   "https://dx.doi.org/", "http://dx.doi.org/",
                   "doi:", "DOI:", "DOI："):
        c = c.replace(prefix, "")
    c = c.strip()
    if re.match(r'^0\.\d{4,9}/', c): c = '1' + c
    return _strip_doi_suffix(c)

def _strip_doi_suffix(doi):
    """智能去除DOI首尾的标点符号，保留配对括号"""
    doi = doi.strip()
    # 去除开头的括号、序号等（如 [1] (1) 等）
    while doi and doi[0] in '([{（【《':
        doi = doi[1:].lstrip()
    # 去除尾部标点
    while doi and doi[-1] in '.,;:，。；：、([{（【《)]）】》"\'':
        if doi[-1] in ')]）】》':
            close_ch = doi[-1]
            open_map = {')': '(', ']': '[', '）': '（', '】': '【', '》': '《'}
            open_pair = open_map.get(close_ch)
            if open_pair and open_pair in doi:
                break
        doi = doi[:-1]
    return doi

def extract_dois(text):
    """从多行文本中提取所有DOI，去重保序"""
    if not text: return []
    dois, seen = [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith('#'): continue
        # 先尝试整行作为一个DOI
        d = clean_doi(line)
        if re.match(r'^10\.\d{4,9}/', d, re.I):
            if d.lower() not in seen:
                dois.append(d); seen.add(d.lower())
        else:
            # 整行不是DOI，按空格/制表符分割尝试
            for part in re.split(r'[\s]+', line):
                d = clean_doi(part)
                if re.match(r'^10\.\d{4,9}/', d, re.I) and d.lower() not in seen:
                    dois.append(d); seen.add(d.lower())
    return dois

def url_to_template(url):
    url = url.strip()
    if not url: return ""
    if "{doi}" in url: return url
    p = r'10\.\d{4,9}/[^\s?#&<>\']+'
    m = re.search(p, url)
    if m:
        d = m.group(0).rstrip('.,;)')
        return url.replace(d, "{doi}")
    pm = re.search(r'(/(?:doi|article|paper|abs|abstract|content|pdf)/)(10\.\d{4,9}/[^\s?#]+)', url, re.I)
    if pm:
        d = pm.group(2).rstrip('.,;)')
        return url.replace(pm.group(1)+d, pm.group(1)+"{doi}")
    dm = re.search(r'(https?://[^/]+/)(10\.\d{4,9}/[^\s?#]+)', url)
    if dm:
        d = dm.group(2).rstrip('.,;)')
        return url.replace(dm.group(1)+d, dm.group(1)+"{doi}")
    qm = re.search(r'([?&](?:doi|id|q|query)=)(10\.\d{4,9}/[^\s&#]+)', url, re.I)
    if qm:
        d = qm.group(2).rstrip('.,;)')
        return url.replace(qm.group(1)+d, qm.group(1)+"{doi}")
    return url


class RoundedEntry(tk.Canvas):
    """圆角单行输入框：Canvas画圆角背景 + 内嵌Entry"""
    def __init__(self, parent, placeholder="", width=20, font=None, on_enter=None, **kw):
        self._font = font or (FF, 11)
        tmp = tk.Entry(font=self._font)
        req_h = tmp.winfo_reqheight() + 16
        tmp.destroy()
        super().__init__(parent, highlightthickness=0, bd=0, bg=parent.cget("bg"),
                         height=req_h, **kw)
        self._placeholder = placeholder
        self._radius = 8
        self._border_color = T["border"]
        self._bg_color = T["input_bg"]
        self._entry = tk.Entry(self, font=self._font, bg=self._bg_color, fg=T["fg3"],
                               relief=tk.FLAT, bd=0, insertbackground=T["blue"],
                               highlightthickness=0)
        self._entry.insert(0, placeholder)
        self._entry.bind("<FocusIn>", self._on_focus_in)
        self._entry.bind("<FocusOut>", self._on_focus_out)
        if on_enter: self._entry.bind("<Return>", on_enter)
        self._ew = self.create_window(0, 0, window=self._entry, anchor="nw")
        self.bind("<Configure>", self._on_config)
        self.after(50, self._render)

    def _on_config(self, e):
        self._render()

    def _render(self):
        self.delete("bg")
        w = self.winfo_width()
        eh = self._entry.winfo_reqheight()
        min_h = eh + 16
        if self.winfo_height() < min_h:
            self.configure(height=min_h)
        h = self.winfo_height()
        if w < 2:
            self.after(50, self._render)
            return
        r = min(self._radius, h//2, w//2)
        pts = [r,0, w-r,0, w,0, w,r, w,h-r, w,h, w-r,h, r,h, 0,h, 0,h-r, 0,r, 0,0]
        self.create_polygon(pts, smooth=True, fill=self._bg_color, outline=self._border_color,
                            width=1, tags="bg")
        self.tag_lower("bg")
        self.coords(self._ew, 12, (h - eh)//2)
        self.itemconfig(self._ew, width=w-24)

    def _on_focus_in(self, e):
        self._border_color = T["blue"]
        if self._entry.get() == self._placeholder:
            self._entry.delete(0, tk.END)
            self._entry.config(fg=T["fg"])
        self._render()

    def _on_focus_out(self, e):
        self._border_color = T["border"]
        if not self._entry.get():
            self._entry.insert(0, self._placeholder)
            self._entry.config(fg=T["fg3"])
        self._render()

    def get(self):
        v = self._entry.get()
        return "" if v == self._placeholder else v

    def set_textvar(self, var):
        self._textvar = var
        if not var.get():
            var.set(self._placeholder)
            self._entry.config(fg=T["fg3"])
        self._entry.config(textvariable=var)


class RoundedTextArea(tk.Canvas):
    """圆角多行文本框：Canvas画圆角背景 + 内嵌Text"""
    def __init__(self, parent, height=4, placeholder="", font=None, **kw):
        self._font = font or ("Consolas", 10)
        self._lines = height
        tmp = tk.Text(font=self._font, height=height)
        req_h = tmp.winfo_reqheight() + 16
        tmp.destroy()
        super().__init__(parent, highlightthickness=0, bd=0, bg=parent.cget("bg"),
                         height=req_h, **kw)
        self._placeholder = placeholder
        self._radius = 8
        self._border_color = T["border"]
        self._bg_color = T["input_bg"]
        self._text = tk.Text(self, height=height, font=self._font, bg=self._bg_color,
                             fg=T["fg3"], relief=tk.FLAT, bd=0, wrap=tk.WORD,
                             insertbackground=T["blue"], highlightthickness=0,
                             padx=0, pady=0)
        self._text.insert("1.0", placeholder)
        self._text.bind("<FocusIn>", self._on_focus_in)
        self._text.bind("<FocusOut>", self._on_focus_out)
        self._tw = self.create_window(0, 0, window=self._text, anchor="nw")
        self._scrollbar = ttk.Scrollbar(self, orient=tk.VERTICAL, command=self._text.yview,
                                        style="Plain.Vertical.TScrollbar")
        self._text.configure(yscrollcommand=self._scrollbar.set)
        self._sw = self.create_window(0, 0, window=self._scrollbar, anchor="nw")
        self.bind("<Configure>", self._on_config)
        self.after(50, self._render)

    def _on_config(self, e):
        self._render()

    def _render(self):
        self.delete("bg")
        w = self.winfo_width()
        th = self._text.winfo_reqheight()
        min_h = th + 16
        if self.winfo_height() < min_h:
            self.configure(height=min_h)
        h = self.winfo_height()
        if w < 2:
            self.after(50, self._render)
            return
        r = min(self._radius, h//2, w//2)
        pts = [r,0, w-r,0, w,0, w,r, w,h-r, w,h, w-r,h, r,h, 0,h, 0,h-r, 0,r, 0,0]
        self.create_polygon(pts, smooth=True, fill=self._bg_color, outline=self._border_color,
                            width=1, tags="bg")
        self.tag_lower("bg")
        self.coords(self._tw, 12, 8)
        self.itemconfig(self._tw, width=max(1, w-32), height=h-16)
        self.coords(self._sw, w-20, 8)
        self.itemconfig(self._sw, width=8, height=h-16)

    def _on_focus_in(self, e):
        self._border_color = T["blue"]
        if self._text.get("1.0", "end-1c") == self._placeholder:
            self._text.delete("1.0", tk.END)
            self._text.config(fg=T["fg"])
        self._render()

    def _on_focus_out(self, e):
        self._border_color = T["border"]
        if not self._text.get("1.0", "end-1c").strip():
            self._text.insert("1.0", self._placeholder)
            self._text.config(fg=T["fg3"])
        self._render()

    def get_text(self):
        v = self._text.get("1.0", "end-1c")
        return "" if v == self._placeholder else v

    def get_text_widget(self):
        return self._text

    def clear(self):
        self._text.delete("1.0", tk.END)


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("DOI 文献批量下载工具")
        self.root.configure(bg=T["sidebar"])
        sw, sh = self.root.winfo_screenwidth(), self.root.winfo_screenheight()
        w, h = 1440, 900
        self.root.geometry(f"{w}x{h}+{(sw-w)//2}+{(sh-h)//2}")
        self.root.minsize(1180, 720)
        self.cfg = load_config()
        self.help_data = hr.load_help_data()
        self.dois, self.results, self.dlers = [], {}, []
        self.downloading = False
        self.cur_idx = 0
        self.verify_cache = {}
        self._verify_stop = threading.Event()
        self.cur_page = "download"
        self.pages = {}
        self.nav_widgets = {}
        self.checked = set()
        self._ui_events = queue.Queue()
        self._closing = False
        self._active_pending = []
        self._failed_only = False
        rq = load_crash_queue()
        if rq:
            self.dois = rq
            clear_crash_queue()
        self._build()
        self._switch("download")
        self._refresh_tasks()
        self._refresh_lib()
        self._refresh_hist()
        self._refresh_list_tab()
        self._refresh_help()
        if self.dois: self._start_verify()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.report_callback_exception = self._report_ui_exception
        self.root.after(33, self._poll_ui_events)

    def _report_ui_exception(self, exc_type, exc_value, exc_traceback):
        logging.exception("Tk callback failed", exc_info=(exc_type, exc_value, exc_traceback))
        messagebox.showerror("Interface error",
                             "An interface action failed. Details were saved to doi_downloader.log.")

    def _post_ui(self, event, *payload):
        """Workers never touch Tk; the main loop consumes these events."""
        if not self._closing:
            self._ui_events.put((event, payload))

    def _poll_ui_events(self):
        processed = 0
        while processed < 100:
            try:
                event, payload = self._ui_events.get_nowait()
            except queue.Empty:
                break
            processed += 1
            if event == "verify":
                doi, info = payload
                self.verify_cache[doi] = info
                self._refresh_tasks()
            elif event == "current":
                self._upd_cur(*payload)
            elif event == "progress":
                self._upd_prog(*payload)
            elif event == "status":
                self._upd_status(*payload)
            elif event == "done":
                self._done(*payload)
            elif event == "error":
                title, details = payload
                logging.error("%s\n%s", title, details)
                messagebox.showerror(title, "The task stopped unexpectedly.\n"
                                     "Details were saved to doi_downloader.log.")
        if not self._closing:
            self.root.after(33, self._poll_ui_events)

    def _build(self):
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Treeview", font=(FF, 11), rowheight=48,
                        background=T["card"], fieldbackground=T["card"],
                        foreground=T["fg"], borderwidth=0, relief="flat")
        style.configure("Treeview.Heading", font=(FF, 11, "bold"),
                        background=T["sidebar"], foreground=T["fg2"],
                        borderwidth=0, relief="flat", padding=(8, 8))
        style.map("Treeview", background=[("selected", T["blue_light"])],
                  foreground=[("selected", T["fg"])])
        style.map("Treeview.Heading", background=[("active", T["sidebar"])])
        style.configure("TCombobox", fieldbackground=T["input_bg"], background=T["input_bg"])
        # 简洁垂直滚动条样式
        style.configure("Plain.Vertical.TScrollbar",
                        troughcolor=T["input_bg"], background=T["border2"],
                        darkcolor=T["border2"], lightcolor=T["border2"],
                        bordercolor=T["input_bg"], arrowcolor=T["fg3"],
                        gripcount=0, relief="flat", borderwidth=0,
                        arrowsize=10, width=8)
        style.map("Plain.Vertical.TScrollbar",
                  background=[("active", T["blue"])],
                  arrowcolor=[("active", T["blue"])])
        self._build_sidebar()
        self._build_main()

    def _make_scrollbar(self, parent, widget):
        """创建统一样式的垂直滚动条，宽且好拖动"""
        sb = tk.Scrollbar(parent, orient=tk.VERTICAL, command=widget.yview,
                          width=18, bg=T["border2"], troughcolor=T["card"],
                          activebackground=T["blue"], highlightthickness=0,
                          relief="flat", bd=0)
        widget.configure(yscrollcommand=sb.set)
        return sb

    def _build_sidebar(self):
        sb = tk.Frame(self.root, bg=T["sidebar"], width=260, highlightthickness=0,
                      highlightbackground=T["line"], highlightcolor=T["line"])
        sb.pack(side=tk.LEFT, fill=tk.Y)
        sb.pack_propagate(False)
        self.sidebar = sb
        sf = tk.Frame(sb, bg=T["sidebar"])
        sf.pack(fill=tk.X, padx=30, pady=(18, 18))
        # 圆角胶囊搜索框
        search_canvas = tk.Canvas(sf, height=36, bg=T["sidebar"], highlightthickness=0)
        search_canvas.pack(fill=tk.X)
        search_icon = tk.Label(search_canvas, text="⌕", bg=T["search_bg"], fg=T["fg3"],
                               font=(FF, 13))
        self.search_var = tk.StringVar()
        search_entry = tk.Entry(search_canvas, textvariable=self.search_var,
            bg=T["search_bg"], fg=T["fg"], font=(FF, 11), relief=tk.FLAT, bd=0,
            insertbackground=T["blue"], highlightthickness=0)
        search_canvas._icon_w = search_canvas.create_window(10, 18, window=search_icon, anchor="w")
        search_canvas._entry_w = search_canvas.create_window(36, 18, window=search_entry, anchor="w")
        def _draw_search(e=None):
            w = search_canvas.winfo_width()
            h = search_canvas.winfo_height()
            if w < 2: return
            search_canvas.delete("bg")
            r = h // 2
            pts = [r,0, w-r,0, w,0, w,r, w,h-r, w,h, w-r,h, r,h, 0,h, 0,h-r, 0,r, 0,0]
            search_canvas.create_polygon(pts, smooth=True, fill=T["search_bg"],
                                         outline=T["border"], width=1, tags="bg")
            search_canvas.tag_lower("bg")
            search_canvas.itemconfig(search_canvas._entry_w, width=w-50)
            search_icon.config(bg=T["search_bg"])
            search_entry.config(bg=T["search_bg"])
        search_canvas.bind("<Configure>", _draw_search)
        self.search_entry = search_entry
        search_entry.insert(0, "搜索 DOI")
        self._search_ph = True
        search_entry.bind("<FocusIn>", self._on_search_focus)
        search_entry.bind("<FocusOut>", self._on_search_blur)
        search_entry.bind("<Return>", self._on_search)
        nf = tk.Frame(sb, bg=T["sidebar"])
        nf.pack(fill=tk.X, pady=4, padx=10)
        for key, icon, label in NAV:
            self._nav_item(nf, key, icon, label)
        bot = tk.Frame(sb, bg=T["sidebar"])
        bot.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Label(bot, text="DOI Downloader  ·  v1.0", bg=T["sidebar"], fg=T["fg4"],
                 font=(FF, 9)).pack(padx=28, pady=24, anchor=tk.W)

    def _nav_item(self, parent, key, icon, label):
        """导航项：Canvas画圆角选中背景 + 图标 + 文字"""
        row = tk.Canvas(parent, height=56, bg=T["sidebar"], highlightthickness=0,
                        cursor="hand2")
        row.pack(fill=tk.X, pady=4, padx=8)
        row.pack_propagate(False)
        # 图标和文字用普通Label，通过create_window放在Canvas上
        ic = tk.Label(row, text=icon, bg=T["sidebar"], fg=T["fg2"],
                      font=(FF, 14), width=2, highlightthickness=0)
        lb = tk.Label(row, text=label, bg=T["sidebar"], fg=T["fg2"],
                      font=(FF, 11), anchor=tk.W, highlightthickness=0)
        iw = row.create_window(18, 28, window=ic, anchor="w")
        lw = row.create_window(66, 28, window=lb, anchor="w")
        for w in (row, ic, lb):
            w.bind("<Button-1>", lambda e, k=key: self._switch(k))
            w.bind("<Enter>", lambda e, r=row, k=key: self._nav_hover(r, k, True))
            w.bind("<Leave>", lambda e, r=row, k=key: self._nav_hover(r, k, False))
        row.bind("<Configure>", lambda e, r=row, k=key: self._nav_on_config(r, k))
        self.nav_widgets[key] = (row, ic, lb)

    def _nav_on_config(self, row, key):
        """Canvas尺寸变化时重绘选中背景"""
        if key == self.cur_page:
            self._draw_nav_bg(row, T["nav_sel"])

    def _draw_nav_bg(self, row, color, radius=10):
        """在导航Canvas上画圆角背景"""
        row.delete("navbg")
        w = row.winfo_width()
        h = row.winfo_height()
        if w < 2 or h < 2: return
        r = min(radius, h//2, w//2)
        x0, y0, x1, y1 = 4, 2, w-4, h-2
        pts = [x0+r,y0, x1-r,y0, x1,y0, x1,y0+r, x1,y1-r, x1,y1,
               x1-r,y1, x0+r,y1, x0,y1, x0,y1-r, x0,y0+r, x0,y0]
        row.create_polygon(pts, smooth=True, fill=color, outline="",
                           tags="navbg")
        row.tag_lower("navbg")

    def _nav_hover(self, row, key, ent):
        if key == self.cur_page: return
        if ent:
            self._draw_nav_bg(row, T["nav_hover"])
        else:
            row.delete("navbg")

    def _switch(self, key):
        self.cur_page = key
        for k, f in self.pages.items(): f.pack_forget()
        self.pages[key].pack(fill=tk.BOTH, expand=True)
        for k, (row, ic, lb) in self.nav_widgets.items():
            if k == key:
                self._draw_nav_bg(row, T["nav_sel"])
                ic.configure(bg=T["nav_sel"], fg="#fff", font=(FF, 14))
                lb.configure(bg=T["nav_sel"], fg="#fff", font=(FF, 11, "bold"))
            else:
                row.delete("navbg")
                ic.configure(bg=T["sidebar"], fg=T["fg2"], font=(FF, 14))
                lb.configure(bg=T["sidebar"], fg=T["fg2"], font=(FF, 11))
        self.title_lb.config(text=dict((k, l) for k, _, l in NAV)[key])

    def _on_search_focus(self, e=None):
        if self._search_ph:
            self.search_entry.delete(0, tk.END)
            self.search_entry.config(fg=T["fg"]); self._search_ph = False

    def _on_search_blur(self, e=None):
        if not self.search_var.get().strip():
            self.search_entry.insert(0, "搜索 DOI")
            self.search_entry.config(fg=T["fg3"]); self._search_ph = True

    def _on_search(self, e=None):
        raw = self.search_var.get().strip()
        if not raw or self._search_ph: return
        d = clean_doi(raw)
        if d and d not in self.dois:
            self.dois.append(d)
            self._refresh_tasks(); self._update_stats()
            self._set_status(f"已添加: {d}", "ok")
            self._start_verify()
        self.search_var.set(""); self._on_search_blur()

    def _build_main(self):
        main = tk.Frame(self.root, bg=T["page_bg"], highlightthickness=0)
        main.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        topbar = tk.Frame(main, bg=T["topbar"], height=64,
                          highlightthickness=1, highlightbackground=T["line"])
        topbar.pack(fill=tk.X); topbar.pack_propagate(False)
        self.title_lb = tk.Label(topbar, text="下载任务", bg=T["topbar"], fg="#161A20",
                                 font=(FF, 18, "bold"), anchor=tk.W)
        self.title_lb.pack(side=tk.LEFT, padx=24, pady=14)
        self.status_lb = tk.Label(topbar, text="就绪", bg=T["topbar"], fg=T["fg3"],
                                  font=(FF, 10), anchor=tk.E)
        self.status_lb.pack(side=tk.RIGHT, padx=24)
        content = tk.Frame(main, bg=T["page_bg"], highlightthickness=0)
        content.pack(fill=tk.BOTH, expand=True, padx=16, pady=12)
        inner = tk.Frame(content, bg=T["card"], highlightthickness=1,
                         highlightbackground=T["line"], highlightcolor=T["line"])
        inner.pack(fill=tk.BOTH, expand=True)
        for key in ("download","list","library","history","help"):
            self.pages[key] = tk.Frame(inner, bg=T["card"], highlightthickness=0)
        self._build_download_reference()
        self._build_list()
        self._build_lib()
        self._build_hist()
        self._build_help()

    def _set_status(self, msg, level="info"):
        colors = {"ok":T["green"],"err":T["red"],"warn":T["orange"],"dl":T["blue"],"idle":T["fg3"],"info":T["fg3"],"browser":T["orange"]}
        self.status_lb.config(text=msg, fg=colors.get(level, T["fg3"]))

    def _build_download_reference(self):
        """下载页面：左侧DOI输入卡片 + 右侧操作区和表格"""
        p = self.pages["download"]
        body = tk.Frame(p, bg="#FFFFFF")
        body.pack(fill=tk.BOTH, expand=True, padx=16, pady=12)

        # ── 左侧：DOI输入卡片 ──
        left = tk.Frame(body, bg="#FFFFFF", width=340)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=(0, 16))
        left.pack_propagate(False)

        # 卡片（带阴影效果）
        shadow = tk.Frame(left, bg="#E8EDF4")
        shadow.pack(fill=tk.X, pady=(4, 0), padx=(1, 3))
        card = tk.Frame(shadow, bg="#FFFFFF")
        card.pack(fill=tk.X, padx=(0, 2), pady=(0, 2))

        # 卡片标题栏
        ch = tk.Frame(card, bg="#FFFFFF")
        ch.pack(fill=tk.X, padx=16, pady=(12, 6))
        tk.Label(ch, text="DOI 输入", bg="#FFFFFF", fg=T["fg"],
                 font=(FF, 15, "bold")).pack(side=tk.LEFT)

        # 输入框区域
        fields = tk.Frame(card, bg="#FFFFFF")
        fields.pack(fill=tk.X, padx=16, pady=(2, 4))

        # 单个DOI
        self.quick_var = tk.StringVar()
        re1 = RoundedEntry(fields, placeholder="输入单个DOI，回车添加", font=(FF, 11))
        re1.pack(fill=tk.X, pady=4)
        re1.set_textvar(self.quick_var)
        def _qa(e):
            d = clean_doi(self.quick_var.get())
            if d and d not in self.dois:
                self.dois.append(d); self._refresh_tasks(); self._update_stats()
                self._start_verify(); self._set_status(f"已添加: {d}", "ok")
            self.quick_var.set("")
        re1._entry.bind("<Return>", _qa)

        # 多个DOI
        self.multi_var = tk.StringVar()
        re2 = RoundedEntry(fields, placeholder="多个DOI用逗号或空格分隔，回车添加", font=(FF, 11))
        re2.pack(fill=tk.X, pady=4)
        re2.set_textvar(self.multi_var)
        def _ma(e):
            raw = self.multi_var.get()
            parts = re.split(r'[,;，；\s]+', raw); added = 0
            for p in parts:
                d = clean_doi(p)
                if d and d not in self.dois: self.dois.append(d); added += 1
            if added:
                self._refresh_tasks(); self._update_stats()
                self._start_verify(); self._set_status(f"已添加 {added} 个DOI", "ok")
            self.multi_var.set("")
        re2._entry.bind("<Return>", _ma)

        # 多行粘贴
        self._rta = RoundedTextArea(fields, height=8, placeholder="粘贴DOI列表，一行一个",
                                    font=("Consolas", 10))
        self._rta.pack(fill=tk.X, pady=4)
        self.doi_text = self._rta.get_text_widget()
        # 粘贴图标按钮
        paste_icon = tk.Label(self._rta, text="⌄", bg=T["input_bg"], fg=T["fg3"],
                              font=(FF, 14), cursor="hand2")
        self._rta.create_window(0, 0, window=paste_icon, anchor="se", tags="pastebtn")
        self._rta.bind("<Configure>", lambda e: self._rta.coords(
            "pastebtn", self._rta.winfo_width()-10, self._rta.winfo_height()-10))
        paste_icon.bind("<Button-1>", lambda e: self._paste_dois())
        paste_icon.bind("<Enter>", lambda e: paste_icon.config(fg=T["blue"]))
        paste_icon.bind("<Leave>", lambda e: paste_icon.config(fg=T["fg3"]))

        # 操作按钮行
        bf = tk.Frame(card, bg="#FFFFFF")
        bf.pack(fill=tk.X, padx=16, pady=(8, 4))
        self._outline_btn(bf, "粘贴", self._paste_dois, small=True).pack(
            side=tk.LEFT, expand=True, fill=tk.X, padx=(0, 5))
        self._outline_btn(bf, "导入文件", self._import_file, small=True, icon="ⓘ").pack(
            side=tk.LEFT, expand=True, fill=tk.X, padx=5)
        self._outline_btn(bf, "清空", self._clear_dois, small=True).pack(
            side=tk.LEFT, expand=True, fill=tk.X, padx=(5, 0))

        # 添加到队列按钮
        self.add_btn = self._btn(card, "添加到队列", T["blue"], "#FFFFFF",
                                 (FF, 11, "bold"), self._add_dois, padx=0, pady=8,
                                 radius=8, hover=T["blue_hover"])
        self.add_btn.pack(fill=tk.X, padx=16, pady=(8, 14))

        # ── 右侧：操作区 + 进度条 + 表格 ──
        right = tk.Frame(body, bg="#FFFFFF")
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # 顶部按钮行
        actions = tk.Frame(right, bg="#FFFFFF", height=44)
        actions.pack(fill=tk.X); actions.pack_propagate(False)
        abtns = tk.Frame(actions, bg="#FFFFFF")
        abtns.pack(side=tk.RIGHT, pady=4)

        self.start_btn = self._btn(abtns, "开始下载", T["blue"], "#FFFFFF",
                                   (FF, 11, "bold"), self._start_download, icon="▤",
                                   radius=22, hover=T["blue_hover"])
        self.start_btn.pack(side=tk.LEFT, padx=4)
        self.export_btn = self._btn(abtns, "导出", T["orange"], "#FFFFFF",
                                    (FF, 11, "bold"), self._export, icon="●",
                                    radius=22, hover="#E06500")
        self.export_btn.pack(side=tk.LEFT, padx=4)
        self.retry_btn = self._outline_btn(abtns, "重试失败  ›", self._retry_failed, icon="⟳")
        self.retry_btn.pack(side=tk.LEFT, padx=(6, 0))

        # 暂停/停止按钮（下载时显示）
        self.dl_ctrls = tk.Frame(abtns, bg="#FFFFFF")
        self.pause_btn = self._btn(self.dl_ctrls, "暂停", T["orange"], "#FFFFFF",
                                   (FF, 10, "bold"), self._toggle_pause, icon="⏸", radius=18)
        self.pause_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.stop_btn = self._btn(self.dl_ctrls, "停止", T["red"], "#FFFFFF",
                                  (FF, 10, "bold"), self._stop_download, icon="■", radius=18)
        self.stop_btn.pack(side=tk.LEFT)
        self._dis(self.pause_btn, True); self._dis(self.stop_btn, True)

        # 进度条
        pf = tk.Frame(right, bg="#FFFFFF", height=36)
        pf.pack(fill=tk.X, pady=(2, 4)); pf.pack_propagate(False)
        self.pvar = tk.DoubleVar(value=0)
        self.pcanvas = tk.Canvas(pf, height=8, bg="#FFFFFF", highlightthickness=0)
        self.pcanvas.pack(fill=tk.X, padx=4, pady=(4, 0))
        self.pcanvas.bind("<Configure>", self._draw_progress)
        self.plb = tk.Label(pf, text="0/0", bg="#FFFFFF", fg=T["fg3"], font=(FF, 10))
        self.plb.pack(anchor=tk.W, padx=4)

        # 表格
        table_wrap = tk.Frame(right, bg="#FFFFFF", highlightthickness=1,
                              highlightbackground=T["border"])
        table_wrap.pack(fill=tk.BOTH, expand=True)
        cols = ("check", "doi", "info", "source")
        self.task_tv = ttk.Treeview(table_wrap, columns=cols, show="headings",
                                    selectmode="extended")
        self.task_tv.heading("check", text="")
        self.task_tv.heading("doi", text="DOI / 状态")
        self.task_tv.heading("info", text="信息")
        self.task_tv.heading("source", text="来源")
        self.task_tv.column("check", width=40, minwidth=40, anchor=tk.CENTER, stretch=False)
        self.task_tv.column("doi", width=280, minwidth=180, anchor=tk.W)
        self.task_tv.column("info", width=220, minwidth=140, anchor=tk.W)
        self.task_tv.column("source", width=90, minwidth=70, anchor=tk.CENTER)
        vsb = self._make_scrollbar(table_wrap, self.task_tv)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.task_tv.pack(fill=tk.BOTH, expand=True)
        for tag, color in [("verify", T["blue"]), ("verify_ok", T["green"]),
                           ("verify_warn", T["orange"]), ("ok", T["green"]),
                           ("err", T["red"]), ("dl", T["blue"]),
                           ("browser", T["orange"])]:
            self.task_tv.tag_configure(tag, foreground=color)
        self.task_tv.bind("<Button-1>", self._on_tree_click)
        self.task_tv.bind("<Double-Button-1>", self._on_task_double_click)
        self.task_menu = tk.Menu(self.root, tearoff=0, font=(FF, 10), bg="#FFFFFF",
                                 fg=T["fg"], activebackground=T["blue"],
                                 activeforeground="#FFFFFF", bd=0, relief="flat")
        self.task_menu.add_command(label="复制 DOI", command=self._copy_task_doi)
        self.task_menu.add_command(label="复制引用(GB/T 7714)", command=self._copy_task_citation)
        self.task_menu.add_command(label="在浏览器中打开", command=self._open_task_browser)
        self.task_menu.add_separator()
        self.task_menu.add_command(label="重新验证", command=self._reverify_one)
        self.task_menu.add_command(label="重新下载", command=self._retry_one)
        self.task_menu.add_command(label="移除此项", command=self._remove_one)
        self.task_tv.bind("<Button-3>", self._popup_task_menu)

    def _draw_progress(self, e=None):
        self.pcanvas.delete("all")
        w = self.pcanvas.winfo_width()
        if w < 10: return
        y = 6
        # 背景轨道
        self.pcanvas.create_line(8, y, w-8, y, fill=T["border2"], width=4)
        pct = self.pvar.get() / 100.0
        if pct > 0:
            pw = int((w-16)*pct)+8
            # 进度条
            self.pcanvas.create_line(8, y, pw, y, fill=T["blue"], width=4)
            # 圆形滑块
            self.pcanvas.create_oval(pw-6, y-6, pw+6, y+6, fill=T["blue"], outline="")

    def _on_tree_click(self, event):
        region = self.task_tv.identify_region(event.x, event.y)
        if region == "cell":
            col = self.task_tv.identify_column(event.x)
            if col == "#1":
                item = self.task_tv.identify_row(event.y)
                if item:
                    if item in self.checked: self.checked.remove(item)
                    else: self.checked.add(item)
                    self.task_tv.set(item, "check", "☑" if item in self.checked else "☐")

    def _build_list(self):
        p = self.pages["list"]
        tb = tk.Frame(p, bg=T["card"], height=44)
        tb.pack(fill=tk.X, padx=16, pady=(12, 6)); tb.pack_propagate(False)
        self.journal_filter_var = tk.StringVar(value="全部期刊")
        self.journal_filter_cb = ttk.Combobox(tb, textvariable=self.journal_filter_var,
                                              values=["全部期刊"], state="readonly", width=16,
                                              font=(FF, 10))
        self.journal_filter_cb.pack(side=tk.LEFT, padx=4)
        self.journal_filter_cb.bind("<<ComboboxSelected>>", lambda e: self._refresh_list_tab())
        self.failed_filter_btn = self._outline_btn(tb, "仅显示失败", self._toggle_failed_filter,
                                                   small=True)
        self.failed_filter_btn.pack(side=tk.RIGHT, padx=4)
        self._outline_btn(tb, "导出", self._export, small=True).pack(side=tk.RIGHT, padx=4)
        tf = tk.Frame(p, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        tf.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 12))
        cols = ("title","authors","year","journal","doi","status")
        self.list_tv = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        for c, txt, w, mw in [("title","标题",280,140),("authors","作者",140,80),
                              ("year","年份",60,40),("journal","期刊",160,80),
                              ("doi","DOI",180,100),("status","状态",60,40)]:
            self.list_tv.heading(c, text=txt)
            self.list_tv.column(c, width=w, minwidth=mw,
                anchor=tk.CENTER if c in ("year","status") else tk.W)
        vsb = self._make_scrollbar(tf, self.list_tv)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.list_tv.pack(fill=tk.BOTH, expand=True)
        self.list_tv.tag_configure("ok", foreground=T["green"])
        self.list_tv.tag_configure("err", foreground=T["red"])

    def _build_lib(self):
        p = self.pages["library"]
        tb = tk.Frame(p, bg=T["card"], height=44)
        tb.pack(fill=tk.X, padx=16, pady=(12, 6)); tb.pack_propagate(False)
        self.path_var = tk.StringVar(value=self.cfg.get("save_path", ""))
        tk.Entry(tb, textvariable=self.path_var, font=(FF, 10),
                 bg=T["input_bg"], fg=T["fg"], relief=tk.FLAT,
                 highlightthickness=1, highlightbackground=T["border"]).pack(
            side=tk.LEFT, fill=tk.X, expand=True, padx=8, ipady=5)
        self._outline_btn(tb, "浏览", self._browse_path, small=True).pack(side=tk.LEFT, padx=3)
        self._outline_btn(tb, "打开", self._open_folder, small=True).pack(side=tk.LEFT, padx=3)
        self._outline_btn(tb, "刷新", self._refresh_lib, small=True).pack(side=tk.LEFT, padx=3)
        tf = tk.Frame(p, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        tf.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 12))
        cols = ("name","size","mtime")
        self.lib_tv = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        for c, txt, w, mw in [("name","文件名",400,200),("size","大小",90,60),("mtime","修改时间",140,100)]:
            self.lib_tv.heading(c, text=txt)
            self.lib_tv.column(c, width=w, minwidth=mw,
                anchor=tk.CENTER if c != "name" else tk.W)
        vsb = self._make_scrollbar(tf, self.lib_tv)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.lib_tv.pack(fill=tk.BOTH, expand=True)
        self.lib_menu = tk.Menu(self.root, tearoff=0, bg=T["card"], fg=T["fg"],
            font=(FF, 10), activebackground=T["blue"], activeforeground="#fff", bd=0, relief="flat")
        self.lib_menu.add_command(label="打开文件", command=self._open_file)
        self.lib_menu.add_command(label="打开所在位置", command=self._open_location)
        self.lib_menu.add_separator()
        self.lib_menu.add_command(label="删除文件", command=self._del_files)
        self.lib_tv.bind("<Button-3>", self._popup_lib_menu)

    def _build_hist(self):
        p = self.pages["history"]
        tb = tk.Frame(p, bg=T["card"], height=44)
        tb.pack(fill=tk.X, padx=16, pady=(12, 6)); tb.pack_propagate(False)
        self._outline_btn(tb, "清空", self._clear_hist, small=True).pack(side=tk.RIGHT, padx=4)
        self._outline_btn(tb, "删除选中", self._del_hist_sel, small=True).pack(side=tk.RIGHT, padx=4)
        tf = tk.Frame(p, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        tf.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 12))
        cols = ("time","doi","title","status","source")
        self.hist_tv = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        for c, txt, w, mw in [("time","时间",130,100),("doi","DOI",180,120),
                              ("title","标题",260,140),("status","状态",65,50),("source","来源",100,60)]:
            self.hist_tv.heading(c, text=txt)
            self.hist_tv.column(c, width=w, minwidth=mw,
                anchor=tk.CENTER if c=="status" else tk.W)
        vsb = self._make_scrollbar(tf, self.hist_tv)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.hist_tv.pack(fill=tk.BOTH, expand=True)
        self.hist_tv.tag_configure("ok", foreground=T["green"])
        self.hist_tv.tag_configure("err", foreground=T["red"])
        self.hist_menu = tk.Menu(self.root, tearoff=0, font=(FF, 10),
            bg=T["card"], fg=T["fg"], activebackground=T["blue"], activeforeground="#fff", bd=0, relief="flat")
        self.hist_menu.add_command(label="在浏览器中打开", command=self._open_hist_browser)
        self.hist_menu.add_command(label="复制 DOI", command=self._copy_hist_doi)
        self.hist_menu.add_separator()
        self.hist_menu.add_command(label="删除选中", command=self._del_hist_sel)
        self.hist_menu.add_command(label="清空全部", command=self._clear_hist)
        self.hist_tv.bind("<Button-3>", self._popup_hist_menu)
        self.hist_tv.bind("<Delete>", lambda e: self._del_hist_sel())

    def _build_help(self):
        p = self.pages["help"]
        top = tk.Frame(p, bg=T["card"]); top.pack(fill=tk.X, padx=16, pady=(12, 6))
        ef = tk.Frame(top, bg=T["card"]); ef.pack(fill=tk.X, pady=(0, 6))
        tk.Label(ef, text="邮箱", bg=T["card"], fg=T["fg2"], font=(FF, 10)).pack(side=tk.LEFT)
        self.help_email_var = tk.StringVar(value=self.help_data.get("email", ""))
        tk.Entry(ef, textvariable=self.help_email_var, width=28, font=(FF, 10),
                 bg=T["input_bg"], fg=T["fg"], relief=tk.FLAT,
                 highlightthickness=1, highlightbackground=T["border"]).pack(side=tk.LEFT, padx=8, ipady=4)
        self._outline_btn(ef, "保存", self._save_help_email, small=True).pack(side=tk.LEFT, padx=4)
        qf = tk.Frame(top, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        qf.pack(fill=tk.X)
        qi = tk.Frame(qf, bg=T["card"]); qi.pack(fill=tk.X, padx=16, pady=10)
        tk.Label(qi, text="DOI", bg=T["card"], fg=T["fg2"], font=(FF, 10)).pack(side=tk.LEFT)
        self.help_doi_var = tk.StringVar()
        tk.Entry(qi, textvariable=self.help_doi_var, width=34, font=("Consolas", 10),
                 bg=T["input_bg"], fg=T["fg"], relief=tk.FLAT,
                 highlightthickness=1, highlightbackground=T["border"]).pack(side=tk.LEFT, padx=8, ipady=4)
        self.help_site_var = tk.StringVar()
        sn = [s["name"] for s in self.help_data.get("sites", [])]
        self.help_site_cb = ttk.Combobox(qi, textvariable=self.help_site_var,
            values=sn, width=16, state="readonly", font=(FF, 10))
        if sn: self.help_site_cb.current(0)
        self.help_site_cb.pack(side=tk.LEFT, padx=6)
        self._btn(qi, "一键求助", T["blue"], "#fff", (FF, 10, "bold"),
                  self._do_help_request, padx=18, pady=5, radius=8).pack(side=tk.LEFT, padx=6)
        self._outline_btn(qi, "从队列选", self._pick_from_queue, small=True).pack(side=tk.LEFT, padx=3)
        self._outline_btn(qi, "管理网站", self._show_site_manager, small=True).pack(side=tk.LEFT, padx=3)
        tl = tk.Frame(p, bg=T["card"]); tl.pack(fill=tk.X, padx=16, pady=(6, 4))
        self.help_stat_lb = tk.Label(tl, text="", bg=T["card"], fg=T["fg3"], font=(FF, 10))
        self.help_stat_lb.pack(side=tk.LEFT)
        self._outline_btn(tl, "删除", self._del_help_record, small=True).pack(side=tk.RIGHT, padx=4)
        self._outline_btn(tl, "打开链接", self._open_help_url, small=True).pack(side=tk.RIGHT, padx=4)
        tf = tk.Frame(p, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        tf.pack(fill=tk.BOTH, expand=True, padx=16, pady=(0, 12))
        cols = ("doi","site","status","req_time","recv_time")
        self.help_tv = ttk.Treeview(tf, columns=cols, show="headings", selectmode="extended")
        for c, txt, w, mw in [("doi","DOI",200,130),("site","求助网站",140,90),
            ("status","状态",80,60),("req_time","求助时间",130,100),("recv_time","收到时间",130,100)]:
            self.help_tv.heading(c, text=txt)
            self.help_tv.column(c, width=w, minwidth=mw,
                anchor=tk.CENTER if c in ("status","req_time","recv_time") else tk.W)
        vsb = self._make_scrollbar(tf, self.help_tv)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.help_tv.pack(fill=tk.BOTH, expand=True)
        for sn2, sc in hr.STATUS_COLORS.items():
            self.help_tv.tag_configure(sn2, foreground=sc)
        self.help_menu = tk.Menu(self.root, tearoff=0, font=(FF, 10),
            bg=T["card"], fg=T["fg"], activebackground=T["blue"], activeforeground="#fff", bd=0, relief="flat")
        self.help_menu.add_command(label="打开求助链接", command=self._open_help_url)
        self.help_menu.add_command(label="复制 DOI", command=self._copy_help_doi)
        self.help_menu.add_separator()
        self.help_menu.add_command(label="标记已收到", command=lambda: self._set_help_status(hr.STATUS_RECEIVED))
        self.help_menu.add_command(label="标记未找到", command=lambda: self._set_help_status(hr.STATUS_FAILED))
        self.help_menu.add_separator()
        self.help_menu.add_command(label="删除记录", command=self._del_help_record)
        self.help_tv.bind("<Button-3>", self._popup_help_menu)
        self.help_tv.bind("<Delete>", lambda e: self._del_help_record())
        self.help_tv.bind("<Double-1>", lambda e: self._open_help_url())

    def _btn(self, parent, text, bg, fg, font, cmd, padx=20, pady=8, icon=None, radius=20, hover=None):
        hov = hover or {T["blue"]:T["blue_hover"],T["red"]:"#CB272D",
                        T["orange"]:"#E06500",T["btn_bg"]:T["btn_hover"]}.get(bg, T["blue_hover"])
        return RoundedButton(parent, text, bg, fg, font, cmd, radius=radius,
                             icon=icon, padx=padx, pady=pady, hover_bg=hov)

    def _outline_btn(self, parent, text, cmd, small=False, icon=None):
        px = 12 if small else 18; py = 4 if small else 7
        fn = (FF, 9) if small else (FF, 10)
        return RoundedButton(parent, text, "#fff", T["fg2"], fn, cmd,
                             radius=16, icon=icon, outline_color=T["border"],
                             padx=px, pady=py, hover_bg=T["blue_light"])

    def _dis(self, btn, disabled):
        if isinstance(btn, RoundedButton):
            btn.set_disabled(disabled)
        else:
            w = btn.winfo_children()[0] if btn.winfo_children() else btn
            w._dis = disabled
            if disabled:
                w.configure(bg=T["border2"], fg=T["fg4"], cursor="arrow")
                if btn != w: btn.configure(bg=T["border2"])
            else:
                w.configure(bg=w._bg, fg=w._fg, cursor="hand2")
                if btn != w: btn.configure(bg=T["blue"])

    def _paste_dois(self):
        try:
            txt = self.root.clipboard_get()
            # The clipboard often contains a launch command or file path.
            # Only insert valid DOI tokens so it cannot pollute the task list.
            dois = re.findall(r'10\.\d{4,9}/[^\s?#&<>"\'\\]+', txt, re.I)
            if not dois:
                messagebox.showwarning("未识别 DOI", "剪贴板中没有可识别的 DOI，未粘贴内容。")
                return
            cur = self.doi_text.get("1.0", "end-1c")
            if cur == self._rta._placeholder:
                self.doi_text.delete("1.0", tk.END)
                self.doi_text.config(fg=T["fg"])
            self.doi_text.insert(tk.INSERT, "\n".join(dict.fromkeys(dois)))
        except: messagebox.showwarning("提示", "剪贴板为空")

    def _import_file(self):
        fp = filedialog.askopenfilename(title="选择文件",
            filetypes=[("支持的文件","*.txt *.xlsx *.xls *.csv"),("所有文件","*.*")])
        if not fp: return
        raw_lines = []
        try:
            ext = os.path.splitext(fp)[1].lower()
            if ext in ('.txt', '.csv'):
                # 尝试多种编码
                for enc in ('utf-8', 'gbk', 'utf-8-sig', 'latin-1'):
                    try:
                        with open(fp, 'r', encoding=enc) as f:
                            raw_lines = f.readlines()
                        break
                    except UnicodeDecodeError:
                        continue
            elif ext in ('.xlsx', '.xls'):
                from openpyxl import load_workbook
                wb = load_workbook(fp, read_only=True)
                for row in wb.active.iter_rows(values_only=True):
                    for cell in row:
                        if cell is not None:
                            v = str(cell).strip()
                            if v and v.lower() != 'doi':
                                raw_lines.append(v)
                wb.close()
        except Exception as e:
            messagebox.showerror("错误", f"读取失败: {e}"); return

        # 用extract_dois统一提取和清洗
        dois = extract_dois('\n'.join(raw_lines))
        if dois:
            cur = self.doi_text.get("1.0", "end-1c")
            if cur == self._rta._placeholder:
                self.doi_text.delete("1.0", tk.END)
                self.doi_text.config(fg=T["fg"])
            self.doi_text.insert(tk.END, "\n".join(dois) + "\n")
            messagebox.showinfo("成功", f"已导入 {len(dois)} 个DOI")
        else:
            messagebox.showwarning("提示", "未在文件中找到有效的DOI")

    def _clear_dois(self):
        self.doi_text.delete("1.0", tk.END)
        self.doi_text.insert("1.0", self._rta._placeholder)
        self.doi_text.config(fg=T["fg3"])

    def _add_dois(self):
        text = self.doi_text.get("1.0", tk.END)
        if text.strip() == self._rta._placeholder: text = ""
        new, seen = [], set(d.lower() for d in self.dois)
        for d in extract_dois(text):
            if d.lower() not in seen:
                new.append(d); seen.add(d.lower())
        self.dois.extend(new)
        self.doi_text.delete("1.0", tk.END)
        self.doi_text.insert("1.0", self._rta._placeholder)
        self.doi_text.config(fg=T["fg3"])
        self._refresh_tasks(); self._update_stats()
        if new:
            self._set_status(f"已添加 {len(new)} 个DOI，正在验证...", "ok")
            self._start_verify()
        else:
            self._set_status("没有新的DOI", "idle")

    def _refresh_tasks(self):
        self.task_tv.delete(*self.task_tv.get_children())
        for i, doi in enumerate(self.dois):
            r = self.results.get(doi)
            if r:
                if r.success:
                    st, tag = "已下载", "ok"
                    info = r.title[:50] if r.title else ""
                    src = f"{r.file_size/1024:.0f}KB" if r.file_size else ""
                else:
                    st, tag = "失败", "err"
                    info = (r.error or "下载失败")[:50]; src = ""
            else:
                vi = self.verify_cache.get(doi)
                if vi is None:
                    st, info, tag, src = "验证中", "正在查询文献信息...", "verify", ""
                elif vi.get("valid"):
                    t = vi.get("title",""); yr = vi.get("year",""); jn = vi.get("journal","")
                    oa = vi.get("is_oa")
                    parts = []
                    if t: parts.append(t[:45])
                    if yr: parts.append(str(yr))
                    if jn: parts.append(jn[:20])
                    info = "  ".join(parts) if parts else "已验证"
                    if oa is True: st, tag, src = "已验证", "verify_ok", "OA"
                    elif oa is False: st, tag, src = "已验证", "verify_warn", "付费"
                    else: st, tag, src = "已验证", "verify_ok", ""
                else:
                    st, tag = "无效", "err"
                    info = vi.get("error","未找到该DOI")[:50]; src = ""
            ck = "☑" if str(i) in self.checked else "☐"
            self.task_tv.insert("", tk.END, iid=str(i),
                values=(ck, doi, info, f"{st}  {src}".strip()), tags=(tag,))

    def _update_stats(self):
        total = len(self.dois)
        s = sum(1 for r in self.results.values() if r.success)
        f = sum(1 for r in self.results.values() if r and not r.success)
        done = s + f
        total_size = sum(r.file_size for r in self.results.values() if r and r.success and r.file_size)
        if total_size >= 1024*1024:
            size_str = f" | {total_size/1024/1024:.1f}MB"
        elif total_size > 0:
            size_str = f" | {total_size/1024:.0f}KB"
        else:
            size_str = ""
        self.plb.config(text=f"{done}/{total}  成功{s} 失败{f}{size_str}")
        self.pvar.set((done/total*100) if total > 0 else 0)
        self._draw_progress()

    def _start_verify(self):
        self._verify_stop.set()
        self._verify_stop = threading.Event()
        threading.Thread(target=self._verify_worker, args=(self._verify_stop,), daemon=True).start()

    def _verify_worker(self, stop_event):
        pending = [d for d in self.dois if d not in self.verify_cache and d not in self.results]
        if not pending:
            return

        def _verify_one(doi):
            if stop_event.is_set():
                return doi, None
            dler = DOIDownloader(self.cfg.get("sources", DEFAULT_SOURCES), self.cfg)
            try:
                info = dler.lookup_metadata(doi)
                # 网络类失败自动重试一次（DOI不存在不重试）
                if not info.get("valid") and info.get("error") in (
                        "查询失败，请检查网络", "查询异常", ""):
                    time.sleep(1)
                    if not stop_event.is_set():
                        info = dler.lookup_metadata(doi)
            except Exception:
                logging.exception("Metadata lookup failed for %s", doi)
                info = {"doi": doi, "valid": False, "error": "查询失败，请检查网络"}
            finally:
                dler.close()
            return doi, info

        # 并行验证（4个并发），每个线程独立session
        with ThreadPoolExecutor(max_workers=4) as executor:
            futures = {executor.submit(_verify_one, d): d for d in pending}
            for future in as_completed(futures):
                if stop_event.is_set():
                    return
                try:
                    doi, info = future.result()
                    if info is not None:
                        self._post_ui("verify", doi, info)
                except Exception:
                    doi = futures[future]
                    self._post_ui("verify", doi,
                                  {"doi": doi, "valid": False, "error": "查询异常"})

    def _start_download(self):
        if self.downloading: return
        self._verify_stop.set()
        pending = [d for d in self.dois if d not in self.results or
                   (d in self.results and not self.results[d].success)]
        if not pending:
            messagebox.showinfo("提示", "没有待下载的DOI"); return
        sp = self.path_var.get().strip() or os.path.join(os.path.expanduser("~"),"Desktop","文献PDF")
        self.path_var.set(sp); self.cfg["save_path"] = sp; save_config(self.cfg)
        os.makedirs(sp, exist_ok=True)
        self.downloading = True
        self._active_pending = pending
        self._dis(self.start_btn, True)
        self._dis(self.pause_btn, False)
        self._dis(self.stop_btn, False)
        self._dis(self.add_btn, True)
        self.dl_ctrls.pack(side=tk.LEFT, before=self.start_btn, padx=(0, 4))
        self._start_time = time.time()
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        total, done = len(self._active_pending), 0
        self.dlers = []  # 并发下载器列表
        done_lock = threading.Lock()
        completed_dois = set()  # 已完成的DOI（工作线程中维护）
        try:
            n_concurrent = max(1, min(self.cfg.get("concurrent_downloads", 3), total))
            self._set_status(f"并发下载数: {n_concurrent}", "info")

            def _download_one(doi):
                # 每个并发任务创建独立的下载器实例
                self._post_ui("current", doi)
                dler = DOIDownloader(self.cfg.get("sources", DEFAULT_SOURCES),
                                     self.cfg, log_callback=self._log_cb)
                self.dlers.append(dler)
                try:
                    result = dler.download(doi, self.cfg.get("save_path"))
                finally:
                    dler.close()
                return doi, result

            with ThreadPoolExecutor(max_workers=n_concurrent) as executor:
                self._executor = executor
                futures = {executor.submit(_download_one, doi): doi
                           for doi in self._active_pending}
                for future in as_completed(futures):
                    if any(d._stop_flag.is_set() for d in list(self.dlers)):
                        # 用户停止，取消未开始的任务并立即关闭线程池
                        for f in futures:
                            f.cancel()
                        executor.shutdown(wait=False, cancel_futures=True)
                        break
                    try:
                        doi, result = future.result()
                    except Exception:
                        continue
                    with done_lock:
                        done += 1
                        completed_dois.add(doi)
                        self._post_ui("progress", done, total, doi, result)
                        # 更新崩溃恢复队列：未完成的DOI
                        remaining = [d for d in self._active_pending
                                     if d not in completed_dois]
                        if remaining:
                            save_crash_queue(remaining, self.cfg)
        except Exception:
            self._post_ui("error", "Download task error", traceback.format_exc())
        finally:
            self._executor = None
            self.dlers = []
            gc.collect()
            self._post_ui("done", total, done)

    def _log_cb(self, msg, level):
        self._post_ui("status", msg, level)

    def _upd_cur(self, doi):
        idx = self.dois.index(doi) if doi in self.dois else 0
        ck = "☑" if str(idx) in self.checked else "☐"
        self.task_tv.item(str(idx), values=(ck, doi, "正在下载...", "下载中"), tags=("dl",))
        self.task_tv.see(str(idx))
        self._set_status(f"正在下载: {doi}", "dl")

    def _upd_prog(self, done, total, doi, result):
        self.results[doi] = result
        self._update_stats()
        idx = self.dois.index(doi) if doi in self.dois else 0
        if result.success:
            st, tag = "已下载", "ok"
            info = result.title[:50] if result.title else ""
            src = f"{result.file_size/1024:.0f}KB" if result.file_size else ""
        else:
            # 判断是否可通过浏览器下载（有landing_url且不是付费墙）
            can_browser = bool(result.landing_url) and "付费墙" not in (result.error or "")
            if can_browser:
                st, tag = "可浏览器下载", "browser"
            else:
                st, tag = "失败", "err"
            info = (result.error or "下载失败")[:50]; src = ""
        ck = "☑" if str(idx) in self.checked else "☐"
        self.task_tv.item(str(idx), values=(ck, doi, info, f"{st}  {src}".strip()), tags=(tag,))
        self._update_stats()

    def _upd_status(self, msg, level="info"):
        self._set_status(msg.strip(), level)

    def _done(self, total, done):
        self.downloading = False
        self.start_btn.set_disabled(False)
        self.add_btn.set_disabled(False)
        self._dis(self.pause_btn, True); self._dis(self.stop_btn, True)
        self.dl_ctrls.pack_forget()
        elapsed = time.time() - self._start_time
        completed = [self.results[d] for d in self._active_pending if d in self.results]
        s = sum(1 for r in completed if r.success)
        f = sum(1 for r in completed if not r.success)
        b = sum(1 for r in completed if not r.success and r.landing_url
                and "付费墙" not in (r.error or ""))
        for doi in self.dois:
            r = self.results.get(doi)
            if r:
                add_history_record({'doi':doi,'title':r.title[:80] if r.title else '',
                    'success':r.success,'source':r.source_used.split('/')[2] if r.source_used else '',
                    'landing_url':r.landing_url or '','total':total})
        clear_crash_queue()
        if b > 0:
            msg = f"完成！成功 {s}，失败 {f}（其中 {b} 篇可浏览器下载，双击或右键打开）"
            level = "warn"
        else:
            msg = f"完成！成功 {s}，失败 {f}，耗时 {elapsed:.0f}秒"
            level = "ok" if s > 0 and f == 0 else ("warn" if f > 0 else "idle")
        self._set_status(msg, level)
        self._refresh_lib(); self._refresh_hist(); self._refresh_list_tab()
        if b > 0:
            messagebox.showinfo("下载完成",
                f"完成 {done}/{total} 个任务。\n"
                f"成功：{s}\n失败：{f}\n\n"
                f"其中 {b} 篇可在浏览器中下载：\n"
                f"双击任务列表中的项目，或右键选择「在浏览器中打开」。")
        else:
            messagebox.showinfo("下载完成",
                f"完成 {done}/{total} 个任务。\n成功：{s}\n失败：{f}")

    def _toggle_pause(self):
        if self.dlers:
            if self.pause_btn._text == "暂停":
                for d in self.dlers: d.pause()
                self.pause_btn.set_text("继续")
                self._set_status("已暂停", "warn")
            else:
                for d in self.dlers: d.resume()
                self.pause_btn.set_text("暂停")
                self._set_status("继续下载...", "dl")

    def _stop_download(self):
        if self.dlers:
            for d in self.dlers: d.stop()
            self._set_status("正在停止...", "warn")

    def _retry_failed(self):
        failed = [d for d, r in self.results.items() if not r.success]
        if not failed: messagebox.showinfo("提示", "没有失败的DOI"); return
        for d in failed: del self.results[d]
        self._refresh_tasks(); self._update_stats(); self._start_download()

    def _export(self):
        from tkinter import StringVar
        ft_var = StringVar(value="txt")
        fp = filedialog.asksaveasfilename(title="导出清单", defaultextension=".txt",
            filetypes=[("文本清单","*.txt"),("CSV表格","*.csv"),
                       ("BibTeX","*.bib"),("GB/T 7714","*.txt")],
            typevariable=ft_var)
        if not fp: return
        try:
            if fp.endswith('.bib'):
                self._export_bibtex(fp)
            elif 'GB/T 7714' in ft_var.get():
                self._export_gbt7714_file(fp)
            elif fp.endswith('.csv'):
                with open(fp, 'w', encoding='utf-8-sig') as f:
                    f.write("DOI,状态,标题,大小(KB),来源\n")
                    for doi in self.dois:
                        r = self.results.get(doi)
                        if r:
                            title = (r.title or '').replace(',', ';').replace('"', "'")[:60]
                            src = r.source_used.split('/')[2] if r.source_used else ''
                            f.write(f"{doi},{'成功' if r.success else '失败'},{title},"
                                    f"{r.file_size/1024:.0f},{src}\n")
                        else: f.write(f"{doi},等待中,,,\n")
            else:
                with open(fp, 'w', encoding='utf-8') as f:
                    f.write("DOI\t状态\t标题\t大小\t来源\n")
                    for doi in self.dois:
                        r = self.results.get(doi)
                        if r:
                            f.write(f"{doi}\t{'成功' if r.success else '失败'}\t"
                                    f"{(r.title or '')[:60]}\t{r.file_size/1024:.0f}KB\t"
                                    f"{r.source_used.split('/')[2] if r.source_used else ''}\n")
                        else: f.write(f"{doi}\t等待中\t\t\t\n")
            messagebox.showinfo("成功", f"已导出: {fp}")
        except Exception as e: messagebox.showerror("错误", f"导出失败: {e}")

    def _export_bibtex(self, fp):
        """导出为BibTeX格式"""
        entries = []
        for i, doi in enumerate(self.dois, 1):
            r = self.results.get(doi)
            meta = r if r else self.verify_cache.get(doi)
            if isinstance(meta, dict):
                authors = meta.get("authors", "")
                title = meta.get("title", "")
                journal = meta.get("journal", "")
                year = meta.get("year", "")
            elif meta:
                authors = getattr(meta, 'authors', '') or ''
                title = getattr(meta, 'title', '') or ''
                journal = getattr(meta, 'journal', '') or ''
                year = getattr(meta, 'year', '') or ''
            else:
                authors, title, journal, year = '', '', '', ''

            # 生成citekey: 第一作者姓+年份+单词首字母
            first_author = ''
            if authors:
                first_author = authors.split(',')[0].split(';')[0].split(' and ')[0].strip()
                first_author = first_author.split()[-1] if first_author.strip() else ''
            citekey = (first_author or 'ref') + (str(year) if year else '') + str(i)
            citekey = ''.join(c for c in citekey if c.isalnum())

            # 格式化作者
            bib_authors = authors.replace(';', ' and ').replace(',,', ',').strip() if authors else 'Unknown'

            entry_type = 'article'
            fields = []
            fields.append(f"  title = {{{title or doi}}}")
            fields.append(f"  author = {{{bib_authors}}}")
            if journal:
                fields.append(f"  journal = {{{journal}}}")
            if year:
                fields.append(f"  year = {{{year}}}")
            fields.append(f"  doi = {{{doi}}}")
            entries.append(f"@{entry_type}{{{citekey},\n" + ",\n".join(fields) + "\n}")

        with open(fp, 'w', encoding='utf-8') as f:
            f.write("\n\n".join(entries))

    def _export_gbt7714_file(self, fp):
        """导出为GB/T 7714格式到指定文件"""
        lines = []
        for doi in self.dois:
            result = self.results.get(doi)
            meta = result if result else self.verify_cache.get(doi, {})
            if isinstance(meta, dict):
                authors = meta.get("authors", "")
                title = meta.get("title", "")
                journal = meta.get("journal", "")
                year = meta.get("year", "")
            else:
                authors, title = meta.authors, meta.title
                journal, year = meta.journal, meta.year
            author_text = authors or "Anonymous"
            title = title or doi
            journal = journal or "[Journal title unavailable]"
            year = year or "n.d."
            lines.append(f"{author_text}. {title}[J]. {journal}, {year}. DOI: {doi}.")
        with open(fp, "w", encoding="utf-8") as f:
            f.write("\n".join(f"[{i}] {line}" for i, line in enumerate(lines, 1)))

    def _toggle_failed_filter(self):
        self._failed_only = not self._failed_only
        self.failed_filter_btn.set_text("显示全部" if self._failed_only else "仅显示失败")
        self._refresh_list_tab()

    def _export_gbt7714(self):
        """导出为GB/T 7714格式到指定文件"""
        lines = []
        for doi in self.dois:
            result = self.results.get(doi)
            meta = result if result else self.verify_cache.get(doi, {})
            if isinstance(meta, dict):
                authors = meta.get("authors", "")
                title = meta.get("title", "")
                journal = meta.get("journal", "")
                year = meta.get("year", "")
            else:
                authors, title = meta.authors, meta.title
                journal, year = meta.journal, meta.year
            author_text = authors or "佚名"
            title = title or doi
            parts = [f"{author_text}. {title}[J]"]
            if journal:
                parts.append(journal)
            if year:
                parts.append(year)
            lines.append(", ".join(parts) + f". DOI: {doi}.")
        try:
            with open(fp, "w", encoding="utf-8") as f:
                f.write("\n".join(f"[{i}] {line}" for i, line in enumerate(lines, 1)))
            messagebox.showinfo("导出完成", f"已导出 {len(lines)} 条参考文献。")
        except Exception:
            logging.exception("GB/T 7714 export failed")
            messagebox.showerror("导出错误", "写入参考文献文件失败。")

    def _browse_path(self):
        p = filedialog.askdirectory(title="选择PDF保存文件夹")
        if p: self.path_var.set(p); self.cfg["save_path"] = p; save_config(self.cfg)

    def _open_folder(self):
        p = self.path_var.get()
        if os.path.exists(p): os.startfile(p)
        else: messagebox.showwarning("提示", "文件夹不存在")

    def _refresh_lib(self):
        if not hasattr(self, 'lib_tv'): return
        self.lib_tv.delete(*self.lib_tv.get_children())
        p = self.path_var.get()
        if not os.path.exists(p): return
        files = []
        for f in os.listdir(p):
            full = os.path.join(p, f)
            if os.path.isfile(full) and f.lower().endswith('.pdf'):
                st = os.stat(full); sz = st.st_size
                szs = f"{sz/1024/1024:.1f} MB" if sz > 1024*1024 else f"{sz/1024:.0f} KB"
                mt = time.strftime("%Y-%m-%d %H:%M", time.localtime(st.st_mtime))
                files.append((f, szs, mt))
        files.sort(key=lambda x: x[0])
        for i, (n, s, m) in enumerate(files):
            self.lib_tv.insert("", tk.END, iid=str(i), values=(n, s, m))

    def _popup_lib_menu(self, event):
        item = self.lib_tv.identify_row(event.y)
        if item: self.lib_tv.selection_set(item); self.lib_menu.post(event.x_root, event.y_root)

    def _open_file(self):
        for item in self.lib_tv.selection():
            fn = self.lib_tv.item(item, "values")[0]
            full = os.path.join(self.path_var.get(), fn)
            if os.path.exists(full): os.startfile(full)

    def _open_location(self):
        p = self.path_var.get()
        if os.path.exists(p): os.startfile(p)

    def _del_files(self):
        sel = self.lib_tv.selection()
        if not sel: return
        if not messagebox.askyesno("确认", f"确定删除 {len(sel)} 个文件？"): return
        for item in sel:
            try: os.remove(os.path.join(self.path_var.get(), self.lib_tv.item(item,"values")[0]))
            except: pass
        self._refresh_lib()

    def _refresh_list_tab(self):
        if not hasattr(self, 'list_tv'): return
        journals = sorted({(r.journal or "").strip() for r in self.results.values()
                           if r and (r.journal or "").strip()})
        selected_journal = self.journal_filter_var.get()
        self.journal_filter_cb.configure(values=["全部期刊", *journals])
        if selected_journal not in ("全部期刊", *journals):
            selected_journal = "全部期刊"
            self.journal_filter_var.set(selected_journal)
        self.list_tv.delete(*self.list_tv.get_children())
        for i, doi in enumerate(self.dois):
            r = self.results.get(doi)
            if self._failed_only and (not r or r.success):
                continue
            if selected_journal != "全部期刊" and (not r or r.journal != selected_journal):
                continue
            if r:
                vals = ((r.title or doi)[:60], (r.authors or "")[:30], r.year or "",
                        (r.journal or "")[:30], doi, "成功" if r.success else "失败")
                tag = "ok" if r.success else "err"
            else:
                vi = self.verify_cache.get(doi)
                if vi and vi.get("valid"):
                    vals = ((vi.get("title") or doi)[:60], (vi.get("authors") or "")[:30],
                            vi.get("year") or "", (vi.get("journal") or "")[:30], doi, "已验证")
                else: vals = (doi, "", "", "", doi, "等待")
                tag = ""
            self.list_tv.insert("", tk.END, iid=str(i), values=vals, tags=(tag,))

    def _refresh_hist(self):
        if not hasattr(self, 'hist_tv'): return
        self.hist_tv.delete(*self.hist_tv.get_children())
        for i, rec in enumerate(load_history()):
            ok = rec.get('success', True)
            self.hist_tv.insert("", tk.END, iid=str(i), values=(
                rec.get('time',''), rec.get('doi',''), rec.get('title',''),
                "成功" if ok else "失败", rec.get('source','')),
                tags=("ok" if ok else "err",))

    def _clear_hist(self):
        if messagebox.askyesno("确认", "确定清空所有历史记录？"):
            clear_history(); self._refresh_hist()

    def _del_hist_sel(self):
        sel = self.hist_tv.selection()
        if not sel: return
        if messagebox.askyesno("确认", f"删除选中的 {len(sel)} 条记录？"):
            delete_history_records([int(s) for s in sel]); self._refresh_hist()

    def _popup_hist_menu(self, event):
        item = self.hist_tv.identify_row(event.y)
        if item:
            if item not in self.hist_tv.selection(): self.hist_tv.selection_set(item)
            self.hist_menu.tk_popup(event.x_root, event.y_root)

    def _copy_hist_doi(self):
        sel = self.hist_tv.selection()
        if sel:
            v = self.hist_tv.item(sel[0], "values")
            if v: self.root.clipboard_clear(); self.root.clipboard_append(v[1])

    def _open_hist_browser(self):
        sel = self.hist_tv.selection()
        if not sel: return
        idx = int(sel[0]); hist = load_history()
        if 0 <= idx < len(hist):
            rec = hist[idx]
            url = rec.get("landing_url","") or DOIDownloader.build_landing_url(rec.get('doi',''))
            if url: webbrowser.open(url)

    def _popup_task_menu(self, event):
        item = self.task_tv.identify_row(event.y)
        if item: self.task_tv.selection_set(item); self.task_menu.tk_popup(event.x_root, event.y_root)

    def _copy_task_doi(self):
        sel = self.task_tv.selection()
        if sel:
            v = self.task_tv.item(sel[0], "values")
            if v: self.root.clipboard_clear(); self.root.clipboard_append(v[1])

    def _copy_task_citation(self):
        """复制GB/T 7714格式引用到剪贴板"""
        sel = self.task_tv.selection()
        if not sel: return
        idx = int(sel[0])
        if not (0 <= idx < len(self.dois)): return
        doi = self.dois[idx]
        r = self.results.get(doi)
        meta = r if r else self.verify_cache.get(doi)
        if isinstance(meta, dict):
            authors = meta.get("authors", "")
            title = meta.get("title", "")
            journal = meta.get("journal", "")
            year = meta.get("year", "")
        elif meta:
            authors = getattr(meta, 'authors', '') or ''
            title = getattr(meta, 'title', '') or ''
            journal = getattr(meta, 'journal', '') or ''
            year = getattr(meta, 'year', '') or ''
        else:
            authors, title, journal, year = '', '', '', ''
        citation = f"{authors or '佚名'}. {title or doi}[J]. {journal or ''}, {year or ''}. DOI: {doi}."
        self.root.clipboard_clear()
        self.root.clipboard_append(citation)
        self._set_status("已复制引用到剪贴板", "ok")

    def _open_task_browser(self):
        sel = self.task_tv.selection()
        if not sel: return
        idx = int(sel[0])
        if 0 <= idx < len(self.dois):
            doi = self.dois[idx]; r = self.results.get(doi)
            url = (r.landing_url if r and r.landing_url else "") or DOIDownloader.build_landing_url(doi)
            webbrowser.open(url)

    def _on_task_double_click(self, event):
        """双击任务项：已下载则打开文件，失败则在浏览器中打开"""
        item = self.task_tv.identify_row(event.y)
        if not item: return
        self.task_tv.selection_set(item)
        idx = int(item)
        if 0 <= idx < len(self.dois):
            doi = self.dois[idx]; r = self.results.get(doi)
            if r and r.success and r.filepath and os.path.exists(r.filepath):
                # 已下载：打开PDF文件
                try:
                    os.startfile(r.filepath)
                except Exception:
                    webbrowser.open(r.filepath)
            else:
                # 未下载/失败：在浏览器中打开
                url = (r.landing_url if r and r.landing_url else "") or DOIDownloader.build_landing_url(doi)
                webbrowser.open(url)
                if r and not r.success:
                    self._set_status(f"已在浏览器中打开：{doi}，可手动下载PDF", "browser")

    def _reverify_one(self):
        """右键重新验证选中的DOI"""
        sel = self.task_tv.selection()
        if not sel: return
        idx = int(sel[0])
        if 0 <= idx < len(self.dois):
            doi = self.dois[idx]
            self.verify_cache.pop(doi, None)
            self._refresh_tasks()
            self._start_verify()

    def _retry_one(self):
        sel = self.task_tv.selection()
        if not sel: return
        idx = int(sel[0])
        if 0 <= idx < len(self.dois):
            doi = self.dois[idx]
            if doi in self.results: del self.results[doi]
            self._refresh_tasks(); self._update_stats(); self._start_download()

    def _remove_one(self):
        sel = self.task_tv.selection()
        if not sel: return
        idx = int(sel[0])
        if 0 <= idx < len(self.dois):
            doi = self.dois.pop(idx)
            self.results.pop(doi, None); self.verify_cache.pop(doi, None)
            self.checked = {str(int(i)-1) if int(i) > idx else i for i in self.checked}
            self._refresh_tasks(); self._update_stats()

    def _refresh_help(self):
        if not hasattr(self, 'help_tv'): return
        self.help_tv.delete(*self.help_tv.get_children())
        records = self.help_data.get("records", [])
        for i, r in enumerate(records):
            self.help_tv.insert("", tk.END, iid=str(i), values=(
                r.get("doi",""), r.get("site_name",""), r.get("status",""),
                r.get("request_time",""), r.get("receive_time","")),
                tags=(r.get("status", hr.STATUS_PENDING),))
        total = len(records)
        received = sum(1 for r in records if r.get("status") == hr.STATUS_RECEIVED)
        self.help_stat_lb.config(text=f"共 {total} 条 | 已收到 {received}")
        if hasattr(self, 'help_site_cb'):
            self.help_site_cb['values'] = [s["name"] for s in self.help_data.get("sites",[])]

    def _save_help_email(self):
        self.help_data["email"] = self.help_email_var.get().strip()
        hr.save_help_data(self.help_data); self._set_status("邮箱已保存", "ok")

    def _do_help_request(self):
        doi = clean_doi(self.help_doi_var.get())
        if not doi: messagebox.showwarning("提示", "请输入有效的 DOI"); return
        sn = self.help_site_var.get()
        if not sn: messagebox.showwarning("提示", "请选择求助网站"); return
        site = next((s for s in self.help_data.get("sites",[]) if s["name"]==sn), None)
        if not site: messagebox.showerror("错误", "未找到选中的网站"); return
        hr.add_help_record(self.help_data, doi, "", sn, self.help_email_var.get().strip())
        url = hr.build_help_url(site, doi)
        if url: webbrowser.open(url)
        self.help_doi_var.set(""); self._refresh_help()
        self._set_status(f"已在 {sn} 发起求助: {doi}", "dl")

    def _open_help_url(self):
        sel = self.help_tv.selection()
        if not sel: messagebox.showinfo("提示", "请先选择记录"); return
        idx = int(sel[0]); records = self.help_data.get("records",[])
        if 0 <= idx < len(records):
            r = records[idx]; sn = r.get("site_name",""); doi = r.get("doi","")
            site = next((s for s in self.help_data.get("sites",[]) if s["name"]==sn), None)
            if site: webbrowser.open(hr.build_help_url(site, doi))
            else: webbrowser.open(DOIDownloader.build_landing_url(doi))

    def _copy_help_doi(self):
        sel = self.help_tv.selection()
        if sel:
            v = self.help_tv.item(sel[0], "values")
            if v: self.root.clipboard_clear(); self.root.clipboard_append(v[0])

    def _set_help_status(self, status):
        for s in self.help_tv.selection():
            idx = int(s); records = self.help_data.get("records",[])
            if 0 <= idx < len(records):
                hr.update_record_status(self.help_data, records[idx]["id"], status)
        self._refresh_help()

    def _del_help_record(self):
        sel = self.help_tv.selection()
        if not sel: return
        if not messagebox.askyesno("确认", f"删除选中的 {len(sel)} 条记录？"): return
        hr.delete_records(self.help_data, [int(s) for s in sel]); self._refresh_help()

    def _popup_help_menu(self, event):
        item = self.help_tv.identify_row(event.y)
        if item:
            if item not in self.help_tv.selection(): self.help_tv.selection_set(item)
            self.help_menu.tk_popup(event.x_root, event.y_root)

    def _pick_from_queue(self):
        failed = [(d, self.results.get(d)) for d in self.dois
                  if d in self.results and not self.results[d].success]
        if not failed:
            if not self.dois: messagebox.showinfo("提示", "下载队列为空"); return
            failed = [(d, self.results.get(d)) for d in self.dois]
        win = tk.Toplevel(self.root); win.title("选择文献")
        win.geometry("460x360"); win.configure(bg=T["main"])
        win.transient(self.root); win.grab_set()
        tk.Label(win, text="双击选择要求助的文献", bg=T["main"], fg=T["fg"],
                 font=(FF, 10, "bold")).pack(pady=8)
        lf = tk.Frame(win, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        lf.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 8))
        lb = tk.Listbox(lf, bg=T["card"], fg=T["fg"], font=(FF, 9),
                        selectbackground=T["blue_light"], selectforeground=T["fg"],
                        activestyle="none", bd=0, highlightthickness=0)
        sb = ttk.Scrollbar(lf, orient=tk.VERTICAL, command=lb.yview)
        lb.configure(yscrollcommand=sb.set); sb.pack(side=tk.RIGHT, fill=tk.Y)
        lb.pack(fill=tk.BOTH, expand=True, padx=4, pady=4)
        for d, r in failed:
            lb.insert(tk.END, f"{d}  {(r.title[:45] if r and r.title else '')}")
        def on_pick(e=None):
            si = lb.curselection()
            if si: self.help_doi_var.set(failed[si[0]][0]); win.destroy()
        lb.bind("<Double-1>", on_pick)
        bf = tk.Frame(win, bg=T["main"]); bf.pack(pady=(0, 10))
        self._btn(bf, "选择", T["blue"], "#fff", (FF, 9), on_pick, padx=20, pady=3).pack(side=tk.LEFT, padx=4)
        self._outline_btn(bf, "取消", win.destroy, small=True).pack(side=tk.LEFT, padx=4)

    def _show_site_manager(self):
        win = tk.Toplevel(self.root); win.title("管理求助网站")
        win.geometry("580x460"); win.configure(bg=T["main"])
        win.transient(self.root); win.grab_set()
        tk.Label(win, text="求助网站管理", bg=T["main"], fg=T["fg"],
                 font=(FF, 12, "bold")).pack(anchor=tk.W, padx=16, pady=(12, 2))
        tk.Label(win, text="URL 中用 {doi} 作为占位符", bg=T["main"], fg=T["fg3"],
                 font=(FF, 8)).pack(anchor=tk.W, padx=16)
        lf = tk.Frame(win, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        lf.pack(fill=tk.BOTH, expand=True, padx=16, pady=8)
        cols = ("name","url")
        stv = ttk.Treeview(lf, columns=cols, show="headings", height=10)
        for c, txt, w in [("name","名称",130),("url","URL模板",400)]:
            stv.heading(c, text=txt); stv.column(c, width=w, anchor=tk.W)
        ssb = ttk.Scrollbar(lf, orient=tk.VERTICAL, command=stv.yview)
        stv.configure(yscrollcommand=ssb.set); ssb.pack(side=tk.RIGHT, fill=tk.Y)
        stv.pack(fill=tk.BOTH, expand=True, padx=2, pady=2)
        def refresh_sites():
            stv.delete(*stv.get_children())
            for i, s in enumerate(self.help_data.get("sites",[])):
                stv.insert("", tk.END, iid=str(i), values=(s["name"], s["url"]))
        refresh_sites()
        af = tk.Frame(win, bg=T["card"], highlightthickness=1, highlightbackground=T["border"])
        af.pack(fill=tk.X, padx=16, pady=(0, 4))
        afi = tk.Frame(af, bg=T["card"]); afi.pack(fill=tk.X, padx=10, pady=8)
        nv = tk.StringVar(); uv = tk.StringVar()
        tk.Label(afi, text="名称", bg=T["card"], fg=T["fg2"], font=(FF, 9)).grid(row=0, column=0, sticky=tk.W, pady=2)
        tk.Entry(afi, textvariable=nv, width=20, bg=T["input_bg"], fg=T["fg"],
                 relief=tk.FLAT, highlightthickness=1, highlightbackground=T["border"]).grid(row=0, column=1, padx=6, pady=2)
        tk.Label(afi, text="URL", bg=T["card"], fg=T["fg2"], font=(FF, 9)).grid(row=1, column=0, sticky=tk.W, pady=2)
        tk.Entry(afi, textvariable=uv, width=40, bg=T["input_bg"], fg=T["fg"],
                 relief=tk.FLAT, highlightthickness=1, highlightbackground=T["border"]).grid(row=1, column=1, padx=6, pady=2)
        def add_site():
            n, u = nv.get().strip(), uv.get().strip()
            if not n or not u: messagebox.showwarning("提示","名称和URL不能为空"); return
            hr.add_site(self.help_data, n, u, ""); nv.set(""); uv.set("")
            refresh_sites(); self._refresh_help()
        def del_site():
            sel = stv.selection()
            if sel and messagebox.askyesno("确认","删除选中的网站？"):
                hr.delete_site(self.help_data, int(sel[0])); refresh_sites(); self._refresh_help()
        bf = tk.Frame(win, bg=T["main"]); bf.pack(pady=(0, 10))
        self._btn(bf, "添加", T["blue"], "#fff", (FF, 9), add_site, padx=16, pady=3).pack(side=tk.LEFT, padx=4)
        self._outline_btn(bf, "删除选中", del_site, small=True).pack(side=tk.LEFT, padx=4)
        self._outline_btn(bf, "关闭", win.destroy, small=True).pack(side=tk.LEFT, padx=4)

    def _show_settings(self):
        win = tk.Toplevel(self.root); win.title("设置")
        win.geometry("540x560"); win.configure(bg=T["main"])
        win.transient(self.root); win.grab_set()
        cv = tk.Canvas(win, bg=T["main"], highlightthickness=0)
        sb = ttk.Scrollbar(win, orient=tk.VERTICAL, command=cv.yview)
        sf = tk.Frame(cv, bg=T["main"])
        sf.bind("<Configure>", lambda e: cv.configure(scrollregion=cv.bbox("all")))
        cv.create_window((0,0), window=sf, anchor="nw", width=520)
        cv.configure(yscrollcommand=sb.set); sb.pack(side=tk.RIGHT, fill=tk.Y)
        cv.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        cv.bind_all("<MouseWheel>", lambda e: cv.yview_scroll(int(-1*(e.delta/120)), "units"))
        row = [0]
        def sec(title):
            tk.Label(sf, text=title, bg=T["main"], fg=T["fg"], font=(FF, 10, "bold")).grid(
                row=row[0], column=0, columnspan=3, sticky=tk.W, padx=20, pady=(10, 4))
            row[0] += 1
        sec("下载源管理")
        self.src_var = tk.StringVar()
        tk.Entry(sf, textvariable=self.src_var, width=46, font=("Consolas",9),
                 bg=T["input_bg"], fg=T["fg"], relief=tk.FLAT,
                 highlightthickness=1, highlightbackground=T["border"]).grid(
            row=row[0], column=0, columnspan=2, sticky=tk.EW, padx=(20,4), pady=4)
        self._btn(sf, "添加", T["blue"], "#fff", (FF, 9), self._add_src, padx=14, pady=4).grid(
            row=row[0], column=2, sticky=tk.W, padx=(4,20), pady=4)
        row[0] += 1
        self.src_lb = tk.Listbox(sf, bg=T["input_bg"], fg=T["fg"], font=("Consolas",8),
            height=7, selectbackground=T["blue_light"], selectforeground=T["fg"],
            relief=tk.FLAT, bd=0, highlightthickness=1, highlightcolor=T["border"],
            highlightbackground=T["border"], activestyle="none")
        self.src_lb.grid(row=row[0], column=0, columnspan=3, sticky=tk.EW, padx=20, pady=4)
        for s in self.cfg.get("sources", DEFAULT_SOURCES): self.src_lb.insert(tk.END, s)
        row[0] += 1
        sf2 = tk.Frame(sf, bg=T["main"])
        sf2.grid(row=row[0], column=0, columnspan=3, sticky=tk.W, padx=20, pady=2)
        for txt, cmd in [("粘贴识别",self._paste_src),("删除",self._del_src),
                         ("上移",lambda:self._mv_src(-1)),("下移",lambda:self._mv_src(1))]:
            self._outline_btn(sf2, txt, cmd, small=True).pack(side=tk.LEFT, padx=2)
        row[0] += 1
        sec("文件命名")
        self.naming_var = tk.StringVar(value=self.cfg.get("naming_pattern","{title}"))
        ttk.Combobox(sf, textvariable=self.naming_var, width=46, state="readonly",
            values=["{title}","{title}-{authors}-{year}","{year}-{title}","{doi}","{authors}-{year}-{title}","{title}-{authors}-{year}-{doi}"]).grid(
            row=row[0], column=0, columnspan=3, sticky=tk.EW, padx=20, pady=4)
        row[0] += 1
        sec("下载参数")
        for lbl, vn, val, lo, hi in [("请求间隔(秒)","itv",self.cfg.get("request_interval",3),1,60),
            ("最大重试","mtry",self.cfg.get("max_retries",3),1,10),("超时(秒)","to",self.cfg.get("timeout",30),5,120),
            ("并发数","con",self.cfg.get("concurrent_downloads",1),1,5),("限速(KB/s,0=不限)","spd",self.cfg.get("speed_limit",0),0,10000)]:
            tk.Label(sf, text=lbl, bg=T["main"], fg=T["fg"], font=(FF,9)).grid(
                row=row[0], column=0, sticky=tk.W, padx=20)
            setattr(self, vn, tk.IntVar(value=val))
            tk.Spinbox(sf, from_=lo, to=hi, textvariable=getattr(self,vn), width=6,
                bg=T["input_bg"], fg=T["fg"], font=(FF,9), relief=tk.FLAT, bd=0,
                highlightthickness=1, highlightcolor=T["border"], highlightbackground=T["border"]).grid(
                row=row[0], column=1, sticky=tk.W, padx=8, pady=2)
            row[0] += 1
        self.proxy_var = tk.StringVar(value=self.cfg.get("proxy",""))
        tk.Label(sf, text="代理(可选)", bg=T["main"], fg=T["fg"], font=(FF,9)).grid(
            row=row[0], column=0, sticky=tk.W, padx=20)
        tk.Entry(sf, textvariable=self.proxy_var, width=36, bg=T["input_bg"], fg=T["fg"],
                 relief=tk.FLAT, highlightthickness=1, highlightbackground=T["border"]).grid(
            row=row[0], column=1, columnspan=2, sticky=tk.W, padx=8, pady=2)
        row[0] += 1
        self.clr_var = tk.BooleanVar(value=self.cfg.get("auto_clear_cache", True))
        tk.Checkbutton(sf, text="退出自动清除缓存", variable=self.clr_var,
            bg=T["main"], fg=T["fg"], font=(FF,9), selectcolor=T["card"],
            activebackground=T["main"], activeforeground=T["fg"], highlightthickness=0, bd=0).grid(
            row=row[0], column=0, columnspan=3, sticky=tk.W, padx=20, pady=6)
        row[0] += 1
        self._btn(sf, "保存设置", T["blue"], "#fff", (FF, 10, "bold"),
                  lambda: self._save_settings(win), padx=24, pady=8).grid(
            row=row[0], column=0, columnspan=3, pady=14)

    def _add_src(self):
        raw = self.src_var.get().strip()
        if not raw: return
        for line in [l.strip() for l in raw.split('\n') if l.strip()]:
            tpl = url_to_template(line)
            if tpl and tpl not in self.src_lb.get(0, tk.END): self.src_lb.insert(tk.END, tpl)
        self.src_var.set("")

    def _paste_src(self):
        try: text = self.root.clipboard_get().strip()
        except: return
        added = 0
        for line in [l.strip() for l in text.split('\n') if l.strip()]:
            tpl = url_to_template(line)
            if tpl and tpl not in self.src_lb.get(0, tk.END):
                self.src_lb.insert(tk.END, tpl); added += 1
        if added: messagebox.showinfo("识别完成", f"已添加 {added} 个源")

    def _del_src(self):
        sel = self.src_lb.curselection()
        if sel: self.src_lb.delete(sel[0])

    def _mv_src(self, d):
        sel = self.src_lb.curselection()
        if not sel: return
        i, ni = sel[0], sel[0]+d
        if 0 <= ni < self.src_lb.size():
            s = self.src_lb.get(i); self.src_lb.delete(i); self.src_lb.insert(ni, s); self.src_lb.selection_set(ni)

    def _save_settings(self, win):
        self.cfg["sources"] = list(self.src_lb.get(0, tk.END))
        self.cfg["naming_pattern"] = self.naming_var.get()
        self.cfg["request_interval"] = self.itv.get()
        self.cfg["max_retries"] = self.mtry.get()
        self.cfg["timeout"] = self.to.get()
        self.cfg["concurrent_downloads"] = self.con.get()
        self.cfg["speed_limit"] = self.spd.get()
        self.cfg["proxy"] = self.proxy_var.get()
        self.cfg["auto_clear_cache"] = self.clr_var.get()
        save_config(self.cfg); win.destroy(); self._set_status("设置已保存", "ok")

    def _show_tutorial(self):
        win = tk.Toplevel(self.root); win.title("使用教程")
        win.geometry("520x480"); win.configure(bg=T["main"]); win.transient(self.root)
        txt = tk.Text(win, bg=T["card"], fg=T["fg"], font=(FF, 10), wrap=tk.WORD,
            padx=20, pady=16, bd=0, relief=tk.FLAT, insertbackground=T["blue"],
            selectbackground=T["blue_light"])
        sb = ttk.Scrollbar(win, orient=tk.VERTICAL, command=txt.yview)
        txt.configure(yscrollcommand=sb.set); sb.pack(side=tk.RIGHT, fill=tk.Y)
        txt.pack(fill=tk.BOTH, expand=True)
        txt.insert("1.0", """DOI 文献批量下载工具 — 使用教程

一、快速开始
1. 在「下载任务」左侧粘贴 DOI，一行一个
2. 或点「导入」从 TXT/Excel/CSV 批量导入
3. 点「添加到队列」→「开始下载」

二、DOI 格式（自动识别）
  10.1038/s41586-020-2649-2
  https://doi.org/10.1038/...
  doi:10.1038/...

三、下载失败？
  - 右键「在浏览器中打开」手动获取
  - 到「文献求助」页一键跳转求助网站
  - 在设置中添加更多下载源

四、隐私安全
  不收集任何个人数据，不读取文档/浏览记录，
  不上传下载记录，代码完全开源。""")
        txt.configure(state=tk.DISABLED)

    def _on_close(self):
        if self.downloading:
            if not messagebox.askyesno("确认", "正在下载中，确定退出吗？\n未完成任务下次启动时恢复。"):
                return
            for d in self.dlers: d.stop()
            pending = [d for d in self.dois if d not in self.results or
                       (d in self.results and not self.results[d].success)]
            if pending: save_crash_queue(pending, self.cfg)
        if self.cfg.get("auto_clear_cache", True): clear_cache()
        save_config(self.cfg); self._closing = True; self.root.destroy()

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    app = App()
    app.run()
