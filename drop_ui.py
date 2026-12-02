"""拖入归档确认窗口：设置 → 确认归档。"""
from __future__ import annotations

import os
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

BG = "#f4f5f7"
CARD = "#ffffff"
TEXT = "#1f2329"
MUTED = "#6b7280"
FONT = "Microsoft YaHei UI"


class DropArchiveDialog:
    def __init__(self, master: tk.Misc, paths: list[str], cfg: dict, on_start) -> None:
        self.paths = paths
        self.cfg = cfg
        self.on_start = on_start

        self.win = tk.Toplevel(master)
        self.win.title("拖入归档 · 设置与确认")
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        w = max(600, min(700, sw - 40))
        h = max(560, min(720, sh - 80))
        self._w = w
        self.win.geometry(f"{w}x{h}")
        self.win.minsize(600, 560)
        self.win.configure(bg=BG)
        self.win.transient(master)
        self.win.protocol("WM_DELETE_WINDOW", self.win.destroy)

        # 底部按钮栏先 pack，保证窗口再矮也不会把“确认归档”挤掉
        self.bar = tk.Frame(self.win, bg=BG)
        self.bar.pack(side="bottom", fill="x", padx=18, pady=10)
        self.btn_cancel = ttk.Button(self.bar, text="取消", command=self.win.destroy)
        self.btn_cancel.pack(side="left")
        self.btn_confirm = ttk.Button(self.bar, text="确认归档", command=self._commit)
        self.btn_next = ttk.Button(self.bar, text="下一步：确认归档",
                                   command=self._show_confirm)
        self.btn_back = ttk.Button(self.bar, text="返回修改", command=self._show_settings)

        self.page_host = tk.Frame(self.win, bg=BG)
        self.page_host.pack(fill="both", expand=True, padx=18, pady=(12, 0))

        self.settings_page = tk.Frame(self.page_host, bg=BG)
        self.confirm_page = tk.Frame(self.page_host, bg=BG)

        self._build_settings_page()
        self._build_confirm_page()
        self._show_settings()

        self.win.update_idletasks()
        try:
            px = master.winfo_rootx() + max((master.winfo_width() - w) // 2, 0)
            py = master.winfo_rooty() + max((master.winfo_height() - h) // 2, 0)
            self.win.geometry(f"{w}x{h}+{px}+{py}")
        except Exception:  # noqa: BLE001
            pass
        # 强制置前，避免确认窗躲在主窗口后面
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.attributes("-topmost", True)
            self.win.after(350, self._drop_topmost)
            self.win.focus_force()
            self.win.grab_set()
        except Exception:  # noqa: BLE001
            pass

    def _build_settings_page(self) -> None:
        tk.Label(self.settings_page, text="第 1 步：归档设置", bg=BG, fg=TEXT,
                 font=(FONT, 14, "bold")).pack(anchor="w", pady=(0, 2))
        tk.Label(self.settings_page,
                 text="先定位主程序，再按下面的设置复制/压缩/上传。设置完点底部“下一步：确认归档”。",
                 bg=BG, fg=MUTED, font=(FONT, 9), justify="left").pack(anchor="w", pady=(0, 8))

        # 设置页可滚动，小屏也能看到全部选项
        scroll_wrap = tk.Frame(self.settings_page, bg=BG)
        scroll_wrap.pack(fill="both", expand=True)
        self.settings_canvas = tk.Canvas(scroll_wrap, bg=BG, highlightthickness=0)
        vsb = ttk.Scrollbar(scroll_wrap, orient="vertical",
                            command=self.settings_canvas.yview)
        self.settings_canvas.configure(yscrollcommand=vsb.set)
        self.settings_canvas.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.settings_inner = tk.Frame(self.settings_canvas, bg=BG)
        self.settings_window = self.settings_canvas.create_window(
            (0, 0), window=self.settings_inner, anchor="nw")
        self.settings_inner.bind(
            "<Configure>",
            lambda _e: self.settings_canvas.configure(
                scrollregion=self.settings_canvas.bbox("all")))
        self.settings_canvas.bind(
            "<Configure>",
            lambda e: self.settings_canvas.itemconfigure(self.settings_window,
                                                          width=e.width))

        inner = self.settings_inner

        # 待归档清单
        box = tk.Frame(inner, bg=CARD, highlightbackground="#e3e5e9",
                       highlightthickness=1)
        box.pack(fill="x", pady=(0, 8))
        tk.Label(box, text=f"待归档 {len(self.paths)} 项", bg=CARD, fg=TEXT,
                 font=(FONT, 10, "bold")).pack(anchor="w", padx=12, pady=(8, 4))
        list_wrap = tk.Frame(box, bg=CARD)
        list_wrap.pack(fill="x", padx=12, pady=(0, 10))
        self.lb = tk.Listbox(list_wrap, bg=CARD, fg=TEXT, font=(FONT, 9), bd=0,
                             height=4, highlightthickness=0, activestyle="none")
        sb = ttk.Scrollbar(list_wrap, orient="vertical", command=self.lb.yview)
        xsb = ttk.Scrollbar(list_wrap, orient="horizontal", command=self.lb.xview)
        self.lb.configure(yscrollcommand=sb.set, xscrollcommand=xsb.set)
        self.lb.grid(row=0, column=0, sticky="nsew")
        sb.grid(row=0, column=1, sticky="ns")
        xsb.grid(row=1, column=0, sticky="ew")
        list_wrap.rowconfigure(0, weight=1)
        list_wrap.columnconfigure(0, weight=1)
        for p in self.paths:
            try:
                label = "文件夹" if os.path.isdir(p) else "文件"
            except OSError:
                label = "?"
            self.lb.insert("end", f"[{label}] {p}")

        form = tk.Frame(inner, bg=BG)
        form.pack(fill="x")

        # 1. 本地归档目录
        tk.Label(form, text="1. 本地归档目录", bg=BG, fg=TEXT,
                 font=(FONT, 10, "bold")).grid(row=0, column=0, columnspan=3,
                                               sticky="w", pady=(4, 2))
        self.v_local_dir = tk.StringVar(
            value=str(self.cfg.get("drop_local_dir")
                      or os.path.join(str(self.cfg.get("archive_root") or str(Path.home() / "SoftwareArchive")),
                                      "拖入归档")))
        tk.Entry(form, textvariable=self.v_local_dir, font=(FONT, 9)).grid(
            row=1, column=0, columnspan=2, sticky="ew", pady=2)
        ttk.Button(form, text="浏览", command=self._browse_local, width=6).grid(
            row=1, column=2, sticky="w", padx=(6, 0), pady=2)
        self.v_local_keep = tk.BooleanVar(
            value=bool(self.cfg.get("drop_local_keep", False)))
        self.cb_local_keep = ttk.Checkbutton(
            form, text="上传云盘成功后，本地再保留一份归档包",
            variable=self.v_local_keep)
        self.cb_local_keep.grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 6))

        # 2. 云盘
        tk.Label(form, text="2. 上传云盘", bg=BG, fg=TEXT,
                 font=(FONT, 10, "bold")).grid(row=3, column=0, columnspan=3,
                                               sticky="w", pady=(4, 2))
        self.v_cloud = tk.BooleanVar(value=bool(self.cfg.get("drop_cloud_enabled", True)))
        ttk.Checkbutton(form, text="上传到云盘（不勾选则只保存到本地归档目录）",
                        variable=self.v_cloud, command=self._sync_cloud).grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(0, 2))
        cloud_row = tk.Frame(form, bg=BG)
        cloud_row.grid(row=5, column=0, columnspan=3, sticky="ew", pady=2)
        tk.Label(cloud_row, text="云盘", bg=BG, fg=TEXT, font=(FONT, 9)).pack(side="left")
        self.v_provider = tk.StringVar(
            value={"ali": "阿里云盘", "baidu": "百度网盘",
                   "tianyi": "天翼云盘"}.get(
                       self.cfg.get("drop_provider", "ali"), "阿里云盘"))
        self.cb_provider = ttk.Combobox(
            cloud_row, textvariable=self.v_provider, state="readonly",
            values=["阿里云盘", "百度网盘", "天翼云盘"], width=12)
        self.cb_provider.pack(side="left", padx=(6, 12))
        tk.Label(cloud_row, text="云盘目录", bg=BG, fg=TEXT,
                 font=(FONT, 9)).pack(side="left")
        self.v_remote_dir = tk.StringVar(
            value=str(self.cfg.get("drop_remote_dir") or "/软件归档/拖入归档"))
        self.ent_remote = tk.Entry(cloud_row, textvariable=self.v_remote_dir, font=(FONT, 9))
        self.ent_remote.pack(side="left", fill="x", expand=True, padx=(6, 0))

        # 3. 压缩
        tk.Label(form, text="3. 压缩方式", bg=BG, fg=TEXT,
                 font=(FONT, 10, "bold")).grid(row=6, column=0, columnspan=3,
                                               sticky="w", pady=(6, 2))
        self.v_compress = tk.StringVar(value=self._compress_label(
            int(self.cfg.get("drop_compress_level", 9) or 9)))
        ttk.Combobox(form, textvariable=self.v_compress, state="readonly",
                     values=["7z 极限压缩（9级）", "7z 快速压缩（1级）",
                             "不压缩（仅单文件）"], width=24).grid(
            row=7, column=0, sticky="w", pady=2)
        tk.Label(form, text="目录不能原样上传；选“不压缩”时会自动改用快速压缩。",
                 bg=BG, fg=MUTED, font=(FONT, 8)).grid(
            row=7, column=1, columnspan=2, sticky="w", padx=(8, 0))

        # 4. 原件处理
        tk.Label(form, text="4. 上传成功后", bg=BG, fg=TEXT,
                 font=(FONT, 10, "bold")).grid(row=8, column=0, columnspan=3,
                                               sticky="w", pady=(6, 2))
        self.v_move = tk.BooleanVar(value=bool(self.cfg.get("drop_move_to_recycle", True)))
        self.v_keep = tk.BooleanVar(value=bool(self.cfg.get("drop_keep_h_zip", False)))
        ttk.Checkbutton(form, text="把本地原件移入回收站（快捷方式只移动快捷方式本身）",
                        variable=self.v_move).grid(row=9, column=0, columnspan=3,
                                                   sticky="w", pady=1)
        ttk.Checkbutton(form, text="保留 H 盘临时压缩包",
                        variable=self.v_keep).grid(row=10, column=0, columnspan=3,
                                                   sticky="w", pady=1)
        tk.Label(form,
                 text="主程序目录、exe 和程序子目录默认保留；默认移入回收站，不永久删除。",
                 bg=BG, fg=MUTED, font=(FONT, 8)).grid(
            row=11, column=0, columnspan=3, sticky="w", pady=(2, 4))

        self.lbl_summary = tk.Label(
            inner, text="", bg=BG, fg="#2f5fe0", font=(FONT, 9),
            justify="left", anchor="w", wraplength=max(self._w - 100, 420))
        self.lbl_summary.pack(fill="x", pady=(6, 10))
        self.v_cloud.trace_add("write", lambda *_: self._update_summary())
        self.v_local_dir.trace_add("write", lambda *_: self._update_summary())
        self.v_remote_dir.trace_add("write", lambda *_: self._update_summary())
        self.v_compress.trace_add("write", lambda *_: self._update_summary())
        self._sync_cloud()

    def _build_confirm_page(self) -> None:
        tk.Label(self.confirm_page, text="第 2 步：确认归档", bg=BG, fg=TEXT,
                 font=(FONT, 14, "bold")).pack(anchor="w", pady=(0, 4))
        tk.Label(self.confirm_page,
                 text="请核对下面的设置。点“确认归档”后才会开始复制、压缩和上传；\n"
                      "点“返回修改”可以改回上一步。",
                 bg=BG, fg=MUTED, font=(FONT, 9), justify="left").pack(anchor="w")
        card = tk.Frame(self.confirm_page, bg=CARD, highlightbackground="#e3e5e9",
                        highlightthickness=1)
        card.pack(fill="both", expand=True, pady=(10, 8))
        self.confirm_lbl = tk.Label(
            card, text="", bg=CARD, fg=TEXT, font=(FONT, 10), justify="left",
            anchor="nw", wraplength=600)
        self.confirm_lbl.pack(fill="both", expand=True, padx=16, pady=16)

    def _drop_topmost(self) -> None:
        try:
            if self.win.winfo_exists():
                self.win.attributes("-topmost", False)
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _compress_label(level: int) -> str:
        if level <= 0:
            return "不压缩（仅单文件）"
        if level <= 2:
            return "7z 快速压缩（1级）"
        return "7z 极限压缩（9级）"

    def _compress_level(self) -> int:
        value = self.v_compress.get()
        if value.startswith("不压缩"):
            return 0
        if "快速" in value:
            return 1
        return 9

    def _browse_local(self) -> None:
        d = filedialog.askdirectory(
            title="选择本地归档目录",
            initialdir=self.v_local_dir.get() or str(Path.home() / "SoftwareArchive"))
        if d:
            self.v_local_dir.set(d)

    def _sync_cloud(self) -> None:
        enabled = bool(self.v_cloud.get())
        state = "readonly" if enabled else "disabled"
        try:
            self.cb_provider.configure(state=state)
            self.ent_remote.configure(state="normal" if enabled else "disabled")
        except Exception:  # noqa: BLE001
            pass
        if not enabled:
            self.v_local_keep.set(True)
            try:
                self.cb_local_keep.configure(state="disabled")
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                self.cb_local_keep.configure(state="normal")
            except Exception:  # noqa: BLE001
                pass
        self._update_summary()

    def _update_summary(self) -> None:
        try:
            cloud = "是" if self.v_cloud.get() else "否"
            remote = (self.v_remote_dir.get().strip()
                      if self.v_cloud.get() else "仅本地")
            self.lbl_summary.configure(
                text=f"本地：{self.v_local_dir.get()}    云盘：{cloud}（{remote or '未填'}）    "
                     f"压缩：{self.v_compress.get()}")
        except Exception:  # noqa: BLE001
            pass

    def _validate(self) -> bool:
        local_dir = self.v_local_dir.get().strip()
        remote_dir = self.v_remote_dir.get().strip()
        if not local_dir:
            messagebox.showwarning("缺少设置", "本地归档目录不能为空。", parent=self.win)
            return False
        if self.v_cloud.get() and not remote_dir:
            messagebox.showwarning("缺少设置", "云盘目录不能为空。", parent=self.win)
            return False
        return True

    def _confirm_text(self) -> str:
        cloud = bool(self.v_cloud.get())
        move = "移入回收站" if self.v_move.get() else "保留原件"
        keep = "保留" if self.v_keep.get() else "上传成功后删除"
        local_extra = "（本地也保留一份）" if self.v_local_keep.get() else ""
        lines = [
            f"待归档：{len(self.paths)} 项",
            f"本地归档目录：{self.v_local_dir.get().strip()}{local_extra}",
            f"上传云盘：{'是 · ' + self.v_provider.get() + ' · ' + self.v_remote_dir.get().strip() if cloud else '否（只保存本地）'}",
            f"压缩方式：{self.v_compress.get()}",
            f"上传成功后：{move}",
            f"H 盘临时压缩包：{keep}",
            "",
            "目标清单：",
        ]
        for p in self.paths[:8]:
            lines.append("  " + p)
        if len(self.paths) > 8:
            lines.append(f"  …… 另有 {len(self.paths) - 8} 项")
        return "\n".join(lines)

    def _show_settings(self) -> None:
        try:
            self.confirm_page.pack_forget()
            self.settings_page.pack(fill="both", expand=True)
            self.btn_back.pack_forget()
            self.btn_confirm.pack_forget()
            self.btn_next.pack(side="right", padx=(6, 0))
            self._update_summary()
        except Exception:  # noqa: BLE001
            pass

    def _show_confirm(self) -> None:
        if not self._validate():
            return
        try:
            self.confirm_lbl.configure(text=self._confirm_text())
            self.settings_page.pack_forget()
            self.confirm_page.pack(fill="both", expand=True)
            self.btn_next.pack_forget()
            self.btn_confirm.pack(side="right", padx=(6, 0))
            self.btn_back.pack(side="right")
            self.win.lift()
            self.win.focus_force()
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("归档确认", str(exc), parent=self.win)

    def _commit(self) -> None:
        if not self._validate():
            return
        provider = {"阿里云盘": "ali", "百度网盘": "baidu",
                    "天翼云盘": "tianyi"}.get(self.v_provider.get(), "ali")
        cloud = bool(self.v_cloud.get())
        self.cfg["drop_provider"] = provider
        self.cfg["drop_move_to_recycle"] = bool(self.v_move.get())
        self.cfg["drop_keep_h_zip"] = bool(self.v_keep.get())
        self.cfg["drop_cloud_enabled"] = cloud
        self.cfg["drop_local_dir"] = self.v_local_dir.get().strip()
        self.cfg["drop_local_keep"] = bool(self.v_local_keep.get()) or not cloud
        self.cfg["drop_remote_dir"] = self.v_remote_dir.get().strip() or "/软件归档/拖入归档"
        self.cfg["drop_compress_level"] = self._compress_level()
        try:
            from core import settings
            settings.save(self.cfg)
        except Exception:  # noqa: BLE001
            pass
        self.win.destroy()
        self.on_start(self.paths, provider, bool(self.v_move.get()),
                      bool(self.v_keep.get()))
