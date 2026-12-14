from __future__ import annotations

import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import webbrowser
import winsound
import json
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "news"
DB_PATH = DATA / "news.sqlite3"
OPML_PATH = ROOT / "biotech.opml"
BG = "#0b1018"
PANEL = "#121a26"
PANEL2 = "#182333"
BORDER = "#273549"
TEXT = "#e7edf5"
MUTED = "#8494aa"
ACCENT = "#53d5bd"
BLUE = "#7cb8ff"
GOLD = "#f1bd63"


def db_connect():
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def migrate_db():
    DATA.mkdir(exist_ok=True)
    with db_connect() as db:
        db.execute("""CREATE TABLE IF NOT EXISTS articles(id TEXT PRIMARY KEY,published INTEGER,
            lang TEXT,stocks TEXT,title TEXT,link TEXT,source TEXT,summary TEXT DEFAULT '',
            is_read INTEGER DEFAULT 0,is_starred INTEGER DEFAULT 0,event_type TEXT DEFAULT 'NORMAL',priority INTEGER DEFAULT 0,event_category TEXT DEFAULT '公司/行业动态')""")
        db.execute("CREATE TABLE IF NOT EXISTS watchlist(ticker TEXT PRIMARY KEY, note TEXT DEFAULT '')")
        cols = {r[1] for r in db.execute("PRAGMA table_info(articles)")}
        for name, ddl in (("summary", "TEXT DEFAULT ''"), ("is_read", "INTEGER DEFAULT 0"),
                          ("is_starred", "INTEGER DEFAULT 0"), ("event_type", "TEXT DEFAULT 'NORMAL'"), ("priority", "INTEGER DEFAULT 0"), ("event_category", "TEXT DEFAULT '公司/行业动态'")):
            if name not in cols:
                db.execute(f"ALTER TABLE articles ADD COLUMN {name} {ddl}")


def feeds_from_opml():
    if not OPML_PATH.exists():
        return []
    root = ET.parse(OPML_PATH).getroot()
    return [(o.get("text", "Feed"), o.get("xmlUrl", "")) for o in root.findall(".//outline[@type='rss']")]


def us_eastern_datetime(timestamp):
    """Convert UTC epoch to US Eastern time with the current US DST rules."""
    utc_dt = datetime.fromtimestamp(timestamp, timezone.utc)
    year = utc_dt.year
    march_first = datetime(year, 3, 1, tzinfo=timezone.utc)
    second_sunday_march = 1 + (6 - march_first.weekday()) % 7 + 7
    november_first = datetime(year, 11, 1, tzinfo=timezone.utc)
    first_sunday_november = 1 + (6 - november_first.weekday()) % 7
    # DST starts at 02:00 EST (07:00 UTC) and ends at 02:00 EDT (06:00 UTC).
    dst_start = datetime(year, 3, second_sunday_march, 7, tzinfo=timezone.utc)
    dst_end = datetime(year, 11, first_sunday_november, 6, tzinfo=timezone.utc)
    daylight = dst_start <= utc_dt < dst_end
    offset = timedelta(hours=-4 if daylight else -5)
    return (utc_dt + offset).replace(tzinfo=timezone(offset, "EDT" if daylight else "EST"))


def format_dual_time(timestamp, include_date=False):
    utc_dt = datetime.fromtimestamp(timestamp, timezone.utc)
    beijing = utc_dt + timedelta(hours=8)
    eastern = us_eastern_datetime(timestamp)
    fmt = "%m-%d %H:%M" if not include_date else "%Y-%m-%d %H:%M"
    return (beijing.strftime(fmt) + " 北京\n" +
            eastern.strftime(fmt) + " " + eastern.tzname())


