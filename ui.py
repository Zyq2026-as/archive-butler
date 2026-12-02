"""归档管家 - 图形界面（Tkinter / ttk，浅色简洁风格）"""
from __future__ import annotations

import ctypes
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk, simpledialog

import psutil

from core import (archiver, scanner, settings, store, safety, updater,
                  drop_archive, cloud, compress, plugins, skills)

try:
    from PIL import Image
except Exception:  # noqa: BLE001
    Image = None

try:
    import windnd
except Exception:  # noqa: BLE001
    windnd = None

# ---------------- 配色 ----------------
BG = "#f4f5f7"
CARD = "#ffffff"
BORDER = "#e3e5e9"
TEXT = "#1f2329"
MUTED = "#6b7280"
ACCENT = "#3b6ef0"
OKG = "#16a34a"
WARN = "#d97706"
ERR = "#dc2626"
FONT = "Microsoft YaHei UI"
SPACE_CACHE_PATH = Path(settings.APP_DIR) / "空间缓存.json"


def human(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def _wheel_scroll(tree: ttk.Treeview, event) -> str:
    """滚轮上下滚；按住 Shift 时左右滚，方便查看长路径。"""
    delta = int(getattr(event, "delta", 0) or 0)
    if not delta:
        return "break"
    # 一格滚轮约 2 行，触控板小步滚动按比例走 1 行，手感更连续
    step = max(1, min(8, abs(delta) // 60))
    direction = -1 if delta > 0 else 1
    try:
        if event.state & 0x0001:
            tree.xview_scroll(direction * step, "units")
        else:
            tree.yview_scroll(direction * step, "units")
    except tk.TclError:
        pass
    return "break"


def _tree_container(parent: tk.Misc) -> tk.Frame:
    """Treeview 容器；Treeview 必须直接创建在这个容器里才能用 grid。"""
    wrap = tk.Frame(parent, bg=CARD)
    wrap.pack(fill="both", expand=True, padx=(10, 10), pady=(0, 10))
    wrap.grid_rowconfigure(0, weight=1)
    wrap.grid_columnconfigure(0, weight=1)
    return wrap


def _attach_tree_scroll(wrap: tk.Frame, tree: ttk.Treeview) -> None:
    """上下 + 左右滚动条，滚轮上下滚，Shift+滚轮左右滚。"""
    vsb = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
    hsb = ttk.Scrollbar(wrap, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vsb.grid(row=0, column=1, sticky="ns", padx=(6, 0))
    hsb.grid(row=1, column=0, sticky="ew", pady=(6, 0))
    tree.bind("<MouseWheel>", lambda e: _wheel_scroll(tree, e), add="+")
    wrap.bind("<MouseWheel>", lambda e: _wheel_scroll(tree, e), add="+")



class App:
    def __init__(self) -> None:
        # 让 Tk 主线程能更频繁地拿到 GIL，后台扫描时鼠标/按钮不粘滞。
        try:
            sys.setswitchinterval(0.002)
        except Exception:  # noqa: BLE001
            pass
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

        self.cfg = settings.load()
        self.entries: dict[str, scanner.Entry] = {}
        self.q: queue.Queue = queue.Queue()
        self._log_buffer: list[tuple[str, str]] = []
        self._log_job = None
        self.busy = False
        self._tree_sig: tuple | None = None
        # 当前任务可视化：标题、任务栏进度、可取消
        self.cancel_flag = threading.Event()
        self.job_total = 0
        self.job_done = 0
        self.job_name = ""
        self._tb = None
        self._tb_last = 0.0
        self._job_active = False
        self._scanning = False
        # 进度/任务条合并刷新，避免每处理一个文件都重绘一遍界面
        self._job_ui_job = None
        self._job_pending = None
        self._job_ui_at = 0.0
        self._resize_job = None
        self._pending_size = None
        # 空间看板：后台统计，避免启动或刷新时卡住界面
        self._space_running = False
        self._space_force_pending = False
        self._space_payload = None
        self._chart_sig = None
        self._archive_size = 0
        self._archive_files = 0
        self._archive_size_at = 0.0
        self._chart_job = None
        self._settings_win = None
        self._cloud_win = None
        self._android_win = None
        self._plugin_win = None
        self._skill_win = None

        self.root = tk.Tk()
        self.root.title("归档管家")
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        win_w = min(1180, max(980, sw - 60))
        win_h = min(680, max(600, sh - 120))
        self.root.geometry(f"{win_w}x{win_h}+{max(0, (sw - win_w) // 2)}+30")
        self.root.minsize(980, 600)
        self.root.configure(bg=BG)

        self._style()
        self._build()
        self._apply_disk_banner()
        self._fit_window()
        # 先让窗口显示出来；容量统计放后台，避免启动时和界面抢磁盘
        self.root.after(1200, self._refresh_space)
        self.root.after(100, self._drain)

    def _fit_window(self) -> None:
        """按当前 DPI 下的真实内容需求定窗口大小，避免 125%/150% 缩放时挤压错位。"""
        try:
            self.root.update_idletasks()
            # Tk 的 geometry 是逻辑像素，而 winfo_screenwidth/height 在系统 DPI 感知下
            # 仍返回物理像素。125% 缩放时若直接用 1080 当可用高度，窗口实际会变成
            # 1200 多物理像素，底部日志和边框被屏幕裁掉，看起来就是“扭曲/错位”。
            dpi_scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
            sw = self.root.winfo_screenwidth() / dpi_scale
            sh = self.root.winfo_screenheight() / dpi_scale
            req_w = max(980, self.root.winfo_reqwidth())
            req_h = max(600, self.root.winfo_reqheight())
            # 预留任务栏和窗口边框；高度不再强制取内容需求，主体会按 pack 规则收缩。
            avail_w = max(980, sw - 40)
            avail_h = max(600, sh - 56)
            win_w = int(min(req_w, avail_w))
            win_h = int(min(req_h, avail_h))
            # 允许用户继续缩放，不再把内容需求高度锁成最小尺寸。
            self.root.minsize(min(1040, win_w), min(720, win_h))
            x = max(0, int((sw - win_w) // 2))
            y = max(0, int(min(20, (sh - win_h) // 2)))
            self.root.geometry(f"{win_w}x{win_h}+{x}+{y}")
        except tk.TclError:
            pass

    # ---------------- 样式 ----------------
    def _style(self) -> None:
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=BG, foreground=TEXT, font=(FONT, 10))
        s.configure("TFrame", background=BG)
        s.configure("Card.TFrame", background=CARD, relief="flat")
        s.configure("TLabel", background=BG, foreground=TEXT, font=(FONT, 10))
        s.configure("Card.TLabel", background=CARD, foreground=TEXT)
        s.configure("Muted.TLabel", background=CARD, foreground=MUTED, font=(FONT, 9))
        s.configure("H1.TLabel", background=BG, foreground=TEXT, font=(FONT, 15, "bold"))
        s.configure("H2.TLabel", background=CARD, foreground=TEXT, font=(FONT, 11, "bold"))
        s.configure("TButton", font=(FONT, 10), padding=(12, 6), relief="flat",
                    background=CARD, foreground=TEXT, borderwidth=1)
        s.map("TButton",
              background=[("active", "#eef2ff"), ("pressed", "#e0e7ff")],
              foreground=[("disabled", MUTED)])
        s.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    borderwidth=0, padding=(14, 7))
        s.map("Accent.TButton", background=[("active", "#2f5fe0"), ("disabled", "#9db4f5")],
              foreground=[("disabled", "#f2f4ff")])
        s.configure("Treeview", background=CARD, fieldbackground=CARD,
                    foreground=TEXT, rowheight=28, borderwidth=0, font=(FONT, 10))
        s.configure("Treeview.Heading", background="#f0f2f5", foreground=TEXT,
                    font=(FONT, 10, "bold"), relief="flat", padding=(6, 6))
        s.map("Treeview", background=[("selected", "#dbe6ff")],
              foreground=[("selected", TEXT)])
        s.configure("TProgressbar", background=ACCENT, troughcolor="#e9ecf1",
                    borderwidth=0, thickness=6)
        s.configure("TCheckbutton", background=CARD, font=(FONT, 10))
        s.configure("TCombobox", font=(FONT, 10))
        s.configure("TEntry", padding=5)
        s.configure("Vertical.TScrollbar", background="#e5e7eb", troughcolor=CARD,
                    borderwidth=0, arrowsize=12)
        s.configure("Horizontal.TScrollbar", background="#e5e7eb", troughcolor=CARD,
                    borderwidth=0, arrowsize=12)

    # ---------------- 布局 ----------------
    def _build(self) -> None:
        # 顶部标题栏
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=18, pady=(14, 6))
        tk.Label(head, text="归档管家", bg=BG, fg=TEXT,
                 font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text=f"v{settings.APP_VERSION}", bg=BG, fg=MUTED,
                 font=(FONT, 9)).pack(side="left", padx=(6, 0), pady=(6, 0))
        self.lbl_tagline = tk.Label(
            head, text="把不常用的软件搬到胖盘，原地留个链接，照常能用",
            bg=BG, fg=MUTED, font=(FONT, 9))
        self.lbl_tagline.pack(side="left", padx=(12, 0), pady=(4, 0))
        self.lbl_status = tk.Label(head, text="就绪", bg=BG, fg=MUTED, font=(FONT, 9))
        self.lbl_status.pack(side="right")

        # 容量横幅：固定放在最显眼的位置，归档/还原后自动刷新
        self.banner_holder = tk.Frame(self.root, bg=BG)
        self.banner_holder.pack(fill="x", padx=18, pady=(0, 8))
        self.disk_banner = tk.Frame(self.banner_holder, bg="#eef4ff",
                                    highlightbackground="#b9cdf8", highlightthickness=1)
        disk_inner = tk.Frame(self.disk_banner, bg="#eef4ff")
        disk_inner.pack(fill="x", padx=16, pady=(8, 4))
        disk_main = tk.Frame(disk_inner, bg="#eef4ff")
        disk_main.pack(side="left")
        self.lbl_disk_title = tk.Label(
            disk_main, text="归档库硬盘 · 可用空间", bg="#eef4ff", fg="#2f5fe0",
            font=(FONT, 9, "bold"), anchor="w")
        self.lbl_disk_title.pack(anchor="w")
        self.lbl_disk_free = tk.Label(
            disk_main, text="读取中…", bg="#eef4ff", fg=ACCENT,
            font=(FONT, 22, "bold"), anchor="w")
        self.lbl_disk_free.pack(anchor="w")
        self.lbl_disk_detail = tk.Label(
            disk_main, text="", bg="#eef4ff", fg=MUTED, font=(FONT, 9), anchor="w")
        self.lbl_disk_detail.pack(anchor="w")
        disk_side = tk.Frame(disk_inner, bg="#eef4ff")
        disk_side.pack(side="right", fill="both", expand=True, padx=(24, 0))
        self.disk_side = disk_side
        self.lbl_disk_others = tk.Label(
            disk_side, text="", bg="#eef4ff", fg=TEXT, font=(FONT, 10, "bold"),
            justify="right", anchor="e", wraplength=560)
        self.lbl_disk_others.pack(anchor="e", pady=(8, 0))
        disk_side.bind(
            "<Configure>",
            lambda e: self.lbl_disk_others.configure(
                wraplength=max(180, e.width)), add="+")
        tk.Label(disk_side, text="其他硬盘可用空间", bg="#eef4ff", fg=MUTED,
                 font=(FONT, 8), anchor="e").pack(anchor="e")
        self.disk_pb = ttk.Progressbar(self.disk_banner, mode="determinate",
                                       maximum=100, value=0)
        self.disk_pb.pack(fill="x", padx=16, pady=(0, 8))

        # 工具栏
        bar = tk.Frame(self.root, bg=BG)
        bar.pack(fill="x", padx=18, pady=(0, 8))
        self.btn_scan = ttk.Button(bar, text="扫描软件", style="Accent.TButton",
                                   command=self.do_scan)
        self.btn_scan.pack(side="left")
        self.btn_archive = ttk.Button(bar, text="归档选中", command=self.do_archive)
        self.btn_archive.pack(side="left", padx=(8, 0))
        self.btn_restore = ttk.Button(bar, text="还原选中", command=self.do_restore)
        self.btn_restore.pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="导入清单", command=self.do_import).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="自检", command=self.do_health).pack(side="left", padx=(8, 0))

        bar2 = tk.Frame(self.root, bg=BG)
        bar2.pack(fill="x", padx=18, pady=(0, 8))
        ttk.Button(bar2, text="安卓设备", command=self.open_android).pack(side="left")
        ttk.Button(bar2, text="格式转换插件", command=self.open_plugin_manager).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar2, text="技能中心", command=self.open_skill_center).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar2, text="云盘中心", command=self.open_cloud).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar2, text="打开归档库", command=self.open_archive_dir).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar2, text="检查更新", command=self.do_update).pack(
            side="left", padx=(8, 0))
        ttk.Button(bar2, text="设置", command=self.open_settings).pack(
            side="left", padx=(8, 0))

        # 拖入归档区：桌面/文件夹直接拖进来
        self.drop_zone = tk.Frame(self.root, bg="#eaf1ff",
                                  highlightbackground="#b9cdf8", highlightthickness=1)
        self.drop_zone.pack(fill="x", padx=18, pady=(0, 8))
        self.drop_label = tk.Label(
            self.drop_zone,
            text="拖入归档：把文件夹、文件或桌面上的项目拖到这里\n"
                 "会先定位主程序，再弹出确认窗口选择本地/云盘、压缩和原件处理",
            bg="#eaf1ff", fg="#2f5fe0", font=(FONT, 9), justify="center",
            pady=6, cursor="hand2")
        self.drop_label.pack(fill="x")
        self.drop_label.bind("<Button-1>", lambda _e: self._pick_drop_paths())
        if windnd is not None:
            for widget in (self.root, self.drop_zone, self.drop_label):
                try:
                    windnd.hook_dropfiles(widget, self._on_drop, force_unicode=True)
                except Exception as exc:  # noqa: BLE001
                    self.log("拖拽组件初始化失败：" + str(exc), "warn")

        # 主体：左列表 + 右看板
        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=(0, 6))

        left = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        left_head = tk.Frame(left, bg=CARD)
        left_head.pack(fill="x", padx=12, pady=(10, 6))
        tk.Label(left_head, text="可归档项目", bg=CARD, fg=TEXT,
                 font=(FONT, 11, "bold")).pack(side="left")
        self.lbl_count = tk.Label(left_head, text="扫描后按推荐分排序", bg=CARD,
                                  fg=MUTED, font=(FONT, 9))
        self.lbl_count.pack(side="left", padx=(8, 0))

        cols = ("size", "files", "idle", "score", "status")
        wrap = _tree_container(left)
        self.tree = ttk.Treeview(wrap, columns=cols, show="tree headings",
                                 selectmode="extended")
        heads = {"size": ("大小", 90), "files": ("文件数", 70),
                 "idle": ("闲置", 80), "score": ("推荐分", 70), "status": ("状态", 110)}
        self.tree.heading("#0", text="名称 / 路径")
        self.tree.column("#0", width=330, minwidth=200, stretch=False, anchor="w")
        for c in cols:
            self.tree.heading(c, text=heads[c][0])
            self.tree.column(c, width=heads[c][1], anchor="center")
        self.tree.bind("<Double-1>", self._on_open_dir)
        self.tree.bind("<Button-3>", self._on_tree_menu)
        self.tree.tag_configure("hot", background="#f0f6ff")
        self.tree.tag_configure("archived", foreground=MUTED)
        _attach_tree_scroll(wrap, self.tree)
        left.bind("<MouseWheel>", lambda e: _wheel_scroll(self.tree, e), add="+")

        # 右侧看板
        right = tk.Frame(body, bg=CARD, width=330,
                         highlightbackground=BORDER, highlightthickness=1)
        right.pack(side="right", fill="y", padx=(12, 0))
        right.pack_propagate(False)
        # 左列表最后 pack：先固定右侧看板，剩余宽度全给列表，窗口拉伸时不会把看板挤出屏幕。
        left.pack(side="left", fill="both", expand=True)
        tk.Label(right, text="空间看板", bg=CARD, fg=TEXT,
                 font=(FONT, 11, "bold")).pack(anchor="w", padx=14, pady=(10, 2))
        saved_row = tk.Frame(right, bg=CARD)
        saved_row.pack(fill="x", padx=14)
        self.lbl_saved = tk.Label(saved_row, text="已归档 0 项", bg=CARD,
                                  fg=MUTED, font=(FONT, 9))
        self.lbl_saved.pack(side="left")
        tk.Label(saved_row, text="滚轮查看", bg=CARD, fg="#9aa8bd",
                 font=(FONT, 8)).pack(side="right")
        chart_wrap = tk.Frame(right, bg=CARD)
        chart_wrap.pack(fill="both", expand=True, padx=(10, 4), pady=8)
        self.chart = tk.Canvas(chart_wrap, bg=CARD, highlightthickness=0,
                               height=330, yscrollincrement=28)
        self.chart_sb = ttk.Scrollbar(chart_wrap, orient="vertical",
                                      command=self.chart.yview)
        self.chart.configure(yscrollcommand=self.chart_sb.set)
        self.chart.pack(side="left", fill="both", expand=True)
        self.chart_sb.pack(side="right", fill="y")
        self.chart.bind("<Configure>", self._schedule_chart_redraw)
        # 高度不够时看板不压缩，只显示前几块盘；滚轮往下查看其余硬盘。
        for widget in (right, chart_wrap, self.chart):
            widget.bind("<MouseWheel>", self._chart_wheel, add="+")
        self._bind_chart_wheel(right)
        self.right_panel = right

        # 底部日志与进度
        foot = tk.Frame(self.root, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        self.foot = foot
        foot.pack(side="bottom", fill="x", padx=18, pady=(0, 14), before=body)
        # 当前任务条：一眼看清“现在在干什么、做到第几项”
        trow = tk.Frame(foot, bg=CARD)
        trow.pack(fill="x", padx=12, pady=(8, 2))
        self.task_lbl = tk.Label(trow, text="当前没有任务在跑", bg=CARD, fg=MUTED,
                                 font=(FONT, 10, "bold"), anchor="w")
        self.task_lbl.pack(side="left", fill="x", expand=True)
        self.btn_cancel = ttk.Button(trow, text="停止后续项目", command=self._cancel_job)
        self.btn_cancel.pack(side="right", padx=(8, 0))
        self.btn_cancel.pack_forget()
        self.pb = ttk.Progressbar(foot, mode="determinate", maximum=100)
        self.pb.pack(fill="x", padx=12, pady=(0, 4))
        self.logbox = tk.Text(foot, height=4, bg=CARD, fg=MUTED, bd=0,
                             font=(FONT, 9), wrap="word", state="disabled")
        lwrap = tk.Frame(foot, bg=CARD)
        self.log_wrap = lwrap
        lwrap.pack(fill="x", padx=12, pady=(0, 8))
        self.logbox.pack(in_=lwrap, side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(lwrap, orient="vertical", command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=lsb.set)
        lsb.pack(side="right", fill="y")
        self.logbox.tag_configure("ok", foreground=OKG)
        self.logbox.tag_configure("warn", foreground=WARN)
        self.logbox.tag_configure("err", foreground=ERR)
        self.logbox.tag_configure("info", foreground=MUTED)
        self.logbox.bind("<MouseWheel>", self._wheel_text, add="+")
        self.root.bind("<Configure>", self._on_root_resize, add="+")

    def _on_root_resize(self, event) -> None:
        """窗口拉伸时合并布局判断，拖动过程中不每一帧都 pack/forget。"""
        if getattr(event, "widget", None) is not self.root:
            return
        self._pending_size = (int(getattr(event, "width", 0) or 0),
                              int(getattr(event, "height", 0) or 0))
        if self._resize_job is None:
            self._resize_job = self.root.after(90, self._apply_responsive_layout)

    def _apply_responsive_layout(self) -> None:
        """窄/矮窗口收起次要元素，避免标题、容量条、日志互相挤压重叠。"""
        self._resize_job = None
        if not self._pending_size:
            return
        width, height = self._pending_size
        try:
            # 窄窗口：隐藏头部副标题和右侧“其他硬盘”长行，保住标题与主容量。
            narrow = width < 1080
            shown = bool(self.lbl_tagline.winfo_manager())
            if narrow and shown:
                self.lbl_tagline.pack_forget()
            elif not narrow and not shown:
                self.lbl_tagline.pack(side="left", padx=(12, 0), pady=(4, 0))

            compact_disks = width < 1120
            side_shown = bool(self.disk_side.winfo_manager())
            if compact_disks and side_shown:
                self.disk_side.pack_forget()
            elif not compact_disks and not side_shown:
                self.disk_side.pack(side="right", fill="both", expand=True,
                                    padx=(24, 0))

            # 矮窗口：收起底部日志区，保留任务条和进度条，主体列表才有足够高度。
            hide_log = height < 650
            log_shown = bool(self.log_wrap.winfo_manager())
            if hide_log and log_shown:
                self.log_wrap.pack_forget()
            elif not hide_log and not log_shown:
                self.log_wrap.pack(fill="x", padx=12, pady=(0, 8))
            if not hide_log:
                # 720 左右的窗口把日志压到两行，避免主体列表和空间看板被挤扁。
                self.logbox.configure(height=2 if height < 760 else 4)

            # 矮窗口把拖入区收成一行，给主体列表和空间看板腾出高度。
            compact_drop = height < 760
            if compact_drop:
                self.drop_label.configure(
                    text="拖入归档：把文件夹、文件或桌面项目拖到这里（点此添加）",
                    pady=3)
            else:
                self.drop_label.configure(
                    text="拖入归档：把文件夹、文件或桌面上的项目拖到这里\n"
                         "会先定位主程序，再弹出确认窗口选择本地/云盘、压缩和原件处理",
                    pady=6)
        except tk.TclError:
            pass

    @staticmethod
    def _wheel_text(widget, event) -> str:
        delta = int(getattr(event, "delta", 0) or 0)
        if delta:
            step = max(1, min(8, abs(delta) // 60))
            widget.yview_scroll(-1 * step if delta > 0 else step, "units")
        return "break"

    def _chart_wheel(self, event) -> str:
        delta = int(getattr(event, "delta", 0) or 0)
        if delta:
            self.chart.yview_scroll(-1 if delta > 0 else 1, "units")
        return "break"

    def _bind_chart_wheel(self, widget: tk.Misc) -> None:
        for child in widget.winfo_children():
            try:
                if child is not self.chart_sb:
                    child.bind("<MouseWheel>", self._chart_wheel, add="+")
            except tk.TclError:
                pass
            self._bind_chart_wheel(child)

    # ---------------- 当前任务可视化 ----------------
    def _taskbar(self, state: str = "normal", value: int = 0, total: int = 0) -> None:
        """在 Windows 任务栏图标上显示/结束进度，最小化也能看到。"""
        try:
            # COM 调用不便宜；进度更新最多 8 次/秒，避免刷爆任务栏拖慢界面
            now = time.monotonic()
            if state == "normal" and now - self._tb_last < 0.12:
                return
            self._tb_last = now
            if self._tb is None:
                class GUID(ctypes.Structure):
                    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]

                def g(s):
                    d = GUID()
                    parts = s.strip("{}").split("-")
                    d.Data1 = int(parts[0], 16)
                    d.Data2 = int(parts[1], 16)
                    d.Data3 = int(parts[2], 16)
                    tail = parts[3] + parts[4]
                    for i in range(8):
                        d.Data4[i] = int(tail[i * 2:i * 2 + 2], 16)
                    return d

                clsid = g("{56FDF344-FD6D-11D0-958A-006097C9A090}")
                iid = g("{EA1AFB91-9E28-4B86-90E9-9E9F8A5EEA84}")
                ptr = ctypes.c_void_p()
                ctypes.windll.ole32.CoInitialize(None)
                hr = ctypes.windll.ole32.CoCreateInstance(ctypes.byref(clsid), None, 1,
                                                          ctypes.byref(iid), ctypes.byref(ptr))
                if hr != 0 or not ptr:
                    raise RuntimeError("taskbar unavailable")
                self._tb = ptr

            hwnd = int(self.root.frame(), 16) if isinstance(self.root.frame(), str) else self.root.winfo_id()
            hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2) or self.root.winfo_id()

            # ITaskbarList3 虚表：3 HrInit / 4 SetActiveWindow / 5 SetProgressValue / 6 SetProgressState
            vtbl = ctypes.cast(self._tb, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
            hr_init = ctypes.WINFUNCTYPE(ctypes.c_long)(vtbl[3])
            hr_init(self._tb)
            set_val = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_ulonglong,
                                         ctypes.c_ulonglong)(vtbl[5])
            set_state = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_int)(vtbl[6])
            if state == "stop":
                set_state(self._tb, 0)  # TBPF_NOPROGRESS
            elif state == "pause":
                set_state(self._tb, 8)  # TBPF_PAUSED
            elif state == "error":
                set_state(self._tb, 4)  # TBPF_ERROR
            else:
                set_state(self._tb, 2)  # TBPF_NORMAL
                set_val(self._tb, max(1, total), max(0, value))
        except Exception:
            self._tb = None

    def _job_start(self, name: str, total: int) -> None:
        self.job_name, self.job_total, self.job_done = name, max(1, total), 0
        self._job_active = True
        self._job_pending = None
        self._job_ui_at = 0.0
        if self._job_ui_job is not None:
            try:
                self.root.after_cancel(self._job_ui_job)
            except tk.TclError:
                pass
            self._job_ui_job = None
        self.cancel_flag.clear()
        self.pb.configure(maximum=self.job_total, value=0)
        self.task_lbl.configure(text=f"{name}：准备中（共 {total} 项）", fg=ACCENT)
        self.root.title(f"归档管家 — {name} 0/{total}")
        self.btn_cancel.pack(side="right", padx=(8, 0))
        # 强制把窗口带到前台，避免“在后台偷偷跑”
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except tk.TclError:
            pass
        self._taskbar("normal", 0, total)

    def _job_step(self, done: int, total: int, label: str, phase: str = "") -> None:
        # 高频进度只记状态，合并到下一次 80ms 刷新；处理几千个文件时不再逐条重绘。
        self.job_done, self.job_total = done, max(1, total)
        self._job_pending = (done, max(1, total), label, phase)
        if self._job_ui_job is None:
            self._job_ui_job = self.root.after(80, self._flush_job_ui)

    def _flush_job_ui(self) -> None:
        self._job_ui_job = None
        item = self._job_pending
        self._job_pending = None
        if not item or not self._job_active:
            return
        done, total, label, phase = item
        tail = f" · {phase}" if phase else ""
        self.task_lbl.configure(text=f"{self.job_name}：{done}/{total} {label}{tail}", fg=ACCENT)
        self.pb.configure(maximum=total, value=done)
        now = time.monotonic()
        # 标题栏和任务栏进度每秒最多更新两次，COM/窗口标题调用不再抢 UI。
        if now - self._job_ui_at >= 0.5:
            self._job_ui_at = now
            pct = int(done / total * 100) if total else 0
            self.root.title(f"归档管家 — {self.job_name} {done}/{total}（{pct}%）")
            self._taskbar("normal", done, total)

    def _job_end(self, text: str, ok: bool = True) -> None:
        self._job_active = False
        self._job_pending = None
        if self._job_ui_job is not None:
            try:
                self.root.after_cancel(self._job_ui_job)
            except tk.TclError:
                pass
            self._job_ui_job = None
        self.task_lbl.configure(text=text, fg=OKG if ok else WARN)
        self.root.title("归档管家")
        self.btn_cancel.pack_forget()
        self.cancel_flag.clear()
        self._taskbar("stop")
        self.pb.configure(value=0)
        try:
            self.root.bell()
            hwnd = ctypes.windll.user32.GetAncestor(self.root.winfo_id(), 2) or self.root.winfo_id()
            ctypes.windll.user32.FlashWindow(hwnd, True)
        except Exception:
            pass

    def _cancel_job(self) -> None:
        self.cancel_flag.set()
        self.task_lbl.configure(text=f"{self.job_name}：正在停止，等当前这一项做完就不再继续", fg=WARN)
        self._taskbar("pause", self.job_done, self.job_total)
        self.log("已请求停止：当前项完成后，后面的项目不再开始", "warn")

    # ---------------- 日志 / 队列 ----------------
    def log(self, msg: str, kind: str = "") -> None:
        """日志先入缓冲，合并成一次 Text 插入，避免高频回调拖慢界面。"""
        self._log_buffer.append((msg, kind or "info"))
        if self._log_job is None:
            try:
                self._log_job = self.root.after(50, self._flush_logs)
            except tk.TclError:
                self._log_buffer.clear()

    def _flush_logs(self) -> None:
        self._log_job = None
        if not self._log_buffer:
            return
        batch = self._log_buffer
        self._log_buffer = []
        ts = time.strftime("%H:%M:%S")
        lines = "".join(f"[{ts}] {m}\n" for m, _ in batch)
        self.logbox.configure(state="normal")
        # 日志过长时只保留最近 900 行，避免长期运行越写越卡。
        try:
            if int(self.logbox.index("end-1c").split(".")[0]) > 900:
                self.logbox.delete("1.0", "101.0")
        except (tk.TclError, ValueError):
            pass
        # Tk Text 的 tag 只能整段插入；按批次里最常见的类型着色即可
        kind = max((k for _, k in batch), key=lambda x: sum(1 for _, k in batch if k == x))
        self.logbox.insert("end", lines, kind)
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def _drain(self) -> None:
        # 一次最多处理 80 条消息；高频日志合并刷新，任务密集时也不把界面卡住
        left = False
        for _ in range(80):
            try:
                item = self.q.get_nowait()
            except queue.Empty:
                break
            kind = item[0]
            if kind == "log":
                self.log(item[1], item[2] if len(item) > 2 else "")
            elif kind == "progress":
                self._scanning = True
                _, done, total, label = item
                if total:
                    self.pb["maximum"] = total
                    self.pb["value"] = done
                self.lbl_status.configure(text=f"扫描中 {done}/{total} · {label}")
                self.task_lbl.configure(text=f"扫描中：{done}/{total} {label}", fg=ACCENT)
                self.root.title(f"归档管家 — 扫描 {done}/{total}")
            elif kind == "jobstart":
                _, total, name = item
                self._job_start(name, total)
            elif kind == "job":
                _, done, total, label, phase = (list(item) + [""])[:5]
                self._job_step(done, total, label, phase)
            elif kind == "jobend":
                _, text, ok = (list(item) + [True])[:3]
                self._job_end(text, bool(ok))
            elif kind == "entries":
                self._fill_tree(item[1])
            elif kind == "import_rows":
                rows = item[1]
                for e in rows:
                    self.entries[e.path] = e
                if rows:
                    self._fill_tree(list(self.entries.values()))
                self.log(f"从清单导入 {len(rows)} 项", "ok" if rows else "warn")
            elif kind == "drop":
                self._handle_drop(item[1])
            elif kind == "busy":
                self._set_busy(item[1])
            elif kind == "space":
                self._refresh_space()
            elif kind == "space_force":
                self._refresh_space(force=True)
            elif kind == "space_data":
                _, parts, total, cnt, recs = (list(item) + [None])[:5]
                if parts is not None:
                    self._draw_space(parts, total or 0, cnt or 0, recs or 0)
            elif kind == "space_done":
                self._space_running = False
                if self._space_force_pending:
                    self._space_force_pending = False
                    self.root.after(50, lambda: self._refresh_space(force=True))
            elif kind == "rescan":
                self.root.after(200, self.do_scan)
            elif kind == "info":
                self.lbl_status.configure(text=item[1])
        if not self.q.empty():
            left = True
        self.root.after(20 if left else 100, self._drain)

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for b in (self.btn_scan, self.btn_archive, self.btn_restore):
            b.configure(state=state)
        if busy:
            self.task_lbl.configure(fg=ACCENT)
        if not busy:
            self.pb["value"] = 0
            self.btn_cancel.pack_forget()
            if self._scanning and not self._job_active:
                # 扫描结束，把标题和任务条恢复成待机状态
                self._scanning = False
                self.root.title("归档管家")
                self.task_lbl.configure(text="当前没有任务在跑", fg=MUTED)

    # ---------------- 列表 ----------------
    def _fill_tree(self, entries: list) -> None:
        self.entries = {}
        rows = []
        for e in entries:
            linked = archiver.is_linked(e.path)
            protected = safety.protected_reason(e.path, self.cfg)
            if protected:
                e.status = "受保护"
            elif linked:
                e.status = "已归档"
            elif e.note:
                e.status = e.note
            else:
                e.status = "未归档"
            iid = e.path
            self.entries[iid] = e
            tags = ()
            if linked or protected:
                tags = ("archived",)
            elif e.score >= 70:
                tags = ("hot",)
            rows.append((iid, e.name, tags, (human(e.size_bytes), e.file_count,
                                             f"{e.idle_days:.0f} 天", f"{e.score:.0f}",
                                             e.status)))
        self.lbl_count.configure(text=f"共 {len(self.entries)} 项")
        sig = tuple((r[0], r[1], r[3]) for r in rows)
        # 扫描结果没变化时不重建列表，保留当前选中行，减少闪烁。
        if self._tree_sig == sig and len(self.tree.get_children()) == len(rows):
            return
        self._tree_sig = sig
        old_sel = tuple(self.tree.selection())
        self._fill_gen = getattr(self, "_fill_gen", 0) + 1
        gen = self._fill_gen
        self.tree.delete(*self.tree.get_children())
        # 分批插入，列表很长时也不会一次性卡住界面
        self._insert_rows(rows, 0, old_sel, gen)

    def _insert_rows(self, rows: list, start: int, old_sel: tuple, gen: int) -> None:
        if gen != getattr(self, "_fill_gen", 0):
            return
        chunk = rows[start:start + 160]
        for iid, name, tags, values in chunk:
            try:
                self.tree.insert("", "end", iid=iid, text=name, tags=tags, values=values)
            except tk.TclError:
                self.tree.insert("", "end", text=name, tags=tags, values=values)
        nxt = start + len(chunk)
        if nxt < len(rows):
            self.root.after_idle(lambda: self._insert_rows(rows, nxt, old_sel, gen))
            return
        # 重建后恢复原来选中的行，扫描刷新不再把用户的选择弄丢
        valid = [p for p in old_sel if self.tree.exists(p)]
        if valid:
            self.tree.selection_set(valid)
            try:
                self.tree.see(valid[0])
            except tk.TclError:
                pass

    def _selected(self) -> list[str]:
        return list(self.tree.selection())

    def _on_open_dir(self, _event) -> None:
        sel = self._selected()
        if sel:
            try:
                os.startfile(sel[0])
            except Exception as exc:  # noqa: BLE001
                self.log(f"打开失败：{exc}", "err")

    # ---------------- 右键菜单：原始地址 / 解压 / 格式转换 ----------------
    ARCHIVE_EXTS = (".7z", ".zip", ".rar", ".tar", ".gz", ".bz2", ".xz",
                    ".cab", ".iso", ".001")

    def _record_of(self, path: str):
        try:
            return store.get_record(path)
        except Exception:  # noqa: BLE001
            return None

    def _target_of(self, path: str) -> str:
        rec = self._record_of(path)
        if rec is not None:
            try:
                t = str(rec["target"] or "")
                if t:
                    return t
            except Exception:  # noqa: BLE001
                pass
        try:
            if archiver.is_linked(path):
                return archiver.link_target(path)
        except Exception:  # noqa: BLE001
            pass
        return ""

    def _on_tree_menu(self, event) -> None:
        row = self.tree.identify_row(event.y)
        if not row:
            return
        if row not in self.tree.selection():
            try:
                self.tree.selection_set(row)
            except tk.TclError:
                pass
        path = row
        target = self._target_of(path)
        def _is_arc(p: str) -> bool:
            return bool(p) and os.path.splitext(p)[1].lower() in self.ARCHIVE_EXTS
        archive_file = target if _is_arc(target) else (path if _is_arc(path) else "")

        menu = tk.Menu(self.root, tearoff=0, font=(FONT, 10))
        menu.add_command(label="查看原始地址", command=lambda: self._show_origin(path))
        menu.add_command(label="打开原位置",
                         command=lambda: self._open_path(path))
        if target:
            menu.add_command(label="打开归档库中的副本",
                             command=lambda: self._open_path(target))
        if archive_file:
            menu.add_command(label="解压到…", command=lambda: self._extract_target(archive_file))
        menu.add_separator()

        conv = tk.Menu(menu, tearoff=0, font=(FONT, 10))
        has_item = False
        # 内置图片转换（Pillow），不依赖外部软件
        if Image is not None and os.path.splitext(path)[1].lower() in (
                ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff", ".gif"):
            for ext in (".png", ".jpg", ".webp", ".bmp", ".tiff"):
                conv.add_command(label=f"图片转 {ext.upper().lstrip('.')}（内置）",
                                 command=lambda e=ext: self._convert_image(path, e))
                has_item = True
        # 外部插件：按扩展名匹配
        for p in plugins.load_all():
            if not p.get("enabled") or not plugins.matches(p, path):
                continue
            if not Path(p["exe"]).is_file():
                continue
            has_item = True
            if p.get("kind") == "gui":
                conv.add_command(label=f"用 {p['name']} 打开/另存",
                                 command=lambda pl=p: self._plugin_launch(pl, path))
            else:
                fmts = p.get("formats") or []
                if not fmts:
                    conv.add_command(label=f"用 {p['name']}",
                                     command=lambda pl=p: self._plugin_convert(pl, path))
                    continue
                sub = tk.Menu(conv, tearoff=0, font=(FONT, 10))
                for fmt in fmts:
                    sub.add_command(label=fmt.upper().lstrip("."),
                                    command=lambda pl=p, f=fmt: self._plugin_convert(pl, path, f))
                conv.add_cascade(label=p["name"], menu=sub)
        if not has_item:
            conv.add_command(label="（暂无可用插件，右键选「插件管理」添加）", state="disabled")
        menu.add_cascade(label="格式转换 / 解压", menu=conv)
        menu.add_separator()
        menu.add_command(label="还原选中", command=self.do_restore)
        menu.add_command(label="插件管理…", command=self.open_plugin_manager)
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_path(self, path: str) -> None:
        if not os.path.exists(path):
            messagebox.showwarning("打不开", f"路径不存在：\n{path}")
            return
        try:
            os.startfile(path)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc))

    def _show_origin(self, path: str) -> None:
        rec = self._record_of(path)
        lines = [f"列表中的路径（归档前的位置）：\n{path}"]
        if rec is not None:
            try:
                lines.append(f"\n归档库副本：\n{rec['target']}")
                lines.append(f"\n方式：{rec['mode']}    状态：{rec['status']}")
                lines.append(f"大小：{human(rec['size_bytes'] or 0)}")
                lines.append(f"归档时间：{rec['archived_at']}")
            except Exception:  # noqa: BLE001
                pass
        else:
            lines.append("\n这条还没有归档记录，当前就是原始位置。")
        try:
            if archiver.is_linked(path):
                lines.append(f"\n原位置当前指向（链接目标）：\n{archiver.link_target(path)}")
        except Exception:  # noqa: BLE001
            pass
        lines.append(f"\n现在是否存在：{'是' if os.path.exists(path) else '否'}")

        win = tk.Toplevel(self.root)
        win.title("原始地址 · 归档管家")
        win.transient(self.root)
        win.geometry("640x360")
        win.configure(bg=BG)
        box = tk.Text(win, wrap="word", font=(FONT, 10), bd=0, bg=CARD, fg=TEXT)
        box.pack(fill="both", expand=True, padx=14, pady=(14, 8))
        box.insert("1.0", "\n".join(lines))
        box.configure(state="disabled")
        row = tk.Frame(win, bg=BG)
        row.pack(fill="x", padx=14, pady=(0, 12))
        ttk.Button(row, text="打开原位置", command=lambda: self._open_path(path)).pack(side="left")
        tgt = ""
        if rec is not None:
            try:
                tgt = str(rec["target"] or "")
            except Exception:  # noqa: BLE001
                tgt = ""
        if tgt:
            ttk.Button(row, text="打开归档副本",
                       command=lambda: self._open_path(tgt)).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="复制原始地址",
                   command=lambda: self._copy_text(path)).pack(side="left", padx=(8, 0))
        ttk.Button(row, text="关闭", command=win.destroy).pack(side="right")

    def _copy_text(self, text: str) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.log("原始地址已复制到剪贴板", "ok")
        except tk.TclError:
            pass

    def _extract_target(self, target: str) -> None:
        if not os.path.isfile(target):
            messagebox.showwarning("无法解压", f"归档副本不存在或是目录：\n{target}")
            return
        out = filedialog.askdirectory(title="解压到哪个目录",
                                      initialdir=str(Path(target).parent))
        if not out:
            return
        self.log(f"开始解压：{target} → {out}", "info")

        def work():
            ok, msg = compress.extract(target, out)
            if ok:
                self.q.put(("log", f"解压完成：{out}", "ok"))
                try:
                    os.startfile(out)
                except Exception:  # noqa: BLE001
                    pass
            else:
                self.q.put(("log", f"解压失败：{msg}", "err"))

        threading.Thread(target=work, daemon=True).start()

    def _convert_image(self, path: str, ext: str) -> None:
        if Image is None:
            messagebox.showerror("缺少组件", "当前环境没有 Pillow，无法内置转换图片。")
            return
        out = filedialog.askdirectory(title=f"转成 {ext} 后放到哪个目录",
                                      initialdir=str(Path(path).parent))
        if not out:
            return
        out_path = self._unique_out(out, Path(path).stem, ext)
        self.log(f"图片转换：{path} → {out_path}", "info")

        def work():
            try:
                with Image.open(path) as im:
                    if ext.lower() in (".jpg", ".bmp"):
                        if im.mode in ("RGBA", "LA", "P"):
                            im = im.convert("RGBA")
                            bg = Image.new("RGB", im.size, (255, 255, 255))
                            bg.paste(im, mask=im.split()[-1])
                            im = bg
                        else:
                            im = im.convert("RGB")
                    im.save(out_path)
                self.q.put(("log", f"转换完成：{out_path}", "ok"))
                try:
                    os.startfile(out)
                except Exception:  # noqa: BLE001
                    pass
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", f"图片转换失败：{exc}", "err"))

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _unique_out(folder: str, stem: str, ext: str) -> str:
        base = os.path.join(folder, stem + ext)
        if not os.path.exists(base):
            return base
        i = 1
        while True:
            p = os.path.join(folder, f"{stem}_{i}{ext}")
            if not os.path.exists(p):
                return p
            i += 1

    @staticmethod
    def _unique_dir(folder: str, name: str) -> str:
        base = os.path.join(folder, name)
        if not os.path.exists(base):
            os.makedirs(base, exist_ok=True)
            return base
        i = 1
        while True:
            p = os.path.join(folder, f"{name}_{i}")
            if not os.path.exists(p):
                os.makedirs(p, exist_ok=True)
                return p
            i += 1

    def _plugin_launch(self, plugin: dict, path: str) -> None:
        r = plugins.launch_gui(plugin, path)
        self.log(r["msg"], "ok" if r["ok"] else "err")

    def _plugin_convert(self, plugin: dict, path: str, fmt: str = "") -> None:
        if plugin.get("kind") != "cli":
            self._plugin_launch(plugin, path)
            return
        fmts = plugin.get("formats") or [".mp4"]
        if fmt:
            self._run_plugin_convert(plugin, path, fmt, str(Path(path).parent))
            return
        # 让用户选目标格式和输出目录
        win = tk.Toplevel(self.root)
        win.title(f"{plugin['name']} · 归档管家")
        win.transient(self.root)
        win.geometry("560x240")
        win.configure(bg=BG)
        tk.Label(win, text=f"用「{plugin['name']}」转换：", bg=BG, fg=TEXT,
                 font=(FONT, 10, "bold")).pack(anchor="w", padx=16, pady=(16, 4))
        tk.Label(win, text=path, bg=BG, fg=MUTED, font=(FONT, 9),
                 wraplength=520, anchor="w").pack(fill="x", padx=16)
        row1 = tk.Frame(win, bg=BG)
        row1.pack(fill="x", padx=16, pady=(10, 0))
        tk.Label(row1, text="目标格式", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left")
        v_fmt = tk.StringVar(value=fmts[0])
        ttk.Combobox(row1, textvariable=v_fmt, values=fmts, state="readonly",
                     width=10).pack(side="left", padx=(8, 0))
        row2 = tk.Frame(win, bg=BG)
        row2.pack(fill="x", padx=16, pady=(10, 0))
        tk.Label(row2, text="输出目录", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left")
        v_out = tk.StringVar(value=str(Path(path).parent))
        ttk.Entry(row2, textvariable=v_out).pack(side="left", fill="x", expand=True, padx=(8, 0))
        ttk.Button(row2, text="选择", command=lambda: v_out.set(
            filedialog.askdirectory(initialdir=v_out.get()) or v_out.get())).pack(side="left", padx=(6, 0))

        def start():
            outdir = v_out.get().strip()
            if not outdir or not os.path.isdir(outdir):
                messagebox.showerror("目录无效", "输出目录不存在")
                return
            win.destroy()
            self._run_plugin_convert(plugin, path, v_fmt.get(), outdir)

        tk.Label(win, text=plugin.get("note", ""), bg=BG, fg=MUTED, font=(FONT, 8),
                 wraplength=520, anchor="w").pack(fill="x", padx=16, pady=(10, 0))
        ttk.Button(win, text="开始转换", style="Accent.TButton",
                   command=start).pack(anchor="e", padx=16, pady=10)

    def _run_plugin_convert(self, plugin: dict, path: str, fmt: str, outdir: str) -> None:
        if plugin.get("unique_outdir"):
            # 有些工具（如 Filee）只能指定输出目录，且会用原文件名；
            # 给它单独建一个子目录，避免覆盖已有文件，也保证输出路径可预期。
            run_dir = self._unique_dir(outdir, f"{Path(path).stem}_转换")
            out_path = os.path.join(run_dir, Path(path).stem + fmt)
        else:
            run_dir = outdir
            out_path = self._unique_out(outdir, Path(path).stem, fmt)
        self.log(f"开始转换：{path} → {out_path}（{plugin['name']}）", "info")

        def work():
            r = plugins.run_cli(plugin, path, out_path, run_dir)
            if r.get("ok"):
                self.q.put(("log", f"转换完成：{out_path}", "ok"))
                try:
                    os.startfile(run_dir)
                except Exception:  # noqa: BLE001
                    pass
            else:
                self.q.put(("log", f"转换失败（{plugin['name']}）：{r.get('msg', '')}", "err"))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 插件管理 ----------------
    def add_plugin_dialog(self, parent=None) -> dict | None:
        """选一个 exe 登记成「打开软件」插件；主界面/设置/插件管理器共用。"""
        exe = filedialog.askopenfilename(
            title="选择要接入的软件", parent=parent or self.root,
            filetypes=[("程序", "*.exe"), ("所有文件", "*.*")])
        if not exe:
            return None
        name = simpledialog.askstring(
            "插件名称", "给这个插件起个名字：", initialvalue=Path(exe).stem,
            parent=parent or self.root)
        if not name or not name.strip():
            return None
        p = plugins.create_gui_plugin(exe, name.strip())
        self.log(f"已添加插件：{name.strip()}", "ok")
        return p

    def open_plugin_manager(self) -> None:
        if self._plugin_win is not None and self._plugin_win.winfo_exists():
            self._plugin_win.deiconify()
            self._plugin_win.lift()
            self._plugin_win.focus_force()
            return
        win = tk.Toplevel(self.root)
        self._plugin_win = win
        win.title("插件管理 · 归档管家")
        win.transient(self.root)
        win.geometry("860x520")
        win.configure(bg=BG)
        tk.Label(win, text="插件目录里的每个 .json 就是一个插件，右键列表里的文件即可用它们转换格式",
                 bg=BG, fg=TEXT, font=(FONT, 10, "bold")).pack(anchor="w", padx=14, pady=(12, 2))
        tk.Label(win, text=str(plugins.plugin_dir()), bg=BG, fg=MUTED,
                 font=(FONT, 8)).pack(anchor="w", padx=14)

        cols = ("kind", "status", "exts", "exe")
        wrap = tk.Frame(win, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=14, pady=10)
        wrap.grid_rowconfigure(0, weight=1)
        wrap.grid_columnconfigure(0, weight=1)
        tv = ttk.Treeview(wrap, columns=cols, show="tree headings", selectmode="browse")
        tv.heading("#0", text="插件")
        tv.column("#0", width=190)
        for c, (t, w) in {"kind": ("类型", 110), "status": ("状态", 90),
                          "exts": ("适用扩展名", 180), "exe": ("程序", 220)}.items():
            tv.heading(c, text=t)
            tv.column(c, width=w, anchor="w")
        vsb = ttk.Scrollbar(wrap, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=vsb.set)
        tv.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb = ttk.Scrollbar(wrap, orient="horizontal", command=tv.xview)
        tv.configure(xscrollcommand=hsb.set)
        hsb.grid(row=1, column=0, sticky="ew")
        tv.bind("<MouseWheel>", lambda e: _wheel_scroll(tv, e), add="+")
        items: dict[str, dict] = {}

        def refresh():
            tv.delete(*tv.get_children())
            items.clear()
            for p in plugins.load_all():
                status = ("已启用" if p["enabled"] else "已停用")
                if not Path(p["exe"]).is_file():
                    status += " / 程序缺失"
                iid = p["id"]
                items[iid] = p
                tv.insert("", "end", iid=iid, text=p["name"],
                          values=("命令行" if p["kind"] == "cli" else "打开软件",
                                  status, " ".join(p["extensions"])[:120], p["exe"]))

        def current() -> dict | None:
            sel = tv.selection()
            return items.get(sel[0]) if sel else None

        def toggle():
            p = current()
            if not p:
                return
            p["enabled"] = not p["enabled"]
            plugins.save(p)
            refresh()

        def add():
            if self.add_plugin_dialog(parent=win):
                refresh()

        def delete():
            p = current()
            if not p:
                return
            if not messagebox.askyesno("删除插件", f"从插件目录删除「{p['name']}」的配置文件？",
                                       parent=win):
                return
            try:
                Path(p["_file"]).unlink(missing_ok=True)
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("删除失败", str(exc), parent=win)
            refresh()

        def open_cfg():
            p = current()
            if p:
                try:
                    os.startfile(p["_file"])
                except Exception as exc:  # noqa: BLE001
                    messagebox.showerror("打开失败", str(exc), parent=win)

        def new_template():
            name = simpledialog.askstring("新建命令行插件", "插件名称：",
                                          initialvalue="我的格式转换", parent=win)
            if not name:
                return
            slug = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-") or "plugin"
            base = slug
            i = 1
            f = plugins.plugin_dir() / f"{slug}.json"
            while f.exists():
                slug = f"{base}-{i}"
                f = plugins.plugin_dir() / f"{slug}.json"
                i += 1
            tpl = {
                "id": slug, "name": name, "kind": "cli", "enabled": False,
                "exe": "这里填转换软件的可执行文件完整路径",
                "args": ["{input}", "{output}"],
                "formats": [".mp4"], "extensions": ["*"], "timeout": 3600,
                "note": "命令行插件：{input} 输入文件，{output} 输出文件",
            }
            f.write_text(__import__("json").dumps(tpl, ensure_ascii=False, indent=2),
                         encoding="utf-8")
            refresh()
            try:
                os.startfile(f)
            except Exception:  # noqa: BLE001
                pass

        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=14, pady=(0, 12))
        ttk.Button(bar, text="刷新", command=refresh).pack(side="left")
        ttk.Button(bar, text="添加软件…", command=add).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="新建模板", command=new_template).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="启用/停用", command=toggle).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="编辑配置", command=open_cfg).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="删除", command=delete).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="打开插件目录",
                   command=lambda: os.startfile(plugins.plugin_dir())).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="关闭", command=win.destroy).pack(side="right")
        tv.bind("<Double-1>", lambda _e: open_cfg())
        refresh()

    # ---------------- 技能中心 ----------------
    def open_skill_center(self) -> None:
        if self._skill_win is not None and self._skill_win.winfo_exists():
            self._skill_win.deiconify()
            self._skill_win.lift()
            self._skill_win.focus_force()
            return
        self._skill_win = SkillCenterWindow(self.root, self.cfg,
                                            on_saved=lambda: self.log(
                                                "技能设置已保存", "ok"))

    # ---------------- 空间看板 ----------------
    def _apply_disk_banner(self) -> None:
        """按设置显示/隐藏顶部容量横幅，不改变其他控件。"""
        if not hasattr(self, "disk_banner"):
            return
        if self.cfg.get("show_disk_banner", True):
            if not self.disk_banner.winfo_manager():
                self.disk_banner.pack(fill="x")
        else:
            self.disk_banner.pack_forget()

    def _update_disk_banner(self, parts) -> None:
        """把归档库所在硬盘的容量放到顶部横幅；其他硬盘只显示可用空间。"""
        if not self.cfg.get("show_disk_banner", True):
            return
        try:
            root = settings.archive_root(self.cfg)
            archive_drive = os.path.splitdrive(str(root))[0].upper()
        except Exception:  # noqa: BLE001
            return
        main = next(((name, u) for name, u in parts
                     if name.upper() == archive_drive), None)
        if main is None:
            try:
                u = psutil.disk_usage(os.path.abspath(str(root)))
                main = (archive_drive or "归档库", u)
            except Exception:  # noqa: BLE001
                return
        name, u = main
        pct = (u.used / u.total * 100) if u.total else 0
        drive_name = name.rstrip(":\\") or "归档库"
        self.lbl_disk_title.configure(text=f"{drive_name} 盘 · 归档库可用空间")
        self.lbl_disk_free.configure(
            text=f"可用 {human(u.free)}", fg=ERR if pct >= 90 else ACCENT)
        self.lbl_disk_detail.configure(
            text=f"总共 {human(u.total)} · 已用 {human(u.used)}（{pct:.1f}%）",
            fg=ERR if pct >= 90 else MUTED)
        self.disk_pb["value"] = max(0, min(pct, 100))
        others = [f"{n}  {human(x.free)}"
                  for n, x in parts if n.upper() != archive_drive]
        self.lbl_disk_others.configure(text="    ".join(others) if others else "无其他硬盘")

    def _load_space_cache(self, root: str) -> dict:
        try:
            if not SPACE_CACHE_PATH.is_file():
                return {}
            doc = json.loads(SPACE_CACHE_PATH.read_text(encoding="utf-8"))
            if os.path.normcase(str(doc.get("root") or "")) != \
                    os.path.normcase(os.path.normpath(root)):
                return {}
            return doc
        except Exception:  # noqa: BLE001
            return {}

    @staticmethod
    def _save_space_cache(root: str, total: int, count: int, dirs: dict) -> None:
        try:
            SPACE_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            doc = {
                "root": os.path.normpath(root),
                "total_size": int(total),
                "file_count": int(count),
                "updated": time.time(),
                "dirs": dirs,
            }
            tmp = SPACE_CACHE_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")),
                           encoding="utf-8")
            os.replace(tmp, SPACE_CACHE_PATH)
        except Exception:  # noqa: BLE001
            pass

    def _scan_archive_size(self, root: Path) -> tuple[int, int]:
        """按顶层目录缓存统计；未变化的目录直接复用，避免每次全量走 H 盘。"""
        root_s = str(root)
        cache = self._load_space_cache(root_s)
        old_dirs = cache.get("dirs") if isinstance(cache.get("dirs"), dict) else {}
        dirs: dict[str, dict] = {}
        total = 0
        count = 0
        try:
            with os.scandir(root) as it:
                for e in it:
                    try:
                        if e.is_file(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            total += st.st_size
                            count += 1
                        elif e.is_dir(follow_symlinks=False):
                            st = e.stat(follow_symlinks=False)
                            prev = old_dirs.get(e.name)
                            if (isinstance(prev, dict)
                                    and int(prev.get("mtime_ns", -1)) == st.st_mtime_ns):
                                size = int(prev.get("size", 0))
                                cnt = int(prev.get("count", 0))
                            else:
                                size, cnt, _ = scanner.dir_stats(e.path)
                            dirs[e.name] = {
                                "size": int(size), "count": int(cnt),
                                "mtime_ns": int(st.st_mtime_ns),
                            }
                            total += size
                            count += cnt
                    except OSError:
                        continue
        except OSError:
            pass
        self._save_space_cache(root_s, total, count, dirs)
        return total, count

    def _refresh_space(self, force: bool = False) -> None:
        """在后台统计硬盘与归档库占用，统计完再回主线程画图，界面不会卡。"""
        if self._space_running:
            if force:
                self._space_force_pending = True
            return
        self._space_running = True
        self._space_force_pending = False

        def work():
            try:
                parts = []
                try:
                    for part in psutil.disk_partitions(all=False):
                        try:
                            u = psutil.disk_usage(part.mountpoint)
                        except Exception:  # noqa: BLE001
                            continue
                        if u.total <= 0:
                            continue
                        parts.append((part.device.rstrip("\\"), u))
                except Exception:  # noqa: BLE001
                    pass

                # 启动时优先读上次缓存，几秒内不重走 6 万多个文件；
                # 归档/还原等会改变归档库的操作走 force，立即重算。
                total = 0
                cnt = 0
                try:
                    root = settings.archive_root(self.cfg)
                    if root.exists():
                        cache = self._load_space_cache(str(root))
                        age = time.time() - float(cache.get("updated") or 0)
                        if not force and cache and 0 <= age < 6 * 3600:
                            total = int(cache.get("total_size") or 0)
                            cnt = int(cache.get("file_count") or 0)
                        else:
                            total, cnt = self._scan_archive_size(root)
                except Exception:  # noqa: BLE001
                    pass
                self._archive_size = total
                self._archive_files = cnt
                self._archive_size_at = time.time()

                try:
                    recs = len(store.list_records("已归档"))
                except Exception:  # noqa: BLE001
                    recs = 0

                self.q.put(("space_data", parts, self._archive_size,
                            self._archive_files, recs))
            finally:
                self.q.put(("space_done",))

        threading.Thread(target=work, daemon=True).start()

    def _draw_space(self, parts, archive_size: int, archive_files: int, recs: int) -> None:
        self._space_payload = (parts, archive_size, archive_files, recs)
        c = self.chart
        w = c.winfo_width() if c.winfo_width() > 50 else 300
        h = c.winfo_height() if c.winfo_height() > 50 else 338
        parts = list(parts or [])
        # 数据/尺寸都没变时不重画，避免重复刷新造成闪烁和额外 CPU。
        sig = (tuple((str(n), int(u.used), int(u.total)) for n, u in parts),
               int(archive_size), int(archive_files), int(recs), int(w), int(h))
        if sig == self._chart_sig:
            return
        self._chart_sig = sig
        # 保留用户当前滚到的位置，窗口拉伸后不会被强行弹回顶部。
        try:
            old_view = c.yview()[0]
        except tk.TclError:
            old_view = 0.0
        c.delete("all")

        # 固定行高，不因窗口变小压缩文字；画布高度不够时由滚轮查看剩余硬盘。
        row_h = 30
        y = 4
        for label, u in parts:
            c.create_text(12, y, text=label, anchor="nw", fill=TEXT,
                          font=(FONT, 9, "bold"))
            c.create_text(w - 12, y, text=f"{human(u.used)} / {human(u.total)}",
                          anchor="ne", fill=MUTED, font=(FONT, 8))
            bar_y = y + 16
            bar_w = max(w - 24, 10)
            bar_h = 7
            c.create_rectangle(12, bar_y, 12 + bar_w, bar_y + bar_h,
                               fill="#e9ecf1", outline="")
            ratio = min(u.used / u.total, 1.0) if u.total else 0.0
            color = ACCENT if ratio < 0.85 else ERR
            c.create_rectangle(12, bar_y, 12 + bar_w * ratio, bar_y + bar_h,
                               fill=color, outline="")
            y += row_h

        self._update_disk_banner(parts)
        try:
            root = settings.archive_root(self.cfg)
            c.create_text(12, y + 2, text="归档库", anchor="nw", fill=TEXT,
                          font=(FONT, 9, "bold"))
            c.create_text(w - 12, y + 2,
                          text=f"{human(archive_size)} · {archive_files} 个文件",
                          anchor="ne", fill=MUTED, font=(FONT, 8))
            c.create_text(12, y + 17, text=str(root), anchor="nw",
                          fill=MUTED, font=(FONT, 8))
            y += 42
        except Exception:  # noqa: BLE001
            y += 30
        content_h = max(y + 8, h)
        c.configure(scrollregion=(0, 0, w, content_h))
        if content_h > h + 2:
            c.yview_moveto(old_view)
        else:
            c.yview_moveto(0)
        self.lbl_saved.configure(text=f"已归档 {recs} 项")

    def _schedule_chart_redraw(self, _event=None) -> None:
        """窗口拉伸时延迟重画，避免每一帧都重绘。"""
        if self._chart_job:
            try:
                self.root.after_cancel(self._chart_job)
            except tk.TclError:
                pass
        self._chart_job = self.root.after(180, self._redraw_chart)

    def _redraw_chart(self) -> None:
        self._chart_job = None
        if self._space_payload:
            parts, total, cnt, recs = self._space_payload
            self._draw_space(parts, total, cnt, recs)

    # ---------------- 动作：扫描 ----------------
    def do_scan(self) -> None:
        if self.busy:
            return
        self._set_busy(True)
        self.log("开始扫描…")
        self.pb["value"] = 0

        def work():
            try:
                entries = scanner.scan(self.cfg,
                                       progress=lambda d, t, n: self.q.put(("progress", d, t, n)))
                self.q.put(("entries", entries))
                self.q.put(("log", f"扫描完成，共 {len(entries)} 项", "ok"))
                self.q.put(("info", "扫描完成"))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", f"扫描失败：{exc}", "err"))
            finally:
                self.q.put(("busy", False))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 动作：拖入归档 ----------------
    def _on_drop(self, raw_paths) -> None:
        paths: list[str] = []
        for p in raw_paths or []:
            if isinstance(p, bytes):
                p = p.decode("utf-8", "ignore")
            p = os.path.normpath(str(p).strip().strip('"'))
            if p and p not in paths:
                paths.append(p)
        if paths:
            self.q.put(("drop", paths))

    def _pick_drop_paths(self) -> None:
        if self.busy:
            messagebox.showinfo("请稍等", "当前正在归档，完成后再添加。")
            return
        choice = messagebox.askyesno(
            "添加归档项目", "选择文件夹请点「是」；选择单个/多个文件请点「否」。")
        if choice:
            d = filedialog.askdirectory(title="选择要归档的文件夹")
            paths = [d] if d else []
        else:
            paths = list(filedialog.askopenfilenames(title="选择要归档的文件"))
        if paths:
            self._handle_drop(paths)

    def _handle_drop(self, paths: list[str]) -> None:
        if self.busy:
            self.log("当前正在归档，拖入的项目没有开始", "warn")
            return
        clean: list[str] = []
        for p in paths:
            p = os.path.normpath(str(p))
            if p and p not in clean:
                clean.append(p)
        if not clean:
            return
        try:
            from drop_ui import DropArchiveDialog
            DropArchiveDialog(self.root, clean, self.cfg, self._start_drop)
        except Exception as exc:  # noqa: BLE001
            self.log("打开拖入确认窗口失败：" + str(exc), "err")
            messagebox.showerror("拖入归档", "确认窗口没有打开：\n" + str(exc))

    def _start_drop(self, paths: list[str], provider: str, move: bool, keep: bool) -> None:
        self._set_busy(True)
        self.lbl_status.configure(text="正在拖入归档…")

        def work():
            self.q.put(("jobstart", len(paths), "拖入归档"))
            try:
                results = drop_archive.archive_paths(
                    paths, self.cfg, provider, move, keep,
                    cb=lambda m, k="": self.q.put(("log", m, k)))
                ok = sum(1 for r in results if r.get("ok"))
                bad = len(results) - ok
                self.q.put(("log", f"拖入归档完成：成功 {ok} 项，失败 {bad} 项",
                            "ok" if bad == 0 else "warn"))
                bad_msgs = []
                for i, r in enumerate(results, 1):
                    self.q.put(("job", i, len(results),
                                os.path.basename(str(r.get("source", ""))) or "项目",
                                "完成" if r.get("ok") else "失败"))
                    if not r.get("ok"):
                        self.q.put(("log", f"{r.get('source', '')}：{r.get('msg', '')}",
                                    "err"))
                        bad_msgs.append(str(r.get("msg", "")).strip())
                summary = f"拖入归档结束：成功 {ok} 项，失败 {bad} 项"
                if bad_msgs:
                    summary += "｜" + bad_msgs[0]
                self.q.put(("jobend", summary, bad == 0))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", f"拖入归档异常：{exc}", "err"))
                self.q.put(("jobend", f"拖入归档异常：{exc}", False))
            finally:
                self.q.put(("space_force",))
                self.q.put(("busy", False))
                self.q.put(("info", "拖入归档完成"))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 动作：归档 ----------------
    def do_archive(self) -> None:
        sel = self._selected()
        if not sel:
            messagebox.showinfo("提示", "先在列表里选中要归档的软件")
            return
        blocked = [p for p in sel if safety.protected_reason(p, self.cfg)]
        if blocked:
            self.log("跳过受保护目录：" + "、".join(os.path.basename(b) for b in blocked[:6]),
                     "warn")
        sel = [p for p in sel if p not in blocked]
        if not sel:
            messagebox.showwarning("无法归档", "选中的都是系统保护目录，已全部跳过")
            return
        total = sum(self.entries[p].size_bytes for p in sel if p in self.entries)
        mode_txt = {"junction": "链接（免管理员）", "symlink": "符号链接（需权限）",
                    "copy": "仅复制副本"}.get(self.cfg.get("link_mode"), "链接")
        msg = (f"将归档 {len(sel)} 项，共 {human(total)}\n"
               f"方式：{mode_txt}，归档到 {self.cfg['archive_root']}\n\n")
        if self.cfg.get("link_mode") == "copy":
            msg += "只保存副本，原目录保持不变。"
            if self.cfg.get("compress_after_archive"):
                msg += "\n归档后会再压成 7z 极限压缩包。"
        else:
            msg += "原目录会搬到归档库，并在原位置留一个链接，程序照常能用。"
        if self.cfg.get("archive_auto_cloud", True):
            pname = {"ali": "阿里云盘", "baidu": "百度网盘",
                     "tianyi": "天翼云盘"}.get(
                         self.cfg.get("archive_cloud_provider", "ali"), "阿里云盘")
            msg += f"\n\n所有归档项会先 7z 极限压缩，再自动上传到{pname}。"
            if (self.cfg.get("link_mode") != "copy"
                    and skills.get_state(self.cfg).get("desktop_shortcut", {}).get("enabled", True)):
                shortcut_action = str(skills.get_state(self.cfg)
                                      .get("desktop_shortcut", {})
                                      .get("action") or "recycle")
                verb = "直接永久删除" if shortcut_action == "delete" else "移入回收站"
                msg += f"\n归档上云成功后，会把指向该软件的桌面快捷方式{verb}。"
        else:
            msg += "\n\n归档项会在上传云盘前统一 7z 极限压缩。"
        if self.cfg.get("confirm_archive", True) and not messagebox.askyesno("确认归档", msg):
            return
        self._set_busy(True)
        self.q.put(("jobstart", len(sel), "归档"))
        self.q.put(("log", f"开始归档 {len(sel)} 项，窗口已切到前台；如要看别的，可随时点「停止后续项目」", "info"))

        def work():
            ok = bad = 0
            stopped = False
            try:
                for i, p in enumerate(sel, 1):
                    if self.cancel_flag.is_set():
                        stopped = True
                        self.q.put(("log", f"已停止：剩下 {len(sel) - i + 1} 项没有处理", "warn"))
                        break
                    label = os.path.basename(p.rstrip("\\/")) or p
                    self.q.put(("job", i - 1, len(sel), label, "本地归档"))
                    try:
                        r = archiver.archive(p, self.cfg,
                                             cb=lambda m, k="": self.q.put(("log", m, k)))
                        self.q.put(("log", f"{p} → {r['msg']}", "ok" if r["ok"] else "err"))
                        target = r.get("target")
                        cloud_success = bool(r.get("cloud_ok"))
                        if (r.get("ok") and not r.get("cloud_handled")
                            and self.cfg.get("archive_auto_cloud", True) and target):
                            provider = self.cfg.get("archive_cloud_provider", "ali")
                            pname = {"ali": "阿里云盘", "baidu": "百度网盘",
                                     "tianyi": "天翼云盘"}.get(provider, "阿里云盘")
                            self.q.put(("job", i - 1, len(sel), label, f"压缩并上传{pname}"))
                            self.q.put(("log", f"正在 7z 压缩并上传到{pname}：{p}", "info"))
                            rc = cloud.upload(
                                provider,
                                cb=lambda m, k="": self.q.put(("log", m, k)),
                                paths=[str(target)])
                            if rc == 0:
                                cloud_success = True
                                self.q.put(("log", f"云端已保存压缩包：{p}", "ok"))
                            else:
                                self.q.put(("log",
                                            f"云端上传未完成：{p}；本地归档和压缩包都保留，"
                                            "可到云盘中心重试", "err"))
                        if r.get("ok") and cloud_success:
                            # 归档后技能：失败只提示，不影响归档/上云结果。
                            skills.run_post_archive(
                                p, {**r, "cloud_ok": True}, self.cfg,
                                lambda m, k="": self.q.put(("log", m, k)))
                        if r.get("ok"):
                            ok += 1
                        else:
                            bad += 1
                        self.q.put(("job", i, len(sel), label,
                                    "完成" if r.get("ok") else "失败"))
                    except Exception as exc:  # noqa: BLE001
                        bad += 1
                        self.q.put(("log", f"{p} 归档异常：{exc}", "err"))
                        self.q.put(("job", i, len(sel), label, "失败"))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", f"归档线程异常：{exc}", "err"))
            finally:
                self.q.put(("log", "归档流程结束，正在刷新列表…", "info"))
                text = f"归档结束：成功 {ok} 项，失败 {bad} 项"
                if stopped:
                    text += "（已按你的要求停止后续项目）"
                self.q.put(("jobend", text, bad == 0 and not stopped))
                self.q.put(("space_force",))
                self.q.put(("busy", False))
                self.q.put(("rescan",))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 动作：还原 ----------------
    def do_restore(self) -> None:
        sel = self._selected()
        if not sel:
            messagebox.showinfo("提示", "先在列表里选中要还原的项目")
            return
        if self.cfg.get("confirm_restore", True) and not messagebox.askyesno(
                "确认还原", f"将把 {len(sel)} 项从归档库搬回原位置，继续？"):
            return
        self._set_busy(True)
        self.q.put(("jobstart", len(sel), "还原"))

        def work():
            ok = bad = 0
            stopped = False
            try:
                for i, p in enumerate(sel, 1):
                    if self.cancel_flag.is_set():
                        stopped = True
                        self.q.put(("log", f"已停止：剩下 {len(sel) - i + 1} 项没有还原", "warn"))
                        break
                    self.q.put(("job", i - 1, len(sel),
                                os.path.basename(p.rstrip("\\/")) or p, "还原"))
                    try:
                        r = archiver.unarchive(p, self.cfg,
                                               cb=lambda m, k="": self.q.put(("log", m, k)))
                        self.q.put(("log", f"{p} → {r['msg']}", "ok" if r["ok"] else "err"))
                        ok += 1 if r.get("ok") else 0
                        bad += 0 if r.get("ok") else 1
                        self.q.put(("job", i, len(sel),
                                    os.path.basename(p.rstrip("\\/")) or p,
                                    "完成" if r.get("ok") else "失败"))
                    except Exception as exc:  # noqa: BLE001
                        bad += 1
                        self.q.put(("log", f"{p} 还原异常：{exc}", "err"))
                        self.q.put(("job", i, len(sel),
                                    os.path.basename(p.rstrip("\\/")) or p, "失败"))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", f"还原线程异常：{exc}", "err"))
            finally:
                text = f"还原结束：成功 {ok} 项，失败 {bad} 项"
                if stopped:
                    text += "（已按你的要求停止后续项目）"
                self.q.put(("jobend", text, bad == 0 and not stopped))
                self.q.put(("space_force",))
                self.q.put(("busy", False))
                self.q.put(("rescan",))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 动作：检查更新 ----------------
    def do_update(self) -> None:
        if self.busy:
            return
        src = updater.update_source(self.cfg)
        cand = updater.find_candidate(self.cfg)
        if not cand:
            messagebox.showinfo(
                "检查更新",
                f"已是最新版本 v{settings.APP_VERSION}。\n\n"
                f"更新源：{src}\n"
                "把 归档管家_v<版本>.exe 和 update.json 放进这个目录，再点这里即可升级。")
            return
        ver, path = cand["version"], cand["path"]

        # 替换前先校验：清单哈希、体积、数字签名，三项都过才往下走
        self.lbl_status.configure(text="正在校验更新包…")
        self.root.update_idletasks()
        ok, info = updater.verify_package(path, cand.get("sha256"), cand.get("size"))
        self.lbl_status.configure(text="就绪")
        if not ok:
            msg = info.get("msg", "校验失败")
            self.log("更新包校验不通过：" + msg, "err")
            messagebox.showerror("更新包校验不通过",
                                 msg + "\n\n本次更新已取消，程序目录未做任何改动。")
            return

        size_mb = info.get("size", 0) / 1024 / 1024
        sha = (info.get("sha256") or "")[:16]
        source_tag = "update.json 清单" if cand.get("from_manifest") else "文件名（无清单）"
        detail = (f"发现 v{updater.ver_text(ver)}（当前 v{settings.APP_VERSION}）。\n\n"
                  f"更新包：{path.name}\n"
                  f"大小：{size_mb:.1f} MB\n"
                  f"sha256：{sha}…\n"
                  f"版本来源：{source_tag}\n"
                  f"签名：校验通过（{updater.REQUIRED_SIGNER}）\n")
        if cand.get("notes"):
            detail += f"\n更新说明：{cand['notes']}\n"
        detail += "\n校验全部通过。更新前会备份当前版本，替换后自动重启；\n若新版本起不来，20 秒内会自动回滚。立即更新？"
        if not messagebox.askyesno("发现新版本", detail):
            return

        r = updater.apply_update(self.cfg, path, updater.ver_text(ver),
                                 expect_sha256=info.get("sha256"),
                                 expect_size=info.get("size"))
        if not r["ok"]:
            messagebox.showerror("更新失败", r["msg"])
            return
        self.log(f"{r['msg']}，旧版备份在 {r['backup']}", "ok")
        self.log("程序即将退出并自动启动新版本…", "info")
        try:
            self.root.destroy()
        except Exception:  # noqa: BLE001
            pass
        # exe 必须真正退出，否则旧文件一直被占用，替换会失败
        os._exit(0)

    # ---------------- 动作：自检 ----------------
    def do_health(self) -> None:
        if self.busy:
            return
        self._set_busy(True)

        def work():
            try:
                issues = archiver.health_check(self.cfg,
                                               cb=lambda m, k="": self.q.put(("log", m, k)))
                if not issues:
                    self.q.put(("log", "自检通过，所有归档条目正常", "ok"))
                for it in issues:
                    self.q.put(("log", f"[{it['level']}] {it['path']}：{it['msg']}", "warn"))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", f"自检失败：{exc}", "err"))
            finally:
                self.q.put(("busy", False))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 动作：导入清单 ----------------
    def do_import(self) -> None:
        f = filedialog.askopenfilename(title="选择清单文件（每行一个目录路径）",
                                       filetypes=[("文本", "*.txt"), ("所有文件", "*.*")])
        if not f:
            return
        try:
            lines = open(f, encoding="utf-8", errors="ignore").read().splitlines()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("读取失败", str(exc))
            return
        self._set_busy(True)
        self.lbl_status.configure(text="正在统计清单里的目录…")
        existing = set(self.entries)

        def work():
            rows = []
            try:
                for line in lines:
                    p = line.strip().strip('"')
                    if not p or not os.path.isdir(p) or p in existing:
                        continue
                    size, cnt, newest = scanner.dir_stats(p)
                    e = scanner.Entry(path=p, name=os.path.basename(p) or p,
                                      size_bytes=size, file_count=cnt, last_used=newest)
                    e.score = scanner.score_of(e.size_mb, e.idle_days, self.cfg)
                    e.status = "已归档" if archiver.is_linked(p) else "未归档"
                    rows.append(e)
                self.q.put(("import_rows", rows))
            except Exception as exc:  # noqa: BLE001
                self.q.put(("log", f"导入失败：{exc}", "err"))
            finally:
                self.q.put(("busy", False))
                self.q.put(("info", "就绪"))

        threading.Thread(target=work, daemon=True).start()

    # ---------------- 动作：打开归档库 ----------------
    def open_archive_dir(self) -> None:
        try:
            os.startfile(settings.archive_root(self.cfg))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc))

    # ---------------- 动作：云盘中心 ----------------
    def open_cloud(self) -> None:
        try:
            if self._cloud_win is not None and self._cloud_win.win.winfo_exists():
                self._cloud_win.win.deiconify()
                self._cloud_win.win.lift()
                self._cloud_win.win.focus_force()
                return
            from cloud_ui import CloudWindow
            self._cloud_win = CloudWindow(self.root)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开云盘中心失败", str(exc))

    # ---------------- 动作：安卓设备 ----------------
    def open_android(self) -> None:
        try:
            if self._android_win is not None and self._android_win.win.winfo_exists():
                self._android_win.win.deiconify()
                self._android_win.win.lift()
                self._android_win.win.focus_force()
                return
            from android_ui import AndroidWindow
            self._android_win = AndroidWindow(self.root)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开安卓设备失败", str(exc))

    # ---------------- 设置 ----------------
    def open_settings(self) -> None:
        # 已经开着就提到前面，不重复开第二个设置窗
        if self._settings_win is not None and self._settings_win.winfo_exists():
            self._settings_win.deiconify()
            self._settings_win.lift()
            self._settings_win.focus_force()
            return
        win = tk.Toplevel(self.root)
        self._settings_win = win
        win.title("设置 · 归档管家")
        win.transient(self.root)
        win.configure(bg=BG)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        win_w = min(800, max(620, sw - 80))
        win_h = min(760, max(480, sh - 140))
        win.geometry(f"{win_w}x{win_h}+{max(0, (sw - win_w) // 2)}+{max(0, (sh - win_h) // 2 - 20)}")
        win.minsize(620, 460)
        win.grab_set()

        nb = ttk.Notebook(win)
        nb.pack(fill="both", expand=True, padx=14, pady=(14, 8))

        scroll_pairs: list[tuple[tk.Frame, tk.Canvas]] = []

        def tab(title: str) -> tk.Frame:
            # 每个页签放进可滚动画布：窗口矮、内容多时也能滚到底，不会再有点不到的按钮
            outer = tk.Frame(nb, bg=BG)
            nb.add(outer, text=title)
            cv = tk.Canvas(outer, bg=BG, highlightthickness=0)
            sb = ttk.Scrollbar(outer, orient="vertical", command=cv.yview)
            cv.configure(yscrollcommand=sb.set)
            sb.pack(side="right", fill="y")
            cv.pack(side="left", fill="both", expand=True)
            f = tk.Frame(cv, bg=BG)
            fid = cv.create_window((0, 0), window=f, anchor="nw")
            f.bind("<Configure>", lambda _e, c=cv: c.configure(scrollregion=c.bbox("all")))
            cv.bind("<Configure>", lambda e, c=cv, i=fid: c.itemconfigure(i, width=e.width))
            scroll_pairs.append((f, cv))
            return f

        def label(parent, text, tip=""):
            tk.Label(parent, text=text, bg=BG, fg=TEXT, font=(FONT, 10),
                     anchor="w").pack(fill="x", pady=(7, 2))
            if tip:
                tk.Label(parent, text=tip, bg=BG, fg=MUTED, font=(FONT, 8),
                         justify="left", wraplength=650, anchor="w").pack(fill="x")

        # ---- 归档与规则 ----
        t1 = tab("归档与规则")
        label(t1, "归档库目录")
        row = tk.Frame(t1, bg=BG)
        row.pack(fill="x")
        v_arc = tk.StringVar(value=self.cfg.get("archive_root", ""))
        ttk.Entry(row, textvariable=v_arc).pack(side="left", fill="x", expand=True)

        def pick_arc():
            d = filedialog.askdirectory(title="选择归档库目录")
            if d:
                v_arc.set(os.path.normpath(d))
        ttk.Button(row, text="选择", command=pick_arc).pack(side="left", padx=(6, 0))

        label(t1, "扫描根目录（每行一个）")
        txt_roots = tk.Text(t1, height=4, font=(FONT, 10), bd=1, relief="solid",
                            bg=CARD, fg=TEXT)
        txt_roots.pack(fill="x")
        txt_roots.insert("1.0", "\n".join(self.cfg.get("scan_roots", [])))

        row2 = tk.Frame(t1, bg=BG)
        row2.pack(fill="x", pady=(4, 0))
        v_min = tk.StringVar(value=str(self.cfg.get("min_size_mb", 200)))
        v_idle = tk.StringVar(value=str(self.cfg.get("idle_days", 30)))
        tk.Label(row2, text="最小体积 (MB)", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left")
        ttk.Entry(row2, textvariable=v_min, width=8).pack(side="left", padx=(5, 18))
        tk.Label(row2, text="闲置天数", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left")
        ttk.Entry(row2, textvariable=v_idle, width=8).pack(side="left", padx=(5, 0))

        label(t1, "链接方式")
        v_mode = tk.StringVar(value=self.cfg.get("link_mode", "junction"))
        ttk.Combobox(t1, textvariable=v_mode, state="readonly",
                     values=["junction", "symlink", "copy"]).pack(fill="x")
        tk.Label(t1, text="junction＝目录联接（免管理员，推荐）｜symlink＝符号链接（需开发者模式）｜copy＝只复制副本",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(2, 0))

        label(t1, "排除目录（每行一个，支持完整路径前缀）")
        txt_ex = tk.Text(t1, height=3, font=(FONT, 10), bd=1, relief="solid",
                         bg=CARD, fg=TEXT)
        txt_ex.pack(fill="x")
        txt_ex.insert("1.0", "\n".join(self.cfg.get("exclude", [])))

        v_auto_scan = tk.BooleanVar(value=bool(self.cfg.get("auto_scan_on_start", False)))
        v_confirm_a = tk.BooleanVar(value=bool(self.cfg.get("confirm_archive", True)))
        v_confirm_r = tk.BooleanVar(value=bool(self.cfg.get("confirm_restore", True)))
        v_skip_sys = tk.BooleanVar(value=bool(self.cfg.get("skip_system_paths", True)))
        v_keep = tk.BooleanVar(value=bool(self.cfg.get("keep_archive_after_restore", False)))
        v_disk_banner = tk.BooleanVar(value=bool(self.cfg.get("show_disk_banner", True)))
        v_verify = tk.BooleanVar(value=bool(self.cfg.get("archive_verify_after_copy", False)))
        for text, var in (("启动后自动扫描一次", v_auto_scan),
                          ("归档前弹出确认", v_confirm_a),
                          ("归档后逐文件校验（默认关闭，速度更快；缺失可用修复工具补全）", v_verify),
                          ("还原前弹出确认", v_confirm_r),
                          ("自动跳过系统保护目录", v_skip_sys),
                          ("还原后保留归档库里的副本", v_keep),
                          ("主界面顶部显示硬盘容量横幅（归档后自动刷新）", v_disk_banner)):
            ttk.Checkbutton(t1, text=text, variable=var).pack(anchor="w", pady=(4, 0))

        # ---- 压缩 ----
        t2 = tab("压缩")
        v_comp = tk.BooleanVar(value=bool(self.cfg.get("compress_after_archive", False)))
        ttk.Checkbutton(t2, text="归档后自动 7z 压缩（仅「copy 只复制副本」模式生效）",
                        variable=v_comp).pack(anchor="w", pady=(12, 4))
        label(t2, "压缩强度")
        levels = {"5 - 快速": 5, "7 - 标准": 7, "9 - 极限": 9}
        cur_lv = int(self.cfg.get("compress_level", 9) or 9)
        v_level = tk.StringVar(value=next((k for k, v in levels.items() if v == cur_lv),
                                          "9 - 极限"))
        ttk.Combobox(t2, textvariable=v_level, state="readonly",
                     values=list(levels)).pack(fill="x")
        label(t2, "7-Zip 路径（留空自动查找）")
        v_7z = tk.StringVar(value=self.cfg.get("sevenzip_path", ""))
        row7 = tk.Frame(t2, bg=BG)
        row7.pack(fill="x")
        ttk.Entry(row7, textvariable=v_7z).pack(side="left", fill="x", expand=True)

        def pick_7z():
            p = filedialog.askopenfilename(title="选择 7z.exe",
                                           filetypes=[("7-Zip", "7z.exe"), ("程序", "*.exe")])
            if p:
                v_7z.set(os.path.normpath(p))
        ttk.Button(row7, text="选择", command=pick_7z).pack(side="left", padx=(6, 0))
        tk.Label(t2, text="链接模式不能压缩（链接会指向被压缩掉的目录）；压缩包还原时会自动解压。",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(8, 0))

        # ---- 云盘中心 ----
        t3 = tab("云盘中心")
        label(t3, "天翼云盘默认登录方式")
        v_login = tk.StringVar(value="扫码登录" if self.cfg.get("cloud_login_mode", "qr") == "qr"
                               else "账号密码登录")
        ttk.Combobox(t3, textvariable=v_login, state="readonly",
                     values=["扫码登录", "账号密码登录"]).pack(fill="x")
        tk.Label(t3, text="推荐扫码登录，不经过密码，不会触发天翼安全管理。",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(2, 0))

        v_cauto = tk.BooleanVar(value=bool(self.cfg.get("cloud_auto_refresh", True)))
        ttk.Checkbutton(t3, text="打开云盘中心后自动刷新容量和文件",
                        variable=v_cauto).pack(anchor="w", pady=(12, 4))
        rowc = tk.Frame(t3, bg=BG)
        rowc.pack(fill="x")
        v_csec = tk.StringVar(value=str(self.cfg.get("cloud_refresh_seconds", 30)))
        tk.Label(rowc, text="自动刷新间隔（秒）", bg=BG, fg=TEXT, font=(FONT, 10)).pack(side="left")
        ttk.Entry(rowc, textvariable=v_csec, width=8).pack(side="left", padx=(5, 0))
        tk.Label(t3, text="三个云盘容量分别显示，不合并；上传/下载使用上方归档库目录。",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(8, 0))

        label(t3, "拖入归档默认云盘")
        _drop_names = {"ali": "阿里云盘", "baidu": "百度网盘", "tianyi": "天翼云盘"}
        v_drop_provider = tk.StringVar(
            value=_drop_names.get(self.cfg.get("drop_provider", "ali"), "阿里云盘"))
        ttk.Combobox(t3, textvariable=v_drop_provider, state="readonly",
                     values=["阿里云盘", "百度网盘", "天翼云盘"]).pack(fill="x")
        tk.Label(t3, text="所有归档项都会先 7z 极限压缩，再上传到所选云盘。",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(2, 0))

        v_archive_auto = tk.BooleanVar(value=bool(self.cfg.get("archive_auto_cloud", True)))
        v_archive_provider = tk.StringVar(
            value=_drop_names.get(self.cfg.get("archive_cloud_provider", "ali"), "阿里云盘"))
        ttk.Checkbutton(t3, text="归档选中后，自动压缩并上传到云盘",
                        variable=v_archive_auto).pack(anchor="w", pady=(12, 4))
        label(t3, "自动上传云盘")
        ttk.Combobox(t3, textvariable=v_archive_provider, state="readonly",
                     values=["阿里云盘", "百度网盘", "天翼云盘"]).pack(fill="x")

        label(t3, "云盘上传前的压缩临时目录")
        row_cstage = tk.Frame(t3, bg=BG)
        row_cstage.pack(fill="x")
        v_cstage = tk.StringVar(value=self.cfg.get("cloud_compress_staging",
                                                   str(Path.home() / "SoftwareArchive" / "_云端压缩")))
        ttk.Entry(row_cstage, textvariable=v_cstage).pack(side="left", fill="x", expand=True)

        def pick_cstage():
            d = filedialog.askdirectory(title="选择云盘压缩临时目录")
            if d:
                v_cstage.set(os.path.normpath(d))
        ttk.Button(row_cstage, text="选择", command=pick_cstage).pack(side="left", padx=(6, 0))
        v_keep_czip = tk.BooleanVar(value=bool(self.cfg.get("cloud_keep_staged_zip", False)))
        ttk.Checkbutton(t3, text="云盘上传成功后保留 H 盘压缩包（默认删除）",
                        variable=v_keep_czip).pack(anchor="w", pady=(4, 0))
        tk.Label(t3, text="所有归档项都会先 7z 极限压缩再上传；云端只保存压缩包。",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(2, 0))

        label(t3, "拖入归档的 H 盘临时目录")
        row_stage = tk.Frame(t3, bg=BG)
        row_stage.pack(fill="x")
        v_stage = tk.StringVar(value=self.cfg.get("drop_staging_root",
                                                  str(Path.home() / "SoftwareArchive" / "_拖入压缩")))
        ttk.Entry(row_stage, textvariable=v_stage).pack(side="left", fill="x", expand=True)

        def pick_stage():
            d = filedialog.askdirectory(title="选择拖入压缩临时目录")
            if d:
                v_stage.set(os.path.normpath(d))
        ttk.Button(row_stage, text="选择", command=pick_stage).pack(side="left", padx=(6, 0))

        label(t3, "上传到云盘的目录")
        v_drop_remote = tk.StringVar(value=self.cfg.get("drop_remote_dir",
                                                        "/软件归档/拖入归档"))
        ttk.Entry(t3, textvariable=v_drop_remote).pack(fill="x")

        v_drop_move = tk.BooleanVar(value=bool(self.cfg.get("drop_move_to_recycle", True)))
        v_drop_keep = tk.BooleanVar(value=bool(self.cfg.get("drop_keep_h_zip", False)))
        ttk.Checkbutton(t3, text="拖入归档上传成功后，把本地原件移入回收站",
                        variable=v_drop_move).pack(anchor="w", pady=(8, 0))
        ttk.Checkbutton(t3, text="上传成功后保留 H 盘 7z 压缩包",
                        variable=v_drop_keep).pack(anchor="w", pady=(4, 0))

        # ---- 安卓设备 ----
        t4 = tab("安卓设备")
        label(t4, "adb.exe 路径（留空自动查找）")
        v_adb = tk.StringVar(value=self.cfg.get("android_adb_path", ""))
        rowa = tk.Frame(t4, bg=BG)
        rowa.pack(fill="x")
        ttk.Entry(rowa, textvariable=v_adb).pack(side="left", fill="x", expand=True)

        def pick_adb():
            p = filedialog.askopenfilename(title="选择 adb.exe",
                                           filetypes=[("adb", "adb.exe"), ("程序", "*.exe")])
            if p:
                v_adb.set(os.path.normpath(p))
        ttk.Button(rowa, text="选择", command=pick_adb).pack(side="left", padx=(6, 0))

        label(t4, "安卓备份目录")
        rowb = tk.Frame(t4, bg=BG)
        rowb.pack(fill="x")
        v_aroot = tk.StringVar(value=self.cfg.get("android_backup_root", str(Path.home() / "SoftwareArchive" / "安卓备份")))
        ttk.Entry(rowb, textvariable=v_aroot).pack(side="left", fill="x", expand=True)

        def pick_aroot():
            d = filedialog.askdirectory(title="选择安卓备份目录")
            if d:
                v_aroot.set(os.path.normpath(d))
        ttk.Button(rowb, text="选择", command=pick_aroot).pack(side="left", padx=(6, 0))
        v_aapps = tk.BooleanVar(value=bool(self.cfg.get("android_backup_apps", True)))
        v_afiles = tk.BooleanVar(value=bool(self.cfg.get("android_backup_files", True)))
        ttk.Checkbutton(t4, text="允许备份应用 APK", variable=v_aapps).pack(anchor="w", pady=(8, 0))
        ttk.Checkbutton(t4, text="允许备份公共目录文件", variable=v_afiles).pack(anchor="w", pady=(4, 0))
        tk.Label(t4, text="备份单个应用或目录时，仍以设备窗口里的具体选择为准。",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(8, 0))

        # ---- 转换与插件 ----
        t6 = tab("转换与插件")
        label(t6, "已接入的格式转换插件",
              "右键文件 →「格式转换 / 解压」会按扩展名调用这些插件；"
              "插件就是 plugins 目录里的一个 .json，随时可以增删。")
        pwrap = tk.Frame(t6, bg=CARD)
        pwrap.pack(fill="x", pady=(4, 0))
        pwrap.grid_rowconfigure(0, weight=1)
        pwrap.grid_columnconfigure(0, weight=1)
        ptv = ttk.Treeview(pwrap, columns=("kind", "status", "formats"),
                           show="tree headings", height=6, selectmode="browse")
        ptv.heading("#0", text="插件")
        ptv.column("#0", width=160)
        for c, (t, w) in {"kind": ("类型", 105), "status": ("状态", 85),
                          "formats": ("可转格式 / 适用文件", 340)}.items():
            ptv.heading(c, text=t)
            ptv.column(c, width=w, anchor="w")
        psb = ttk.Scrollbar(pwrap, orient="vertical", command=ptv.yview)
        ptv.configure(yscrollcommand=psb.set)
        ptv.grid(row=0, column=0, sticky="nsew")
        psb.grid(row=0, column=1, sticky="ns")
        phsb = ttk.Scrollbar(pwrap, orient="horizontal", command=ptv.xview)
        ptv.configure(xscrollcommand=phsb.set)
        phsb.grid(row=1, column=0, sticky="ew")
        ptv.bind("<MouseWheel>", lambda e: _wheel_scroll(ptv, e), add="+")

        def refresh_plugins():
            ptv.delete(*ptv.get_children())
            for p in plugins.load_all():
                status = "已启用" if p["enabled"] else "已停用"
                if not Path(p["exe"]).is_file():
                    status += " / 程序缺失"
                what_items = p.get("formats") or p.get("extensions") or []
                shown = " ".join(what_items[:4])
                if len(what_items) > 4:
                    shown += f" … 共 {len(what_items)} 种"
                ptv.insert("", "end", text=p["name"],
                           values=("命令行" if p["kind"] == "cli" else "打开软件",
                                   status, shown))

        def add_here():
            if self.add_plugin_dialog(parent=win):
                refresh_plugins()

        def manage_here():
            # 设置窗是模态的，先去插件管理器，避免两个窗口互相抢焦点
            win.grab_release()
            win.destroy()
            self.open_plugin_manager()

        prow = tk.Frame(t6, bg=BG)
        prow.pack(fill="x", pady=(8, 0))
        ttk.Button(prow, text="添加软件为插件…", command=add_here).pack(side="left")
        ttk.Button(prow, text="插件管理器…", command=manage_here).pack(side="left", padx=(8, 0))
        ttk.Button(prow, text="打开插件目录",
                   command=lambda: os.startfile(plugins.plugin_dir())).pack(side="left", padx=(8, 0))
        ttk.Button(prow, text="刷新", command=refresh_plugins).pack(side="left", padx=(8, 0))
        tk.Label(t6, text=str(plugins.plugin_dir()), bg=BG, fg=MUTED,
                 font=(FONT, 8), anchor="w").pack(fill="x", pady=(4, 0))
        tk.Label(t6, text="添加软件＝右键用该软件打开文件，再在软件里另存；"
                          "要做一键转换，在插件管理器「新建模板」里填命令行参数。"
                          "Filee 已内置为命令行插件。",
                 bg=BG, fg=MUTED, font=(FONT, 8), wraplength=650,
                 justify="left", anchor="w").pack(fill="x", pady=(4, 0))
        refresh_plugins()

        # ---- 更新与高级 ----
        t5 = tab("更新与高级")
        label(t5, "更新源目录（放 归档管家_v<版本>.exe 和 update.json）")
        v_upd = tk.StringVar(value=self.cfg.get("update_source", settings.DEFAULT_UPDATE_SOURCE))
        ttk.Entry(t5, textvariable=v_upd).pack(fill="x")
        v_uauto = tk.BooleanVar(value=bool(self.cfg.get("update_auto_check", False)))
        ttk.Checkbutton(t5, text="启动后自动检查更新", variable=v_uauto).pack(anchor="w", pady=(8, 0))
        tk.Label(t5, text="只升不降；替换前校验 sha256、体积与数字签名，新版本起不来会自动回滚。",
                 bg=BG, fg=MUTED, font=(FONT, 8), anchor="w").pack(fill="x", pady=(2, 0))

        rowx = tk.Frame(t5, bg=BG)
        rowx.pack(fill="x", pady=(18, 0))
        ttk.Button(rowx, text="打开配置文件", command=lambda: os.startfile(settings.CONFIG_PATH)).pack(side="left")

        def reset_defaults():
            if not messagebox.askyesno("恢复默认", "把所有设置恢复为默认值？\n归档库目录也会恢复，请先确认。"):
                return
            settings.save(dict(settings.DEFAULTS))
            messagebox.showinfo("已恢复", "默认设置已保存，请重新打开设置或重启软件。")
            win.destroy()
        ttk.Button(rowx, text="恢复默认设置", command=reset_defaults).pack(side="left", padx=(8, 0))

        def save_close():
            try:
                roots = [x.strip().strip('"') for x in txt_roots.get("1.0", "end").splitlines()
                         if x.strip()]
                exs = [x.strip().strip('"') for x in txt_ex.get("1.0", "end").splitlines()
                       if x.strip()]
                arc = v_arc.get().strip()
                if not arc:
                    raise ValueError("归档库目录不能为空")
                aroot = v_aroot.get().strip()
                if not aroot:
                    raise ValueError("安卓备份目录不能为空")
                self.cfg["archive_root"] = os.path.normpath(arc)
                self.cfg["scan_roots"] = roots
                self.cfg["exclude"] = exs
                self.cfg["min_size_mb"] = int(float(v_min.get()))
                self.cfg["idle_days"] = int(float(v_idle.get()))
                self.cfg["link_mode"] = v_mode.get()
                self.cfg["auto_scan_on_start"] = bool(v_auto_scan.get())
                self.cfg["confirm_archive"] = bool(v_confirm_a.get())
                self.cfg["archive_verify_after_copy"] = bool(v_verify.get())
                self.cfg["confirm_restore"] = bool(v_confirm_r.get())
                self.cfg["skip_system_paths"] = bool(v_skip_sys.get())
                self.cfg["keep_archive_after_restore"] = bool(v_keep.get())
                self.cfg["show_disk_banner"] = bool(v_disk_banner.get())
                self.cfg["compress_after_archive"] = bool(v_comp.get())
                self.cfg["compress_level"] = levels.get(v_level.get(), 9)
                self.cfg["sevenzip_path"] = (os.path.normpath(v_7z.get().strip())
                                             if v_7z.get().strip() else "")
                self.cfg["cloud_login_mode"] = ("qr" if v_login.get() == "扫码登录"
                                                else "password")
                self.cfg["cloud_auto_refresh"] = bool(v_cauto.get())
                self.cfg["cloud_refresh_seconds"] = max(5, int(float(v_csec.get())))
                self.cfg["drop_provider"] = {"阿里云盘": "ali", "百度网盘": "baidu",
                                             "天翼云盘": "tianyi"}.get(v_drop_provider.get(), "ali")
                self.cfg["archive_auto_cloud"] = bool(v_archive_auto.get())
                self.cfg["archive_cloud_provider"] = {
                    "阿里云盘": "ali", "百度网盘": "baidu",
                    "天翼云盘": "tianyi"}.get(v_archive_provider.get(), "ali")
                cstage = v_cstage.get().strip()
                if not cstage:
                    raise ValueError("云盘压缩临时目录不能为空")
                self.cfg["cloud_compress_staging"] = os.path.normpath(cstage)
                self.cfg["cloud_keep_staged_zip"] = bool(v_keep_czip.get())
                stage = v_stage.get().strip()
                if not stage:
                    raise ValueError("拖入归档的 H 盘临时目录不能为空")
                self.cfg["drop_staging_root"] = os.path.normpath(stage)
                remote = v_drop_remote.get().strip() or "/软件归档/拖入归档"
                if not remote.startswith("/"):
                    raise ValueError("云盘目录要以 / 开头")
                self.cfg["drop_remote_dir"] = remote
                self.cfg["drop_move_to_recycle"] = bool(v_drop_move.get())
                self.cfg["drop_keep_h_zip"] = bool(v_drop_keep.get())
                self.cfg["android_adb_path"] = (os.path.normpath(v_adb.get().strip())
                                                if v_adb.get().strip() else "")
                self.cfg["android_backup_root"] = os.path.normpath(aroot)
                self.cfg["android_backup_apps"] = bool(v_aapps.get())
                self.cfg["android_backup_files"] = bool(v_afiles.get())
                self.cfg["update_source"] = (os.path.normpath(v_upd.get().strip())
                                             if v_upd.get().strip()
                                             else settings.DEFAULT_UPDATE_SOURCE)
                self.cfg["update_auto_check"] = bool(v_uauto.get())
                settings.save(self.cfg)
                self._apply_disk_banner()
                self._refresh_space(force=True)
                self.log("设置已保存，重新扫描生效", "ok")
                close_win()
            except Exception as exc:  # noqa: BLE001
                messagebox.showerror("保存失败", str(exc))

        def close_win():
            try:
                win.grab_release()
            except tk.TclError:
                pass
            self._settings_win = None
            win.destroy()

        def bind_tab_wheel(widget, canvas):
            """页签内滚轮滚动；多行文本框和下拉框保留自己的默认行为。"""
            if isinstance(widget, (tk.Text, tk.Listbox, ttk.Combobox)):
                return
            def on_wheel(event, c=canvas):
                delta = int(getattr(event, "delta", 0) or 0)
                if delta:
                    step = max(1, min(6, abs(delta) // 60))
                    c.yview_scroll(-step if delta > 0 else step, "units")
                return "break"
            widget.bind("<MouseWheel>", on_wheel, add="+")
            for child in widget.winfo_children():
                bind_tab_wheel(child, canvas)

        for frame, canvas in scroll_pairs:
            bind_tab_wheel(frame, canvas)

        win.protocol("WM_DELETE_WINDOW", close_win)

        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=14, pady=(0, 12))
        ttk.Button(bar, text="保存", style="Accent.TButton",
                   command=save_close).pack(side="right")
        ttk.Button(bar, text="取消", command=close_win).pack(side="right", padx=(0, 8))

    def run(self) -> None:
        self.log("归档管家已启动", "ok")
        # 启动握手：更新脚本靠这个标记判断新版本是否真的起来了
        self.root.after(400, updater.mark_started)
        if self.cfg.get("auto_scan_on_start"):
            self.root.after(800, self.do_scan)
        if self.cfg.get("update_auto_check"):
            self.root.after(3000, self.do_update)
        self.root.mainloop()


class SkillCenterWindow:
    """技能工坊：卡片式技能编排中心，所有技能共用同一套自适应设置卡。"""

    INK = "#0b1526"
    INK2 = "#1c3763"
    PAPER = "#f4f6fb"
    PANEL = "#ffffff"
    SOFT = "#f8faff"
    LINE = "#e4e9f4"
    MINT = "#19c6a8"
    BLUE = "#3b6ef0"
    VIOLET = "#7c5cf0"
    AMBER = "#f0a23b"
    DANGER = "#d9534f"
    SLATE = "#6b7a91"

    def __init__(self, master: tk.Misc, cfg: dict, on_saved=None) -> None:
        self.cfg = cfg
        self.on_saved = on_saved
        self._rows: list[dict] = []
        self._meta_by_id: dict[str, dict] = {}
        self._selected_id = ""
        self._option_vars: dict[str, tuple[tk.StringVar, dict[str, str], dict[str, str]]] = {}
        self._seg_refs: dict[str, list[tuple[tk.Button, str]]] = {}
        self._card_ids: list[str] = []

        self.win = tk.Toplevel(master)
        self.win.title("技能工坊 · 归档管家")
        self.win.geometry("1000x720")
        self.win.minsize(900, 620)
        self.win.configure(bg=self.PAPER)
        self.win.transient(master)

        self._build_hero()
        body = tk.Frame(self.win, bg=self.PAPER)
        body.pack(fill="both", expand=True, padx=18, pady=(14, 12))
        self._build_rail(body)
        self._build_detail(body)

        self.footer = tk.Label(
            self.win,
            text="新增技能会自动进入左侧能力清单；配置写入 配置.json 的 skills 字段，无需改界面代码。",
            bg=self.PAPER, fg=self.SLATE, font=(FONT, 8), anchor="w")
        self.footer.pack(fill="x", padx=20, pady=(0, 6))
        if not self.cfg.get("archive_auto_cloud", True):
            tk.Label(self.win, text="提示：当前没有开启「归档自动上云」，归档后技能不会触发。",
                     bg=self.PAPER, fg=WARN, font=(FONT, 9), anchor="w").pack(
                fill="x", padx=20, pady=(0, 4))

        self._refresh()
        self.win.update_idletasks()
        try:
            scale = self.win.winfo_fpixels("1i") / 96.0
            sw = int(self.win.winfo_screenwidth() / scale)
            sh = int(self.win.winfo_screenheight() / scale)
            px = max((sw - 1000) // 2, 8)
            py = max((sh - 720) // 2, 8)
            self.win.geometry(f"1000x720+{px}+{py}")
        except Exception:  # noqa: BLE001
            pass

    # ---------- 外观 ----------
    def _build_hero(self) -> None:
        hero = tk.Frame(self.win, bg=self.INK, height=104)
        hero.pack(fill="x")
        hero.pack_propagate(False)
        self.hero_canvas = tk.Canvas(hero, bg=self.INK, height=104,
                                     highlightthickness=0)
        self.hero_canvas.pack(fill="both", expand=True)
        self.hero_canvas.bind("<Configure>", self._paint_hero)

    def _paint_hero(self, event=None) -> None:
        cv = self.hero_canvas
        cv.delete("all")
        w = max(int(cv.winfo_width()), 900)
        # 用 32 段近似渐变即可；原来每 8px 一条会创建上百个画布项，缩放时拖慢窗口。
        step = max(8, w // 32)
        for x in range(0, w, step):
            t = x / max(w, 1)
            c = "#0b1526" if t < 0.55 else "#12233f"
            cv.create_rectangle(x, 0, min(x + step, w), 104, fill=c, outline=c)
        cv.create_oval(w - 170, -92, w + 35, 115, fill="#16345a", outline="")
        cv.create_oval(w - 78, -8, w + 76, 146, fill=self.MINT, outline="")
        cv.create_line(24, 86, 150, 86, fill=self.MINT, width=3)
        cv.create_text(24, 30, text="技能工坊", anchor="w", fill="#ffffff",
                       font=(FONT, 22, "bold"))
        cv.create_text(24, 63, text="SKILL STUDIO  ·  归档管家的能力编排台",
                       anchor="w", fill="#91a7cd", font=(FONT, 9))
        cv.create_text(w - 28, 28, text="LIVE  /  v" + settings.APP_VERSION,
                       anchor="e", fill="#d8fff8", font=("Consolas", 10, "bold"))

    def _build_rail(self, parent: tk.Frame) -> None:
        rail = tk.Frame(parent, bg=self.PANEL, width=298,
                        highlightbackground=self.LINE, highlightthickness=1)
        rail.pack(side="left", fill="y")
        rail.pack_propagate(False)

        head = tk.Frame(rail, bg=self.PANEL)
        head.pack(fill="x", padx=16, pady=(16, 8))
        tk.Label(head, text="能力清单", bg=self.PANEL, fg=self.INK,
                 font=(FONT, 13, "bold")).pack(side="left")
        self.rail_count = tk.Label(head, text="", bg="#eaf0ff", fg=self.BLUE,
                                   font=(FONT, 8, "bold"), padx=8, pady=2)
        self.rail_count.pack(side="right")

        wrap = tk.Frame(rail, bg=self.PANEL)
        wrap.pack(fill="both", expand=True, padx=(8, 4), pady=(0, 8))
        self.rail_canvas = tk.Canvas(wrap, bg=self.PANEL, highlightthickness=0)
        self.rail_canvas.pack(side="left", fill="both", expand=True)
        self.rail_sb = ttk.Scrollbar(wrap, orient="vertical",
                                     command=self.rail_canvas.yview)
        self.rail_sb.pack(side="right", fill="y")
        self.rail_canvas.configure(yscrollcommand=self.rail_sb.set)
        self.rail_inner = tk.Frame(self.rail_canvas, bg=self.PANEL)
        self._rail_window = self.rail_canvas.create_window(
            (0, 0), window=self.rail_inner, anchor="nw")
        self.rail_inner.bind(
            "<Configure>",
            lambda _e: self.rail_canvas.configure(
                scrollregion=self.rail_canvas.bbox("all")))
        self.rail_canvas.bind(
            "<Configure>",
            lambda e: self.rail_canvas.itemconfigure(self._rail_window,
                                                    width=e.width))
        self._wheel_bind(self.rail_canvas, self.rail_canvas)

        foot = tk.Frame(rail, bg=self.PANEL)
        foot.pack(fill="x", padx=16, pady=(0, 12))
        tk.Label(foot, text="● 自动适配", bg=self.PANEL, fg=self.MINT,
                 font=(FONT, 8)).pack(side="left")
        tk.Label(foot, text="新技能会自动出现", bg=self.PANEL, fg=self.SLATE,
                 font=(FONT, 8)).pack(side="right")

    def _build_detail(self, parent: tk.Frame) -> None:
        right = tk.Frame(parent, bg=self.PAPER)
        right.pack(side="left", fill="both", expand=True, padx=(14, 0))
        self.right = right

        shell = tk.Frame(right, bg=self.PANEL,
                         highlightbackground=self.LINE, highlightthickness=1)
        shell.pack(fill="both", expand=True)
        self.detail_canvas = tk.Canvas(shell, bg=self.PANEL, highlightthickness=0)
        self.detail_canvas.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(shell, orient="vertical",
                           command=self.detail_canvas.yview)
        sb.pack(side="right", fill="y")
        self.detail_canvas.configure(yscrollcommand=sb.set)
        self.detail_inner = tk.Frame(self.detail_canvas, bg=self.PANEL)
        self._detail_window = self.detail_canvas.create_window(
            (0, 0), window=self.detail_inner, anchor="nw")
        self.detail_inner.bind(
            "<Configure>",
            lambda _e: self.detail_canvas.configure(
                scrollregion=self.detail_canvas.bbox("all")))
        self.detail_canvas.bind(
            "<Configure>",
            lambda e: self.detail_canvas.itemconfigure(self._detail_window,
                                                      width=e.width))
        self._wheel_bind(self.detail_canvas, self.detail_canvas)

        hero = tk.Frame(self.detail_inner, bg=self.PANEL)
        hero.pack(fill="x", padx=24, pady=(20, 0))
        self.f_icon = tk.Label(hero, text="◆", bg=self.BLUE, fg="#ffffff",
                               font=(FONT, 20, "bold"), width=3, height=2)
        self.f_icon.pack(side="left", anchor="n")
        meta = tk.Frame(hero, bg=self.PANEL)
        meta.pack(side="left", fill="x", expand=True, padx=(16, 0))
        self.f_badge = tk.Label(meta, text="SKILL 01 / 04", bg=self.PANEL,
                                fg=self.BLUE, font=("Consolas", 9, "bold"),
                                anchor="w")
        self.f_badge.pack(fill="x")
        self.f_title = tk.Label(meta, text="选择一个技能", bg=self.PANEL,
                                fg=self.INK, font=(FONT, 19, "bold"), anchor="w")
        self.f_title.pack(fill="x", pady=(2, 6))
        row = tk.Frame(meta, bg=self.PANEL)
        row.pack(fill="x")
        self.f_trigger = tk.Label(row, text="—", bg="#eaf0ff", fg=self.BLUE,
                                  font=(FONT, 8, "bold"), padx=9, pady=3)
        self.f_trigger.pack(side="left")
        self.f_mode = tk.Label(row, text="可自动触发", bg=self.PANEL,
                               fg=self.SLATE, font=(FONT, 8))
        self.f_mode.pack(side="left", padx=(10, 0))

        self.f_desc = tk.Label(self.detail_inner, text="", bg=self.PANEL,
                               fg=self.SLATE, font=(FONT, 10), justify="left",
                               anchor="w", wraplength=650)
        self.f_desc.pack(fill="x", padx=24, pady=(14, 18))

        line = tk.Frame(self.detail_inner, bg="#edf1f8", height=1)
        line.pack(fill="x", padx=24)

        switch = tk.Frame(self.detail_inner, bg=self.SOFT,
                          highlightbackground=self.LINE, highlightthickness=1)
        switch.pack(fill="x", padx=24, pady=16)
        tk.Label(switch, text="技能开关", bg=self.SOFT, fg=self.INK,
                 font=(FONT, 10, "bold")).pack(side="left", padx=14, pady=12)
        self.f_switch_hint = tk.Label(switch, text="关闭后自动触发与手动执行都会暂停",
                                      bg=self.SOFT, fg=self.SLATE,
                                      font=(FONT, 8))
        self.f_switch_hint.pack(side="left", padx=(10, 0))
        self.v_enabled = tk.BooleanVar(value=True)
        self.toggle = tk.Canvas(switch, width=52, height=28, bg=self.SOFT,
                                highlightthickness=0, cursor="hand2")
        self.toggle.pack(side="right", padx=14)
        self.toggle.bind("<Button-1>", lambda _e: self._toggle_enabled())
        self.f_toggle_text = tk.Label(switch, text="ON", bg=self.SOFT,
                                      fg=self.MINT, font=("Consolas", 9, "bold"))
        self.f_toggle_text.pack(side="right", padx=(0, 8))

        sec = tk.Frame(self.detail_inner, bg=self.PANEL)
        sec.pack(fill="x", padx=24, pady=(0, 12))
        tk.Label(sec, text="参数编排", bg=self.PANEL, fg=self.INK,
                 font=(FONT, 10, "bold")).pack(side="left")
        tk.Label(sec, text="SETTINGS", bg=self.PANEL, fg="#a7b4c9",
                 font=("Consolas", 8)).pack(side="left", padx=(8, 0))
        self.opt_box = tk.Frame(self.detail_inner, bg=self.PANEL)
        self.opt_box.pack(fill="x", padx=24, pady=(0, 18))

        action = tk.Frame(right, bg=self.INK, height=66)
        action.pack(fill="x", pady=(10, 0))
        action.pack_propagate(False)
        self.f_status = tk.Label(action, text="READY · 配置就绪", bg=self.INK,
                                  fg="#8fa6c8", font=(FONT, 9), anchor="w")
        self.f_status.pack(side="left", padx=(16, 10), pady=18)

        self.btn_run = tk.Button(action, text="执行一次", bg=self.MINT,
                                 fg="#06251f", activebackground="#31dfc0",
                                 activeforeground="#06251f", relief="flat", bd=0,
                                 padx=15, pady=8, font=(FONT, 9, "bold"),
                                 cursor="hand2", command=self._run_manual)
        self.btn_run.pack_forget()

        self.btn_save = tk.Button(action, text="保存配置", bg=self.BLUE,
                                  fg="#ffffff", activebackground="#5786ff",
                                  activeforeground="#ffffff", relief="flat", bd=0,
                                  padx=16, pady=8, font=(FONT, 9, "bold"),
                                  cursor="hand2", command=self._save)
        self.btn_save.pack(side="right", padx=(8, 16), pady=12)
        tk.Button(action, text="关闭", bg=self.INK, fg="#9fb0cc",
                  activebackground="#172b49", activeforeground="#ffffff",
                  relief="flat", bd=0, padx=12, pady=8, font=(FONT, 9),
                  cursor="hand2", command=self.win.destroy).pack(
            side="right", padx=(0, 4), pady=12)
        tk.Button(action, text="刷新", bg=self.INK, fg="#9fb0cc",
                  activebackground="#172b49", activeforeground="#ffffff",
                  relief="flat", bd=0, padx=12, pady=8, font=(FONT, 9),
                  cursor="hand2", command=self._refresh).pack(
            side="right", padx=(0, 4), pady=12)
        self.win.bind("<Escape>", lambda _e: self.win.destroy())

    def _toggle_enabled(self) -> None:
        self.v_enabled.set(not bool(self.v_enabled.get()))
        self._paint_toggle()

    def _paint_toggle(self) -> None:
        self.toggle.delete("all")
        on = bool(self.v_enabled.get())
        track = self.MINT if on else "#ced7e6"
        self.toggle.create_oval(0, 2, 24, 26, fill=track, outline=track)
        self.toggle.create_oval(28, 2, 52, 26, fill=track, outline=track)
        self.toggle.create_rectangle(12, 2, 40, 26, fill=track, outline=track)
        knob_x = 27 if on else 3
        self.toggle.create_oval(knob_x, 4, knob_x + 20, 24,
                               fill="#ffffff", outline="#ffffff")
        self.f_toggle_text.configure(text="ON" if on else "OFF",
                                     fg=self.MINT if on else self.SLATE)

    # ---------- 数据 ----------
    def _refresh(self) -> None:
        keep = self._selected_id
        self._rows = skills.list_skills(self.cfg)
        self._meta_by_id = {str(r["id"]): r for r in self._rows}
        ids = [str(r["id"]) for r in self._rows]
        if keep not in ids:
            self._selected_id = ids[0] if ids else ""
        enabled = sum(1 for r in self._rows if r.get("enabled"))
        self.rail_count.configure(text=f"{enabled}/{len(self._rows)} 启用")
        self._render_rail()
        self._show_selected()

    def _render_rail(self) -> None:
        for w in self.rail_inner.winfo_children():
            w.destroy()
        colors = [self.BLUE, self.VIOLET, self.MINT, self.AMBER]
        for idx, row in enumerate(self._rows):
            sid = str(row["id"])
            selected = sid == self._selected_id
            card = tk.Frame(
                self.rail_inner,
                bg="#eef3ff" if selected else self.PANEL,
                highlightbackground=self.BLUE if selected else self.LINE,
                highlightthickness=1)
            card.pack(fill="x", padx=4, pady=5)
            stripe = tk.Frame(card, bg=colors[idx % len(colors)], width=4)
            stripe.pack(side="left", fill="y")
            inner = tk.Frame(card, bg=card.cget("bg"))
            inner.pack(side="left", fill="x", expand=True, padx=10, pady=9)

            top = tk.Frame(inner, bg=card.cget("bg"))
            top.pack(fill="x")
            icon = tk.Label(top, text=(str(row.get("name") or sid)[:1]),
                            bg=colors[idx % len(colors)], fg="#ffffff",
                            font=(FONT, 10, "bold"), width=2, height=1)
            icon.pack(side="left")
            name = tk.Label(top, text=str(row.get("name") or sid),
                            bg=card.cget("bg"), fg=self.INK,
                            font=(FONT, 10, "bold"), anchor="w")
            name.pack(side="left", fill="x", expand=True, padx=(8, 0))
            dot = tk.Label(top, text="●", bg=card.cget("bg"),
                           fg=self.MINT if row.get("enabled") else "#b9c3d4",
                           font=(FONT, 8))
            dot.pack(side="right")

            bottom = tk.Frame(inner, bg=card.cget("bg"))
            bottom.pack(fill="x", pady=(5, 0))
            trig = str(row.get("trigger") or "手动")
            tk.Label(bottom, text=trig, bg=card.cget("bg"), fg=self.SLATE,
                     font=(FONT, 8), anchor="w").pack(side="left")
            tk.Label(bottom, text="已启用" if row.get("enabled") else "已停用",
                     bg=card.cget("bg"),
                     fg=self.MINT if row.get("enabled") else self.SLATE,
                     font=(FONT, 8)).pack(side="right")

            self._bind_card(card, sid)
            self._wheel_bind(card, self.rail_canvas)

    def _bind_card(self, widget: tk.Misc, sid: str) -> None:
        widget.bind("<Button-1>", lambda _e, s=sid: self._select(s))
        for child in widget.winfo_children():
            self._bind_card(child, sid)

    def _select(self, sid: str) -> None:
        if sid == self._selected_id:
            return
        self._selected_id = sid
        self._render_rail()
        self._show_selected()

    def _show_selected(self) -> None:
        sid = self._selected_id
        meta = self._meta_by_id.get(sid)
        if not meta:
            return
        state = meta.get("state") or {}
        colors = [self.BLUE, self.VIOLET, self.MINT, self.AMBER]
        idx = [str(r["id"]) for r in self._rows].index(sid) if sid in [str(r["id"]) for r in self._rows] else 0
        accent = colors[idx % len(colors)]
        self.f_icon.configure(text=(str(meta.get("name") or sid)[:1]), bg=accent)
        self.f_badge.configure(text=f"SKILL {idx + 1:02d} / {len(self._rows):02d}",
                               fg=accent)
        self.f_title.configure(text=str(meta.get("name") or sid))
        self.f_trigger.configure(text=str(meta.get("trigger") or "手动"),
                                 bg=self._tint(accent), fg=accent)
        self.f_mode.configure(
            text="可手动执行" if meta.get("manual_handler") else "可自动触发")
        self.f_desc.configure(text=str(meta.get("description") or "暂无说明"))
        self.v_enabled.set(bool(state.get("enabled", True)))
        self._paint_toggle()

        for w in self.opt_box.winfo_children():
            w.destroy()
        self._option_vars = {}
        self._seg_refs = {}
        opts = meta.get("options") or []
        if not opts:
            empty = tk.Frame(self.opt_box, bg=self.SOFT,
                             highlightbackground=self.LINE, highlightthickness=1)
            empty.pack(fill="x", pady=4)
            tk.Label(empty, text="◇  这个技能没有可调参数", bg=self.SOFT,
                     fg=self.SLATE, font=(FONT, 9), pady=16).pack(fill="x")
        for n, opt in enumerate(opts, 1):
            self._build_option_card(n, opt, state)

        if meta.get("manual_handler"):
            self.btn_run.configure(text=str(meta.get("manual_label") or "执行一次"))
            if not self.btn_run.winfo_manager():
                self.btn_run.pack(side="left", padx=(0, 8), pady=12)
        else:
            self.btn_run.pack_forget()
        self.f_status.configure(text="READY · 配置就绪", fg="#8fa6c8")

    def _build_option_card(self, n: int, opt: dict, state: dict) -> None:
        key = str(opt["key"])
        card = tk.Frame(self.opt_box, bg=self.SOFT,
                        highlightbackground=self.LINE, highlightthickness=1)
        card.pack(fill="x", pady=5)
        top = tk.Frame(card, bg=self.SOFT)
        top.pack(fill="x", padx=12, pady=(10, 6))
        tk.Label(top, text=f"{n:02d}", bg=self.SOFT, fg="#a7b4c9",
                 font=("Consolas", 9, "bold")).pack(side="left")
        tk.Label(top, text=str(opt.get("label") or key), bg=self.SOFT,
                 fg=self.INK, font=(FONT, 9, "bold")).pack(side="left", padx=(8, 0))
        self._seg_refs[key] = []

        values = list(opt.get("values") or [])
        if not values:
            tk.Label(top, text="默认", bg=self._tint(self.BLUE), fg=self.BLUE,
                     font=(FONT, 8), padx=8).pack(side="right")
            return
        label_to_value = {str(label): str(value) for value, label in values}
        value_to_label = {str(value): str(label) for value, label in values}
        default = str(state.get(key, opt.get("default")))
        var = tk.StringVar(value=value_to_label.get(default, default))
        self._option_vars[key] = (var, label_to_value, value_to_label)

        seg = tk.Frame(card, bg=self.SOFT)
        seg.pack(fill="x", padx=12, pady=(0, 10))
        for value, label in values:
            btn = tk.Button(seg, text=str(label), relief="flat", bd=0,
                            font=(FONT, 9), padx=10, pady=6, cursor="hand2",
                            command=lambda k=key, v=str(value): self._choose(k, v))
            btn.pack(side="left", padx=(0, 6))
            self._seg_refs[key].append((btn, str(value)))
        self._paint_segments(key)
        self._wheel_bind(card, self.detail_canvas)

    def _choose(self, key: str, value: str) -> None:
        if key not in self._option_vars:
            return
        var = self._option_vars[key][0]
        var.set(self._option_vars[key][2].get(value, value))
        self._paint_segments(key)

    def _paint_segments(self, key: str) -> None:
        if key not in self._option_vars:
            return
        var = self._option_vars[key][0]
        current = self._option_vars[key][1].get(var.get(), var.get())
        for btn, value in self._seg_refs.get(key, []):
            chosen = value == current
            btn.configure(
                bg=self.BLUE if chosen else "#ffffff",
                fg="#ffffff" if chosen else "#4a5a72",
                activebackground=self.BLUE if chosen else "#eef3ff",
                activeforeground="#ffffff" if chosen else self.INK,
                highlightbackground=self.LINE,
                highlightthickness=0 if chosen else 1)

    def _tint(self, color: str) -> str:
        return {"#3b6ef0": "#eaf0ff", "#7c5cf0": "#f0ecff",
                "#19c6a8": "#e8fbf7", "#f0a23b": "#fff5e8"}.get(color, "#eef3ff")

    def _wheel_bind(self, widget: tk.Misc, canvas: tk.Canvas) -> None:
        def _on_wheel(event):
            delta = int(getattr(event, "delta", 0) or 0)
            if delta:
                canvas.yview_scroll(-1 if delta > 0 else 1, "units")
            return "break"

        widget.bind("<MouseWheel>", _on_wheel, add="+")
        for child in widget.winfo_children():
            self._wheel_bind(child, canvas)

    # ---------- 操作 ----------
    def _values(self) -> dict:
        out = {}
        for key, (var, label_to_value, _) in self._option_vars.items():
            out[key] = label_to_value.get(var.get(), var.get())
        return out

    def _run_manual(self) -> None:
        sid = self._selected_id
        meta = self._meta_by_id.get(sid) or {}
        if not sid or not meta.get("manual_handler"):
            self.f_status.configure(text="先选择一个支持手动执行的技能", fg=self.AMBER)
            return
        values = self._values()
        self.btn_run.configure(state="disabled", text="执行中…")
        self.f_status.configure(text="RUNNING · 正在执行，请稍候", fg="#d8fff8")
        logs = []

        def cb(msg, _level="") -> None:
            logs.append(str(msg))

        def work() -> None:
            try:
                result = skills.run_manual(sid, self.cfg, values, cb)
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "msg": str(exc)}
            try:
                self.win.after(0, lambda: finish(result))
            except Exception:  # noqa: BLE001
                pass

        def finish(result: dict) -> None:
            try:
                self.btn_run.configure(
                    state="normal",
                    text=str(meta.get("manual_label") or "执行一次"))
            except Exception:  # noqa: BLE001
                pass
            ok = bool(result.get("ok"))
            msg = str(result.get("msg") or "执行完成").replace("\n", " · ")
            tail = logs[-1] if logs else ""
            text = f"{'DONE' if ok else 'CHECK'} · {msg}"
            if tail and tail not in text:
                text += f"  ·  {tail}"
            self.f_status.configure(text=text[:110], fg="#d8fff8" if ok else "#ffd59b")

        threading.Thread(target=work, daemon=True).start()

    def _save(self) -> None:
        sid = self._selected_id
        if not sid:
            self.f_status.configure(text="先选择一个技能", fg=self.AMBER)
            return
        try:
            skills.set_state(self.cfg, sid, bool(self.v_enabled.get()), self._values())
            settings.save(self.cfg)
            self._refresh()
            if self.on_saved:
                self.on_saved()
            self.f_status.configure(text="SAVED · 配置已保存", fg=self.MINT)
        except Exception as exc:  # noqa: BLE001
            self.f_status.configure(text=f"ERROR · {exc}"[:110], fg="#ffb4ae")

def main() -> None:
    App().run()


if __name__ == "__main__":
    main()

