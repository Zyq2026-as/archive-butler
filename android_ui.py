"""归档管家 - 安卓设备窗口（USB 备份应用安装包与公共目录）。"""
from __future__ import annotations

import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from core import android, settings

BG = "#f4f5f7"
CARD = "#ffffff"
BORDER = "#e3e5e9"
TEXT = "#1f2329"
MUTED = "#6b7280"
OKG = "#16a34a"
WARN = "#d97706"
ERR = "#dc2626"
FONT = "Microsoft YaHei UI"


class AndroidWindow:
    def __init__(self, master: tk.Misc) -> None:
        self.master = master
        self.devices: list[dict] = []
        self.apps: dict[str, dict] = {}
        self.win = tk.Toplevel(master)
        self.win.title("归档管家 · 安卓设备")
        self.win.geometry("920x640")
        self.win.minsize(820, 540)
        self.win.configure(bg=BG)
        self.win.transient(master)
        self._build()
        self.win.update_idletasks()
        try:
            x = master.winfo_rootx() + max((master.winfo_width() - 920) // 2, 0)
            y = master.winfo_rooty() + max((master.winfo_height() - 640) // 2, 0)
            self.win.geometry(f"920x640+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass
        self.refresh_devices()

    def _build(self) -> None:
        head = tk.Frame(self.win, bg=BG)
        head.pack(fill="x", padx=16, pady=(12, 6))
        tk.Label(head, text="安卓设备", bg=BG, fg=TEXT,
                 font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text="USB 备份安装包与公共目录；只读设备，不改手机数据",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack(side="left", padx=(10, 0), pady=(4, 0))
        self.lbl_status = tk.Label(head, text="正在查找设备…", bg=BG, fg=MUTED,
                                   font=(FONT, 9))
        self.lbl_status.pack(side="right")

        bar = tk.Frame(self.win, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        bar.pack(fill="x", padx=16, pady=(0, 8), ipady=4)
        tk.Label(bar, text="设备", bg=CARD, fg=TEXT, font=(FONT, 10)).pack(side="left", padx=(12, 4))
        self.dev = ttk.Combobox(bar, state="readonly", width=34)
        self.dev.pack(side="left", pady=6)
        self.dev.bind("<<ComboboxSelected>>", lambda _e: self._on_device())
        ttk.Button(bar, text="刷新设备", command=self.refresh_devices).pack(
            side="left", padx=(8, 0))
        self.lbl_dev = tk.Label(bar, text="", bg=CARD, fg=MUTED, font=(FONT, 9))
        self.lbl_dev.pack(side="left", padx=(12, 0))

        self.nb = ttk.Notebook(self.win)

        # 应用页
        tab_app = tk.Frame(self.nb, bg=CARD)
        self.nb.add(tab_app, text="应用安装包")
        table = tk.Frame(tab_app, bg=CARD)
        table.pack(fill="both", expand=True, padx=8, pady=8)
        table.grid_rowconfigure(0, weight=1)
        table.grid_columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=("pkg", "apk"), show="headings",
                                 selectmode="extended")
        self.tree.heading("pkg", text="包名")
        self.tree.heading("apk", text="APK 路径")
        self.tree.column("pkg", width=280, minwidth=180, anchor="w")
        self.tree.column("apk", width=560, minwidth=260, anchor="w")
        vsb = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        hsb = ttk.Scrollbar(table, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns", padx=(6, 0))
        hsb.grid(row=1, column=0, sticky="ew", pady=(6, 0))

        def _wheel(event) -> str:
            step = max(1, abs(int(event.delta)) // 120) * 3
            direction = -1 if event.delta > 0 else 1
            if event.state & 0x0001:
                self.tree.xview_scroll(direction * step, "units")
            else:
                self.tree.yview_scroll(direction * step, "units")
            return "break"
        self.tree.bind("<MouseWheel>", _wheel, add="+")

        # 文件页
        tab_file = tk.Frame(self.nb, bg=CARD)
        self.nb.add(tab_file, text="公共目录")
        row = tk.Frame(tab_file, bg=CARD)
        row.pack(fill="x", padx=10, pady=(12, 4))
        tk.Label(row, text="设备路径", bg=CARD, fg=TEXT, font=(FONT, 10)).pack(side="left")
        self.path = tk.StringVar(value="/sdcard/DCIM")
        ttk.Entry(row, textvariable=self.path, width=58).pack(side="left", padx=(8, 0))
        presets = [
            ("相册", "/sdcard/DCIM"), ("图片", "/sdcard/Pictures"),
            ("下载", "/sdcard/Download"), ("文档", "/sdcard/Documents"),
            ("视频", "/sdcard/Movies"), ("音乐", "/sdcard/Music"),
        ]
        prow = tk.Frame(tab_file, bg=CARD)
        prow.pack(fill="x", padx=10, pady=(4, 6))
        for text, p in presets:
            ttk.Button(prow, text=text, command=lambda v=p: self.path.set(v)).pack(
                side="left", padx=(0, 6))
        tk.Label(tab_file, text="只允许 /sdcard 和 /storage/emulated/0 下的公共目录；"
                                "/data、/system 不处理。备份会拉取到 H 盘后压成 zip。",
                 bg=CARD, fg=MUTED, font=(FONT, 8), justify="left").pack(
            anchor="w", padx=12, pady=(0, 8))

        log = tk.Text(self.win, height=5, bg=CARD, fg=MUTED, bd=0,
                      font=(FONT, 9), wrap="word", state="disabled")
        log_wrap = tk.Frame(self.win, bg=CARD)
        log_wrap.pack(side="bottom", fill="x", padx=16, pady=(0, 10))
        log.pack(in_=log_wrap, side="left", fill="both", expand=True)
        log_sb = ttk.Scrollbar(log_wrap, orient="vertical", command=log.yview)
        log.configure(yscrollcommand=log_sb.set)
        log_sb.pack(side="right", fill="y")
        log.tag_configure("ok", foreground=OKG)
        log.tag_configure("err", foreground=ERR)
        log.tag_configure("warn", foreground=WARN)
        self.log = log

        btnbar = tk.Frame(self.win, bg=BG)
        btnbar.pack(side="bottom", fill="x", padx=16, pady=(0, 6))
        ttk.Button(btnbar, text="刷新应用列表", command=self.refresh_apps).pack(side="left")
        ttk.Button(btnbar, text="备份选中应用", command=self.backup_apps).pack(
            side="left", padx=(6, 0))
        ttk.Button(btnbar, text="备份此目录", command=self.backup_files).pack(
            side="right")
        ttk.Button(btnbar, text="从归档安装", command=self.install_archive).pack(
            side="right", padx=(0, 6))
        ttk.Button(btnbar, text="安装本地 APK", command=self.install_local).pack(
            side="right", padx=(0, 6))
        ttk.Button(btnbar, text="打开归档目录", command=self.open_dir).pack(
            side="right", padx=(0, 6))
        self.nb.pack(fill="both", expand=True, padx=16, pady=(0, 6))

    def _log(self, msg: str, tag: str = "") -> None:
        self.log.configure(state="normal")
        try:
            if int(self.log.index("end-1c").split(".")[0]) > 600:
                self.log.delete("1.0", "101.0")
        except (tk.TclError, ValueError):
            pass
        self.log.insert("end", msg.rstrip() + "\n", tag or "")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _selected_serial(self) -> str:
        idx = self.dev.current()
        return self.devices[idx]["serial"] if 0 <= idx < len(self.devices) else ""

    def refresh_devices(self) -> None:
        self.lbl_status.configure(text="正在查找设备…")

        def work() -> None:
            ds = android.devices()
            try:
                self.win.after(0, lambda: self._apply_devices(ds))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    def _apply_devices(self, ds: list[dict]) -> None:
        self.devices = ds
        names = [f"{d.get('model') or d['serial']}  ({d['serial']})" for d in ds]
        self.dev["values"] = names
        if names:
            self.dev.current(0)
            self._on_device()
        else:
            self.lbl_status.configure(text="未发现设备")
            self.lbl_dev.configure(text="请用 USB 连接并打开开发者选项/USB 调试")
            self._log("未发现安卓设备", "err")

    def _on_device(self) -> None:
        serial = self._selected_serial()
        if not serial:
            return
        self.lbl_status.configure(text="正在读取设备信息…")

        def work() -> None:
            info = android.device_info(serial)
            try:
                self.win.after(0, lambda: self._apply_info(info))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    def _apply_info(self, info: dict) -> None:
        bits = (info.get("storage") or "").split()
        storage = ""
        if len(bits) >= 4:
            storage = f"  {bits[1]} 总 / {bits[3]} 可用"
        self.lbl_dev.configure(
            text=f"{info.get('brand', '')} {info.get('model', '')}  "
                 f"Android {info.get('version', '')}{storage}")
        self.lbl_status.configure(text="设备就绪")
        self.refresh_apps()

    def refresh_apps(self) -> None:
        serial = self._selected_serial()
        if not serial:
            return
        self.lbl_status.configure(text="正在读取应用…")

        def work() -> None:
            apps = android.list_apps(serial)
            try:
                self.win.after(0, lambda: self._apply_apps(apps))
            except Exception:  # noqa: BLE001
                pass

        threading.Thread(target=work, daemon=True).start()

    def _apply_apps(self, apps: list[dict]) -> None:
        self.tree.delete(*self.tree.get_children())
        self.apps = {}
        for a in apps:
            iid = self.tree.insert("", "end", values=(a["package"], a["apk"]))
            self.apps[iid] = a
        self.lbl_status.configure(text=f"共 {len(apps)} 个第三方应用")

    def backup_apps(self) -> None:
        if not settings.load().get("android_backup_apps", True):
            messagebox.showinfo("已关闭", "设置里关闭了“允许备份应用 APK”，请先在设置中心打开。")
            return
        serial = self._selected_serial()
        if not serial:
            messagebox.showwarning("没有设备", "请先连接安卓设备")
            return
        ids = self.tree.selection()
        if not ids:
            messagebox.showinfo("未选择", "在列表里选中一个或多个应用（Ctrl 可多选）")
            return
        pkgs = [self.apps[i]["package"] for i in ids]
        if not messagebox.askyesno("确认", f"备份 {len(pkgs)} 个应用安装包到 H 盘？\n"
                                          "只备份 APK，不包含应用数据。"):
            return
        self._log(f"开始备份 {len(pkgs)} 个应用…", "warn")

        def cb(m: str) -> None:
            self.win.after(0, lambda: self._log(m))

        def work() -> None:
            ok = 0
            for pkg in pkgs:
                r, msg = android.backup_app(serial, pkg, cb)
                self.win.after(0, lambda p=pkg, r=r, msg=msg: self._log(
                    f"{p}：{msg}", "ok" if r else "err"))
                ok += 1 if r else 0
            self.win.after(0, lambda: self.lbl_status.configure(
                text=f"备份完成：成功 {ok}/{len(pkgs)}"))

        threading.Thread(target=work, daemon=True).start()

    def backup_files(self) -> None:
        if not settings.load().get("android_backup_files", True):
            messagebox.showinfo("已关闭", "设置里关闭了“允许备份公共目录文件”，请先在设置中心打开。")
            return
        serial = self._selected_serial()
        if not serial:
            messagebox.showwarning("没有设备", "请先连接安卓设备")
            return
        remote = self.path.get().strip()
        if not messagebox.askyesno("确认", f"备份设备目录 {remote} 到 H 盘？\n"
                                          "目录可能很大，请保持 USB 连接。"):
            return
        self._log(f"开始备份 {remote} …", "warn")

        def cb(m: str) -> None:
            self.win.after(0, lambda: self._log(m))

        def work() -> None:
            r, msg = android.backup_dir(serial, remote, cb)
            self.win.after(0, lambda: self._log(msg, "ok" if r else "err"))
            self.win.after(0, lambda: self.lbl_status.configure(
                text="目录备份完成" if r else "目录备份失败"))

        threading.Thread(target=work, daemon=True).start()

    def install_local(self) -> None:
        serial = self._selected_serial()
        if not serial:
            messagebox.showwarning("没有设备", "请先连接安卓设备")
            return
        f = filedialog.askopenfilename(title="选择要安装的 APK",
                                       initialdir=os.path.join(android.backup_root(), "应用"),
                                       filetypes=[("Android 安装包", "*.apk")])
        if not f:
            return
        self._do_install(serial, f, False)

    def install_archive(self) -> None:
        serial = self._selected_serial()
        if not serial:
            messagebox.showwarning("没有设备", "请先连接安卓设备")
            return
        f = filedialog.askopenfilename(title="选择应用备份 zip",
                                       initialdir=os.path.join(android.backup_root(), "应用"),
                                       filetypes=[("应用备份", "*.zip")])
        if not f:
            return
        self._do_install(serial, f, True)

    def _do_install(self, serial: str, path: str, from_archive: bool) -> None:
        if not messagebox.askyesno("确认安装",
                                   f"把这个备份安装到设备？\n{path}\n\n"
                                   "覆盖安装会保留应用数据；系统限制的应用可能失败。"):
            return
        self.lbl_status.configure(text="正在安装…")
        self._log("安装开始：" + os.path.basename(path), "warn")

        def cb(m: str) -> None:
            self.win.after(0, lambda: self._log(m))

        def work() -> None:
            r, msg = (android.install_archive(serial, path, cb)
                      if from_archive else android.install_apk(serial, path, cb))
            self.win.after(0, lambda: self._log(msg, "ok" if r else "err"))
            self.win.after(0, lambda: self.lbl_status.configure(
                text="安装完成" if r else "安装失败"))

        threading.Thread(target=work, daemon=True).start()

    def open_dir(self) -> None:
        try:
            os.makedirs(android.backup_root(), exist_ok=True)
            os.startfile(android.backup_root())
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc))