class BiopharmaReader:
    def __init__(self, root):
        self.root = root
        self.root.title("BioWire  |  Biopharma News Desk")
        self.root.geometry("1500x920")
        self.root.minsize(1000, 650)
        self.root.configure(bg=BG)
        migrate_db()
        self.filter_mode = "all"
        self.source_filter = ""
        self.rows = []
        self.selected_id = None
        self.refreshing = False
        self.auto_refresh = False
        self.countdown_after = None
        self.next_refresh_at = None
        self.search_after = None
        self.result_queue = queue.Queue()
        self._style()
        self._build()
        self.load_sources()
        self.load_news()
        self.update_stats()
        self.root.after(200, self.poll_worker)

    def _style(self):
        s = ttk.Style()
        s.theme_use("clam")
        s.configure("Treeview", background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                    borderwidth=0, rowheight=52, font=("Segoe UI", 10))
        s.configure("Treeview.Heading", background=PANEL2, foreground=MUTED,
                    relief="flat", borderwidth=0, font=("Segoe UI Semibold", 9))
        s.map("Treeview", background=[("selected", "#20384a")], foreground=[("selected", TEXT)])
        s.configure("Vertical.TScrollbar", background=PANEL2, troughcolor=PANEL,
                    bordercolor=PANEL, arrowcolor=MUTED)
        s.configure("Horizontal.TScrollbar", background=PANEL2, troughcolor=PANEL,
                    bordercolor=PANEL, arrowcolor=MUTED)
        s.configure("TCombobox", fieldbackground=PANEL2, background=PANEL2,
                    foreground=TEXT, arrowcolor=MUTED, bordercolor=BORDER)
        s.map("TCombobox", fieldbackground=[("readonly", PANEL2)], foreground=[("readonly", TEXT)])

    def button(self, parent, label, command, *, accent=False, compact=False):
        return tk.Button(parent, text=label, command=command, relief="flat", bd=0,
                         bg=ACCENT if accent else PANEL2, fg=BG if accent else TEXT,
                         activebackground="#35bda6" if accent else "#26364a",
                         activeforeground=BG if accent else TEXT,
                         padx=12 if compact else 16, pady=7 if compact else 9,
                         cursor="hand2", font=("Segoe UI Semibold", 9 if compact else 10))

    def _build(self):
        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_columnconfigure(1, weight=1)
        self._header()
        self._sidebar()
        self._workspace()
        self._statusbar()

    def _header(self):
        bar = tk.Frame(self.root, bg=BG, height=76)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        bar.grid_columnconfigure(1, weight=1)
        brand = tk.Frame(bar, bg=BG)
        brand.grid(row=0, column=0, padx=(24, 28), pady=15, sticky="w")
        tk.Label(brand, text="BIO", fg=ACCENT, bg=BG, font=("Segoe UI Black", 19)).pack(side="left")
        tk.Label(brand, text="WIRE", fg=TEXT, bg=BG, font=("Segoe UI Black", 19)).pack(side="left")
        tk.Label(brand, text="  NEWS DESK", fg=MUTED, bg=BG,
                 font=("Segoe UI Semibold", 9)).pack(side="left", padx=(8, 0), pady=(7, 0))
        self.header_stats = tk.Label(bar, text="", fg=MUTED, bg=BG, font=("Segoe UI", 10))
        self.header_stats.grid(row=0, column=1, sticky="w")
        controls = tk.Frame(bar, bg=BG)
        controls.grid(row=0, column=2, padx=22, sticky="e")
        config_path = DATA / "settings.json"
        try: interval = int(json.loads(config_path.read_text(encoding="utf-8-sig")).get("interval_minutes", 5))
        except Exception: interval = 5
        self.interval_var = tk.StringVar(value=f"{interval} 分钟")
        self.interval_menu = ttk.Combobox(controls, textvariable=self.interval_var,
            values=["1 分钟", "5 分钟", "10 分钟", "15 分钟", "30 分钟", "60 分钟"],
            state="readonly", width=9)
        self.interval_menu.pack(side="left", padx=(0, 8))
        self.interval_menu.bind("<<ComboboxSelected>>", self.interval_changed)
        self.refresh_btn = self.button(controls, "▶  启动采集", self.toggle_auto_refresh, accent=True)
        self.refresh_btn.pack(side="left", padx=(0, 9))
        self.button(controls, "⚙  信息源", self.manage_feeds).pack(side="left")
        self.button(controls, "ⓘ  分类规则", self.show_rules, compact=True).pack(side="left", padx=(8,0))
        tk.Frame(self.root, bg=BORDER, height=1).grid(row=0, column=0, columnspan=2, sticky="sew")

    def _sidebar(self):
        rail = tk.Frame(self.root, bg=PANEL, width=180)
        rail.grid(row=1, column=0, sticky="nsew")
        rail.grid_propagate(False)
        tk.Label(rail, text="工作台", fg=MUTED, bg=PANEL, font=("Segoe UI Semibold", 9)).pack(
            anchor="w", padx=20, pady=(22, 9))
        self.nav_buttons = {}
        for mode, label in [("all", "◈   全部新闻"), ("unread", "●   未读"), ("starred", "☆   收藏"), ("watchlist", "⌁   自选股")]:
            b = tk.Button(rail, text=label, command=lambda m=mode: self.set_mode(m), anchor="w",
                          relief="flat", bd=0, padx=12, pady=8, bg=PANEL, fg=TEXT,
                          activebackground=PANEL2, activeforeground=ACCENT,
                          font=("Segoe UI Semibold", 10), cursor="hand2")
            b.pack(fill="x", padx=10, pady=2)
            self.nav_buttons[mode] = b
        tk.Frame(rail, bg=BORDER, height=1).pack(fill="x", padx=18, pady=18)
        tk.Label(rail, text="来源", fg=MUTED, bg=PANEL, font=("Segoe UI Semibold", 9)).pack(
            anchor="w", padx=20, pady=(0, 8))
        self.source_list = tk.Frame(rail, bg=PANEL)
        self.source_list.pack(fill="x", padx=10)
        tk.Frame(rail, bg=BORDER, height=1).pack(fill="x", padx=18, pady=18)
        tk.Label(rail, text="快速操作", fg=MUTED, bg=PANEL,
                 font=("Segoe UI Semibold", 9)).pack(anchor="w", padx=20, pady=(0, 9))
        self.button(rail, "↗   打开数据目录", self.open_data_dir, compact=True).pack(fill="x", padx=14, pady=3)
        self.button(rail, "⇧   导出订阅 OPML", self.export_opml, compact=True).pack(fill="x", padx=14, pady=3)
        self.button(rail, "◷   查看采集日志", self.show_log, compact=True).pack(fill="x", padx=14, pady=3)
        self.button(rail, "⌁   管理自选股", self.manage_watchlist, compact=True).pack(fill="x", padx=14, pady=3)
        tk.Label(rail, text="LOCAL  ·  RSS  ·  US BIOTECH", fg="#53647a", bg=PANEL,
                 font=("Segoe UI Semibold", 8)).pack(side="bottom", anchor="w", padx=18, pady=16)

    def _workspace(self):
        work = tk.Frame(self.root, bg=BG)
        work.grid(row=1, column=1, sticky="nsew", padx=(0, 18), pady=(15, 10))
        work.grid_rowconfigure(2, weight=1)
        work.grid_columnconfigure(0, weight=1)
        title_row = tk.Frame(work, bg=BG)
        title_row.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        self.page_title = tk.Label(title_row, text="全部新闻", bg=BG, fg=TEXT,
                                   font=("Segoe UI Semibold", 19))
        self.page_title.pack(side="left")
        self.result_label = tk.Label(title_row, text="", bg=BG, fg=MUTED, font=("Segoe UI", 9))
        self.result_label.pack(side="left", padx=12, pady=(7, 0))
        actions = tk.Frame(title_row, bg=BG)
        actions.pack(side="right")
        self.button(actions, "✓ 标记已读", self.mark_selected_read, compact=True).pack(side="left", padx=4)
        self.button(actions, "☆ 收藏", self.toggle_star, compact=True).pack(side="left", padx=4)
        self.button(actions, "↗ 原文", self.open_article, compact=True).pack(side="left", padx=(4, 0))

        filters = tk.Frame(work, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        filters.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        filters.grid_columnconfigure(0, weight=1)
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self.schedule_search())
        search = tk.Entry(filters, textvariable=self.search_var, bg=PANEL, fg=TEXT,
                          insertbackground=ACCENT, relief="flat", bd=0,
                          font=("Segoe UI", 11))
        search.insert(0, "搜索标题、股票代码、公司或来源…")
        search.config(fg=MUTED)
        search.bind("<FocusIn>", lambda e: self._search_focus(search, True))
        search.bind("<FocusOut>", lambda e: self._search_focus(search, False))
        search.grid(row=0, column=0, sticky="ew", padx=14, pady=12)
        self.sort_var = tk.StringVar(value="最新优先")
        sort = ttk.Combobox(filters, textvariable=self.sort_var, values=["最新优先", "最早优先"],
                            state="readonly", width=12)
        sort.bind("<<ComboboxSelected>>", lambda e: self.load_news())
        sort.grid(row=0, column=1, padx=(4, 13), pady=8)

        split = tk.PanedWindow(work, orient="horizontal", bg=BG, bd=0, sashwidth=9,
                               sashrelief="raised", showhandle=True, sashpad=2,
                               opaqueresize=True, handlesize=8)
        split.grid(row=2, column=0, sticky="nsew")
        list_panel = tk.Frame(split, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        detail = tk.Frame(split, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        split.add(list_panel, minsize=370, width=700, stretch="always")
        split.add(detail, minsize=280, width=420, stretch="always")
        self.split = split
        # The sash owns pane geometry, independent of wrapped text size.
        detail.grid_propagate(False)
        list_panel.grid_propagate(False)
        self._article_list(list_panel)
        self._article_detail(detail)

    def _article_list(self, panel):
        cols = ("time", "stocks", "priority", "category", "source", "title")
        self.tree = ttk.Treeview(panel, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("time", text="时间")
        self.tree.heading("stocks", text="股票")
        self.tree.heading("priority", text="重要性")
        self.tree.heading("category", text="事件类型")
        self.tree.heading("source", text="来源")
        self.tree.heading("title", text="新闻标题")
        self.tree.column("time", width=145, minwidth=138, stretch=False, anchor="w")
        self.tree.column("stocks", width=82, minwidth=60, stretch=False, anchor="w")
        self.tree.column("priority", width=88, minwidth=78, stretch=False, anchor="center")
        self.tree.column("category", width=128, minwidth=90, stretch=False, anchor="center")
        self.tree.column("source", width=118, minwidth=85, stretch=False, anchor="w")
        self.tree.column("title", width=360, minwidth=180, stretch=True, anchor="w")
        self.tree.tag_configure("unread", foreground=TEXT)
        self.tree.tag_configure("read", foreground="#8190a4")
        self.tree.tag_configure("starred", foreground=GOLD)
        self.priority_labels = {}
        y = ttk.Scrollbar(panel, orient="vertical", command=self.tree.yview)
        x = ttk.Scrollbar(panel, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=lambda *a: (y.set(*a), self.root.after_idle(self.place_priority_labels)),
                            xscrollcommand=lambda *a: (x.set(*a), self.root.after_idle(self.place_priority_labels)))
        self.tree.grid(row=0, column=0, sticky="nsew")
        y.grid(row=0, column=1, sticky="ns")
        x.grid(row=1, column=0, sticky="ew")
        panel.grid_rowconfigure(0, weight=1)
        panel.grid_columnconfigure(0, weight=1)
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self.root.after_idle(self.place_priority_labels), add="+")
        self.tree.bind("<Double-1>", lambda e: self.open_article())
        self.tree.bind("<space>", lambda e: self.toggle_star())
        self.tree.bind("<Configure>", lambda e: self.root.after_idle(self.place_priority_labels))

    def _article_detail(self, panel):
        panel.grid_columnconfigure(0, weight=1)
        panel.grid_rowconfigure(4, weight=1)
        header = tk.Frame(panel, bg=PANEL)
        header.grid(row=0, column=0, sticky="ew", padx=22, pady=(22, 12))
        self.detail_badges = tk.Label(header, text="选择一条新闻", fg=ACCENT, bg=PANEL,
                                      font=("Segoe UI Semibold", 9))
        self.detail_badges.pack(anchor="w")
        self.title_font = tkfont.Font(root=self.root, family="Segoe UI Semibold", size=14)
        self.title_fit_job = None
        self.detail_title = tk.Text(panel, height=1, width=1, fg=TEXT, bg=PANEL,
                                    wrap="word", relief="flat", bd=0, padx=0, pady=0,
                                    font=self.title_font, cursor="xterm",
                                    takefocus=True, insertwidth=0, selectbackground="#31506a")
        self.detail_title.insert("1.0", "从新闻列表中选择一条消息")
        self.detail_title.bind("<KeyPress>", self.title_keypress)
        self.detail_title.bind("<Control-c>", self.copy_title)
        self.detail_title.bind("<Control-C>", self.copy_title)
        self.detail_title.bind("<Button-3>", self.title_context_menu)
        self.detail_title.bind("<Configure>", self.fit_title_height)
        self.detail_title.grid(row=1, column=0, sticky="ew", padx=22, pady=(0, 14))
        panel.bind("<Configure>", self.fit_title_height)
        meta = tk.Frame(panel, bg=PANEL2)
        meta.grid(row=2, column=0, sticky="ew", padx=22, pady=(0, 14))
        self.detail_meta = tk.Label(meta, text="", fg=MUTED, bg=PANEL2, justify="left",
                                    anchor="w", padx=12, pady=10, font=("Segoe UI", 9))
        self.detail_meta.pack(fill="x")
        tk.Label(panel, text="新闻摘要", fg=MUTED, bg=PANEL,
                 font=("Segoe UI Semibold", 9)).grid(row=3, column=0, sticky="w", padx=22, pady=(1, 6))
        self.summary = tk.Text(panel, bg=PANEL, fg="#c1ccda", insertbackground=ACCENT,
                               relief="flat", wrap="word", bd=0, padx=22, pady=4,
                               font=("Segoe UI", 11), spacing1=3, spacing3=7)
        self.summary.grid(row=4, column=0, sticky="nsew", padx=(0, 4))
        self.summary.configure(state="disabled")
        foot = tk.Frame(panel, bg=PANEL)
        foot.grid(row=5, column=0, sticky="ew", padx=22, pady=14)
        self.button(foot, "在浏览器中打开原文  ↗", self.open_article, accent=True).pack(side="left")
        self.button(foot, "标记为未读", self.mark_selected_unread, compact=True).pack(side="right")

    def _statusbar(self):
        bottom = tk.Frame(self.root, bg=PANEL, height=30)
        bottom.grid(row=2, column=0, columnspan=2, sticky="ew")
        self.status_var = tk.StringVar(value="就绪 · 新闻保存在本机")
        tk.Label(bottom, textvariable=self.status_var, fg=MUTED, bg=PANEL,
                 font=("Segoe UI", 9)).pack(side="left", padx=16, pady=6)
        self.status_right = tk.Label(bottom, text="代理  127.0.0.1:10808", fg="#667890", bg=PANEL,
                                     font=("Segoe UI", 9))
        self.status_right.pack(side="right", padx=16)

    def _search_focus(self, widget, focused):
        placeholder = "搜索标题、股票代码、公司或来源…"
        if focused and self.search_var.get() == placeholder:
            self.search_var.set("")
            widget.config(fg=TEXT)
        elif not focused and not self.search_var.get():
            self.search_var.set(placeholder)
            widget.config(fg=MUTED)

    def schedule_search(self):
        if self.search_after:
            self.root.after_cancel(self.search_after)
        self.search_after = self.root.after(250, self.load_news)

    def load_sources(self):
        for w in self.source_list.winfo_children():
            w.destroy()
        with db_connect() as db:
            sources = db.execute("SELECT source,COUNT(*) n FROM articles GROUP BY source ORDER BY source").fetchall()
        for row in sources:
            name = row["source"]
            label = name.replace("GlobeNewswire", "GlobeNewswire").replace("Business Wire Health: ", "Business Wire · ")
            b = tk.Button(self.source_list, text=f"◦  {label}  ·  {row['n']}", anchor="w",
                          command=lambda n=name: self.set_source(n), relief="flat", bd=0,
                          bg=PANEL, fg=MUTED, activebackground=PANEL2, activeforeground=TEXT,
                          padx=10, pady=7, font=("Segoe UI", 9), cursor="hand2")
            b.pack(fill="x", pady=1)
        tk.Button(self.source_list, text="＋ 管理订阅源", anchor="w", command=self.manage_feeds,
                  relief="flat", bd=0, bg=PANEL, fg=ACCENT, activebackground=PANEL2,
                  padx=10, pady=8, font=("Segoe UI Semibold", 9), cursor="hand2").pack(fill="x", pady=(7, 0))

    def set_mode(self, mode):
        self.filter_mode = mode
        self.source_filter = ""
        titles = {"all": "全部新闻", "unread": "未读新闻", "starred": "收藏新闻", "watchlist": "自选股新闻"}
        self.page_title.config(text=titles[mode])
        self.load_news()

    def set_source(self, source):
        self.source_filter = source
        self.filter_mode = "all"
        self.page_title.config(text=source)
        self.load_news()

    def load_news(self):
        if not hasattr(self, "tree"):
            return
        q = self.search_var.get().strip() if hasattr(self, "search_var") else ""
        if q == "搜索标题、股票代码、公司或来源…":
            q = ""
        sql = "SELECT * FROM articles WHERE 1=1"
        args = []
        if self.filter_mode == "unread":
            sql += " AND is_read=0"
        elif self.filter_mode == "starred":
            sql += " AND is_starred=1"
        elif self.filter_mode == "watchlist":
            sql += " AND EXISTS (SELECT 1 FROM watchlist w WHERE ',' || REPLACE(REPLACE(REPLACE(REPLACE(articles.stocks, 'Nasdaq:', ''), 'NYSE:', ''), 'NYSE American:', ''), ' ', '') || ',' LIKE '%,' || w.ticker || ',%')"
        if self.source_filter:
            sql += " AND source=?"
            args.append(self.source_filter)
        if q:
            sql += " AND (title LIKE ? OR stocks LIKE ? OR source LIKE ? OR summary LIKE ?)"
            args.extend([f"%{q}%"] * 4)
        sql += " ORDER BY published " + ("ASC" if self.sort_var.get() == "最早优先" else "DESC") + ", id DESC LIMIT 3000"
        with db_connect() as db:
            records = db.execute(sql, args).fetchall()
        self.rows = records
        old = self.tree.selection()
        old_id = old[0] if old else self.selected_id
        for label in self.priority_labels.values(): label.destroy()
        self.priority_labels.clear()
        self.tree.delete(*self.tree.get_children())
        for row in records:
            date = format_dual_time(row["published"])
            stocks = row["stocks"] or "—"
            source = row["source"].replace("Business Wire Health: ", "Business Wire · ")
            title = ("★  " if row["is_starred"] else "") + row["title"]
            priority_label = {3: "CRITICAL", 2: "HIGH", 1: "MEDIUM", 0: "NORMAL"}.get(row["priority"], "NORMAL")
            tag = "starred" if row["is_starred"] else ("read" if row["is_read"] else "unread")
            self.tree.insert("", "end", iid=row["id"], values=(date, stocks, "", row["event_category"], source, title), tags=(tag,))
            label = tk.Label(self.tree, text=priority_label,
                             fg={3:"#ff7777",2:"#ffae70",1:"#f0ca72",0:"#91a1b6"}.get(row["priority"],"#91a1b6"),
                             bg=PANEL, font=("Segoe UI Semibold", 8))
            self.priority_labels[row["id"]] = label
        self.root.after_idle(self.place_priority_labels)
        self.result_label.config(text=f"{len(records):,} 条")
        self.update_stats()
        if old_id and self.tree.exists(old_id):
            self.tree.selection_set(old_id)
            self.tree.focus(old_id)
        elif records:
            self.tree.selection_set(records[0]["id"])
            self.tree.focus(records[0]["id"])
        else:
            self.selected_id = None
            self.show_empty_detail()

    def show_empty_detail(self):
        self.detail_badges.config(text="没有符合条件的新闻")
        self.set_detail_title("调整搜索词或筛选条件")
        self.detail_meta.config(text="")
        self.summary.configure(state="normal")
        self.summary.delete("1.0", "end")
        self.summary.insert("1.0", "新抓取的新闻会显示在这里。点击右上角“刷新新闻”获取最新内容。")
        self.summary.configure(state="disabled")

    def set_detail_title(self, text):
        self.detail_title.configure(state="normal")
        self.detail_title.delete("1.0", "end")
        self.detail_title.insert("1.0", text)
        self.detail_title.configure(state="disabled")
        self.detail_title.yview_moveto(0)
        self.fit_title_height()

    def fit_title_height(self, _event=None):
        if self.title_fit_job is None:
            self.title_fit_job = self.root.after_idle(self._resize_title)

    def _resize_title(self):
        self.title_fit_job = None
        title = self.detail_title
        if title.winfo_width() <= 1:
            return
        layout = (title.winfo_width(), title.master.winfo_height(), title.get("1.0", "end-1c"))
        if layout == getattr(self, "_title_layout", None):
            return
        self._title_layout = layout
        # Include Tk's terminating newline to count the final wrapped line.
        # Tk's display-line count omits a wrapped fragment at some widths, so
        # reserve one extra visual line to keep the last row visible.
        lines = max(1, (title.count("1.0", "end-1c", "displaylines") or (1,))[0] + 1)
        if int(title.cget("height")) != lines:
            title.configure(height=lines)
        title.yview_moveto(0)

    @staticmethod
    def title_keypress(event):
        if event.keysym.lower() == "c" and (event.state & 0x4): return None
        if event.keysym in ("Left", "Right", "Up", "Down", "Home", "End", "Prior", "Next"): return None
        if event.keysym in ("Shift_L", "Shift_R", "Control_L", "Control_R"): return None
        return "break"

    def copy_title(self, _event=None):
        try:
            selected = self.detail_title.get("sel.first", "sel.last")
        except tk.TclError:
            selected = self.detail_title.get("1.0", "end-1c")
        self.root.clipboard_clear()
        self.root.clipboard_append(selected)
        return "break"

    def title_context_menu(self, event):
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label="复制", command=self.copy_title)
        menu.add_command(label="全选", command=lambda: self.detail_title.tag_add("sel", "1.0", "end-1c"))
        menu.tk_popup(event.x_root, event.y_root)

    def place_priority_labels(self):
        if not hasattr(self, "tree") or not self.tree.winfo_exists(): return
        visible = set(self.tree.get_children())
        for iid, label in list(self.priority_labels.items()):
            if iid not in visible:
                label.place_forget(); continue
            box = self.tree.bbox(iid, "#3")
            if not box:
                label.place_forget(); continue
            x, y, width, height = box
            if width < 12 or y + height < 0 or y > self.tree.winfo_height():
                label.place_forget(); continue
            label.configure(bg="#20384a" if iid in self.tree.selection() else PANEL)
            label.place(x=x + 7, y=y + 1, width=max(0, width - 14), height=max(0, height - 2))

    def on_select(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        article_id = sel[0]
        with db_connect() as db:
            row = db.execute("SELECT * FROM articles WHERE id=?", (article_id,)).fetchone()
        if not row:
            return
        self.selected_id = article_id
        event = row["event_type"] or "NORMAL"
        self.detail_badges.config(text=f"{event}  ·  {row['event_category']}  ·  {row['stocks'] or 'BIOTECH NEWS'}" + ("  ·  ★ 已收藏" if row["is_starred"] else ""),
                                  fg="#ff8178" if row["priority"] >= 3 else ("#ffae70" if row["priority"] == 2 else (GOLD if row["priority"] == 1 else MUTED)))
        self.set_detail_title(row["title"])
        when = format_dual_time(row["published"], include_date=True)
        self.detail_meta.config(text=f"{row['source']}\n{when}    ·    {row['lang'] or 'en'}")
        self.summary.configure(state="normal")
        self.summary.delete("1.0", "end")
        summary = (row["summary"] or "").strip()
        self.summary.insert("1.0", summary if summary else "该订阅源没有提供新闻摘要。打开原文查看完整报道。")
        self.summary.configure(state="disabled")
        if not row["is_read"]:
            with db_connect() as db:
                db.execute("UPDATE articles SET is_read=1 WHERE id=?", (article_id,))
            self.root.after_idle(lambda: self._refresh_row_tag(article_id))

    def _refresh_row_tag(self, article_id):
        if self.tree.exists(article_id):
            tags = self.tree.item(article_id, "tags")
            if "unread" in tags:
                self.tree.item(article_id, tags=("read",))
        self.update_stats()

    def selected_record(self):
        sel = self.tree.selection()
        if not sel:
            return None
        with db_connect() as db:
            return db.execute("SELECT * FROM articles WHERE id=?", (sel[0],)).fetchone()

    def mark_selected_read(self):
        row = self.selected_record()
        if row:
            with db_connect() as db:
                db.execute("UPDATE articles SET is_read=1 WHERE id=?", (row["id"],))
            self.load_news()
            self.status_var.set("已标记为已读")

    def mark_selected_unread(self):
        row = self.selected_record()
        if row:
            with db_connect() as db:
                db.execute("UPDATE articles SET is_read=0 WHERE id=?", (row["id"],))
            self.load_news()
            self.status_var.set("已标记为未读")

    def toggle_star(self):
        row = self.selected_record()
        if row:
            value = 0 if row["is_starred"] else 1
            with db_connect() as db:
                db.execute("UPDATE articles SET is_starred=? WHERE id=?", (value, row["id"]))
            self.load_news()
            self.status_var.set("已加入收藏" if value else "已取消收藏")

    def open_article(self):
        row = self.selected_record()
        if row:
            webbrowser.open(row["link"])
            with db_connect() as db:
                db.execute("UPDATE articles SET is_read=1 WHERE id=?", (row["id"],))
            self.status_var.set("已在浏览器中打开原文")

    def interval_changed(self, _event=None):
        try:
            minutes = int(self.interval_var.get().split()[0])
            config = DATA / "settings.json"
            settings = json.loads(config.read_text(encoding="utf-8-sig")) if config.exists() else {}
            settings["interval_minutes"] = minutes
            config.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")
            self.status_var.set(f"自动采集间隔已设为 {minutes} 分钟")
            if self.auto_refresh and not self.refreshing:
                self.schedule_next_refresh(minutes)
        except Exception as exc:
            self.status_var.set(f"间隔保存失败：{exc}")

    def toggle_auto_refresh(self):
        if self.auto_refresh:
            self.auto_refresh = False
            self.cancel_countdown()
            self.refresh_btn.config(text="▶  启动采集", state="normal", bg=ACCENT, fg=BG)
            self.status_var.set("自动采集已停止" + ("，当前抓取结束后停止" if self.refreshing else ""))
            return
        self.auto_refresh = True
        self.set_refresh_button("collecting")
        self.status_var.set("自动采集已启动 · 立即执行首轮采集")
        self.start_refresh()

    def set_refresh_button(self, mode):
        if mode == "collecting":
            text = "■  采集中…（点击停止）"
        elif mode == "countdown":
            remain = max(0, int(self.next_refresh_at - time.monotonic() + 0.999))
            minutes, seconds = divmod(remain, 60)
            text = f"■  下轮采集 {minutes:02d}:{seconds:02d}"
        else:
            text = "▶  启动采集"
        active = mode != "stopped"
        self.refresh_btn.config(text=text, state="normal",
                                bg="#d57878" if active else ACCENT,
                                fg="white" if active else BG)

    def cancel_countdown(self):
        if self.countdown_after:
            try: self.root.after_cancel(self.countdown_after)
            except tk.TclError: pass
        self.countdown_after = None
        self.next_refresh_at = None

    def schedule_next_refresh(self, minutes=None):
        self.cancel_countdown()
        if not self.auto_refresh or self.refreshing: return
        minutes = minutes or int(self.interval_var.get().split()[0])
        self.next_refresh_at = time.monotonic() + minutes * 60
        self.update_countdown()

    def update_countdown(self):
        self.countdown_after = None
        if not self.auto_refresh or self.next_refresh_at is None: return
        remaining = self.next_refresh_at - time.monotonic()
        if remaining <= 0:
            self.next_refresh_at = None
            self.start_refresh()
            return
        self.set_refresh_button("countdown")
        self.countdown_after = self.root.after(1000, self.update_countdown)

    def start_refresh(self):
        if self.refreshing:
            return
        self.refreshing = True
        if self.auto_refresh:
            self.cancel_countdown()
            self.set_refresh_button("collecting")
        started_at = datetime.now().astimezone().strftime("%H:%M:%S")
        self.status_var.set(f"采集中 · 本轮启动 {started_at}")

        def run():
            try:
                py = Path(sys.executable)
                if py.name.lower() == "pythonw.exe":
                    candidate = py.with_name("python.exe")
                    py = candidate if candidate.exists() else py
                env = os.environ.copy()
                flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                proc = subprocess.Popen([str(py), str(ROOT / "refresh.py")], cwd=ROOT,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                        text=True, encoding="utf-8", errors="replace", env=env,
                                        creationflags=flags, startupinfo=self.hidden_startupinfo())
                output, _ = proc.communicate()
                self.result_queue.put((proc.returncode, output, None))
            except Exception as exc:
                self.result_queue.put((1, "", str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def poll_worker(self):
        try:
            code, output, launch_error = self.result_queue.get_nowait()
            self.refreshing = False
            if not self.auto_refresh:
                self.set_refresh_button("stopped")
            self.load_sources()
            self.load_news()
            with db_connect() as db:
                critical = db.execute("SELECT COUNT(*) FROM articles WHERE priority >= 3 AND is_read=0").fetchone()[0]
            errors = [line for line in output.splitlines() if "ERROR" in line]
            lines = [line for line in output.splitlines() if "HTTP 200 /" in line or " ERROR " in line]
            ok = sum("HTTP 200 /" in line for line in lines)
            failed = sum(" ERROR " in line for line in lines) + (1 if launch_error else 0)
            new = sum(int(m.group(1)) for line in lines if (m := re.search(r"/\s*\d+ items\s*/\s*(\d+) new", line)))
            completed_at = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")
            report = f"采集完成 {completed_at} · 成功 {ok} 个 · 失败 {failed} 个 · 新增 {new} 条"
            if code == 0:
                self.status_var.set(report + (f" · {critical} 条重大新闻未读" if critical else ""))
                if critical:
                    try: winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                    except Exception: pass
            else:
                self.status_var.set(report)
                if errors or launch_error:
                    messagebox.showwarning("采集结果", report + "\n\n" + ("\n".join(errors) if errors else launch_error))
            if self.auto_refresh:
                self.schedule_next_refresh()
        except queue.Empty:
            pass
        self.root.after(250, self.poll_worker)

    @staticmethod
    def hidden_startupinfo():
        if os.name != "nt": return None
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = 0
        return info

    def update_stats(self):
        with db_connect() as db:
            total = db.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            unread = db.execute("SELECT COUNT(*) FROM articles WHERE is_read=0").fetchone()[0]
            starred = db.execute("SELECT COUNT(*) FROM articles WHERE is_starred=1").fetchone()[0]
        self.header_stats.config(text=f"{total:,} 篇新闻     ·     {unread:,} 未读     ·     {starred:,} 收藏")
        with db_connect() as db:
            watch = db.execute("SELECT COUNT(*) FROM articles WHERE EXISTS (SELECT 1 FROM watchlist w WHERE ',' || REPLACE(REPLACE(REPLACE(REPLACE(articles.stocks, 'Nasdaq:', ''), 'NYSE:', ''), 'NYSE American:', ''), ' ', '') || ',' LIKE '%,' || w.ticker || ',%')").fetchone()[0]
        for mode, base in [("all", "◈   全部新闻"), ("unread", "●   未读"), ("starred", "☆   收藏"), ("watchlist", "⌁   自选股")]:
            suffix = {"all": total, "unread": unread, "starred": starred, "watchlist": watch}[mode]
            self.nav_buttons[mode].config(text=f"{base}   {suffix}",
                                          fg=ACCENT if self.filter_mode == mode else TEXT,
                                          bg=PANEL2 if self.filter_mode == mode else PANEL)

    def manage_watchlist(self):
        win = tk.Toplevel(self.root)
        win.title("自选股管理")
        win.geometry("520x430")
        win.configure(bg=BG)
        win.transient(self.root)
        tk.Label(win, text="自选股", fg=TEXT, bg=BG, font=("Segoe UI Semibold", 18)).pack(anchor="w", padx=22, pady=(18, 2))
        tk.Label(win, text="输入美股代码，新闻中的股票代码会自动匹配。", fg=MUTED, bg=BG).pack(anchor="w", padx=22, pady=(0, 13))
        box = tk.Listbox(win, bg=PANEL, fg=TEXT, selectbackground="#20384a", relief="flat", height=12,
                         font=("Consolas", 12), highlightthickness=1, highlightbackground=BORDER)
        box.pack(fill="both", expand=True, padx=20, pady=(0, 12))
        def reload_box():
            box.delete(0, "end")
            with db_connect() as db: rows = db.execute("SELECT ticker,note FROM watchlist ORDER BY ticker").fetchall()
            for r in rows: box.insert("end", f"{r['ticker']:<8} {r['note']}")
        def add():
            raw = simpledialog.askstring("添加自选股", "输入股票代码，例如 CRSP, VKTX, MRNA", parent=win)
            if not raw: return
            tickers = {x.strip().upper().replace("$", "") for x in re.split(r"[,\s]+", raw) if x.strip()}
            with db_connect() as db:
                db.executemany("INSERT OR IGNORE INTO watchlist(ticker) VALUES(?)", [(x,) for x in tickers])
            reload_box(); self.update_stats()
        def remove():
            sel = box.curselection()
            if not sel: return
            ticker = box.get(sel[0]).split()[0]
            with db_connect() as db: db.execute("DELETE FROM watchlist WHERE ticker=?", (ticker,))
            reload_box(); self.load_news(); self.update_stats()
        controls = tk.Frame(win, bg=BG); controls.pack(fill="x", padx=20, pady=(0, 18))
        self.button(controls, "＋ 添加", add, accent=True).pack(side="left")
        self.button(controls, "移除选中", remove).pack(side="left", padx=8)
        self.button(controls, "完成", win.destroy).pack(side="right")
        reload_box()

    def show_rules(self):
        win = tk.Toplevel(self.root)
        win.title("重要性与事件分类规则")
        win.geometry("760x650")
        win.configure(bg=BG)
        win.transient(self.root)
        tk.Label(win, text="分类规则", fg=TEXT, bg=BG, font=("Segoe UI Semibold", 19)).pack(anchor="w", padx=24, pady=(20, 4))
        tk.Label(win, text="系统按标题和 RSS 摘要中的英文关键词匹配。规则用于快速分流，不代表对股价方向的预测。",
                 fg=MUTED, bg=BG, wraplength=700, justify="left").pack(anchor="w", padx=24, pady=(0, 15))
        body = tk.Text(win, bg=PANEL, fg=TEXT, relief="flat", wrap="word", padx=18, pady=14,
                       font=("Segoe UI", 10), spacing1=3, spacing3=7)
        body.pack(fill="both", expand=True, padx=20, pady=(0, 16))
        rules = """重要性等级

CRITICAL · 红色
明确的 Complete Response Letter / CRL、Clinical Hold、临床主要终点失败、因无效性终止、交易停牌。需要出现实际监管动作或失败结果，不能仅因一般讨论里提到这些词而触发。

HIGH · 橙色
明确 FDA 批准、Phase 3/关键性研究达到主要终点、明确积极的关键性研究顶线结果、签署的最终并购协议。仅提到历史批准、第三方设备采购、会议展示或一般临床阶段不会触发 HIGH。

股票发行与稀释融资 · CRITICAL
已宣布、定价、启动、签约或完成的 registered direct、public/underwritten/follow-on offering、ATM、PIPE、股票私募、含认股权证的股票发行和可转证券发行。一般债务融资、研发合作资金或公司获得补助不自动触发该规则。

MEDIUM · 黄色
实际发布的临床数据（不含纯临床前研究）、明确的 PDUFA/AdCom 日期或会议、FDA 特殊审评认定、NDA/BLA 递交/受理，以及已宣布的合作或许可协议。

NORMAL · 灰色
没有命中上述关键词的公司或行业动态。

事件类型
CRL / FDA Refusal、Clinical Hold、Clinical Failure、FDA Approval、AdCom、PDUFA / FDA Decision、NDA / BLA Filing、Clinical Data、Offering / Financing、M&A / Licensing、Designation / Review、Trading Halt、公司/行业动态。

匹配逻辑
程序将标题和摘要拼接后转小写。重要性采用保守的多条件判断，而非单个词命中：先检查明确的临床失败/监管动作和已宣布、定价、签约或完成的稀释性股票发行，再检查明确 FDA 批准、带有临床患者/试验语境的关键性结果或已签署并购协议，然后检查实际发布的临床数据与已发生的中等级催化剂。设备采购、实验室能力、生产工艺、招聘、会议露出等低信号公告会压为 NORMAL，除非同时包含明确的临床/监管/融资动作。事件类型也要求匹配明确动作和语境，历史背景中的审批词不会单独认定为新批准。来源摘要不完整时可能漏报，等级仅用于筛选，需阅读原文。"""
        body.insert("1.0", rules)
        body.configure(state="disabled")
        self.button(win, "关闭", win.destroy).pack(anchor="e", padx=22, pady=(0, 18))

    def check_critical_alerts(self, output):
        if "CRITICAL" in output or "priority=3" in output:
            try: winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception: pass
            self.status_var.set("⚠ 检测到重大事件，请查看高优先级新闻")

    def manage_feeds(self):
        win = tk.Toplevel(self.root)
        win.title("订阅源管理")
        win.geometry("850x540")
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()
        tk.Label(win, text="订阅源", fg=TEXT, bg=BG, font=("Segoe UI Semibold", 18)).pack(
            anchor="w", padx=22, pady=(18, 3))
        tk.Label(win, text="启用、添加或移除 OPML 中的 RSS 频道。", fg=MUTED, bg=BG,
                 font=("Segoe UI", 10)).pack(anchor="w", padx=22, pady=(0, 14))
        frame = tk.Frame(win, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        frame.pack(fill="both", expand=True, padx=20, pady=(0, 14))
        tree = ttk.Treeview(frame, columns=("url",), show="tree headings", height=13)
        tree.heading("#0", text="RSS 频道")
        tree.heading("url", text="订阅地址")
        tree.column("#0", width=255, stretch=False)
        tree.column("url", width=520, stretch=True)
        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        scroll.pack(side="right", fill="y", padx=(0, 8), pady=8)
        items = {}
        for idx, (name, url) in enumerate(feeds_from_opml()):
            iid = str(idx)
            tree.insert("", "end", iid=iid, text=name, values=(url,))
            items[iid] = (name, url)
        controls = tk.Frame(win, bg=BG)
        controls.pack(fill="x", padx=20, pady=(0, 17))

        def save_opml():
            try:
                ET.parse(OPML_PATH)
            except Exception as exc:
                messagebox.showerror("OPML 错误", str(exc), parent=win)
                return None
            return ET.parse(OPML_PATH)

        def add_feed():
            name = simpledialog.askstring("添加 RSS", "给订阅源起个名称", parent=win)
            if not name:
                return
            url = simpledialog.askstring("添加 RSS", "粘贴 RSS/Atom 地址", parent=win)
            if not url:
                return
            url = url.strip()
            if not url.startswith("https://") and not url.startswith("http://"):
                messagebox.showwarning("地址无效", "订阅地址需要以 http:// 或 https:// 开头。", parent=win)
                return
            doc = save_opml()
            if doc is None:
                return
            group = doc.find(".//body/outline[@text='Company releases']")
            if group is None:
                group = ET.SubElement(doc.find("body"), "outline", {"text": "Company releases"})
            ET.SubElement(group, "outline", {"type": "rss", "text": name, "xmlUrl": url})
            ET.indent(doc, space="  ")
            doc.write(OPML_PATH, encoding="utf-8", xml_declaration=True)
            iid = str(len(items))
            tree.insert("", "end", iid=iid, text=name, values=(url,))
            items[iid] = (name, url)
            self.status_var.set(f"已添加订阅源：{name}，启动自动采集后会纳入抓取")

        def remove_feed():
            sel = tree.selection()
            if not sel:
                return
            name, url = items[sel[0]]
            if not messagebox.askyesno("移除订阅", f"从 OPML 移除 {name}？\n已采集的历史新闻会保留。", parent=win):
                return
            doc = save_opml()
            if doc is None:
                return
            for node in doc.findall(".//outline[@type='rss']"):
                if node.get("xmlUrl") == url:
                    parent = next((p for p in doc.iter() if node in list(p)), None)
                    if parent is not None:
                        parent.remove(node)
                    break
            ET.indent(doc, space="  ")
            doc.write(OPML_PATH, encoding="utf-8", xml_declaration=True)
            tree.delete(sel[0])
            del items[sel[0]]
            self.load_sources()
            self.status_var.set(f"已移除订阅源：{name}，历史新闻保留")

        self.button(controls, "＋ 添加 RSS", add_feed, accent=True).pack(side="left")
        self.button(controls, "移除选中", remove_feed).pack(side="left", padx=8)
        self.button(controls, "完成", win.destroy).pack(side="right")

    def export_opml(self):
        path = filedialog.asksaveasfilename(title="导出 RSS 订阅", defaultextension=".opml",
                                            initialfile="biopharma-subscriptions.opml",
                                            filetypes=[("OPML", "*.opml"), ("XML", "*.xml")])
        if path:
            Path(path).write_bytes(OPML_PATH.read_bytes())
            self.status_var.set("OPML 订阅列表已导出")

    def open_data_dir(self):
        os.startfile(str(DATA))

    def show_log(self):
        path = DATA / "refresh.log"
        if path.exists():
            os.startfile(str(path))
        else:
            messagebox.showinfo("采集日志", "暂时还没有采集日志。")


def main():
    migrate_db()
    root = tk.Tk()
    BiopharmaReader(root)
    root.mainloop()


if __name__ == "__main__":
    main()
