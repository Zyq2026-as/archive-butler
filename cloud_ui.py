"""归档管家 - 云盘中心（阿里 + 百度 + 天翼，同一界面分别记账）。"""
from __future__ import annotations

import io
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from urllib.parse import parse_qs, quote, urlparse

import requests
from PIL import Image, ImageTk
from tkinter import messagebox, ttk
import tkinter as tk

from core import cloud, settings
from core.baidu_qr import BaiduQRService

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


def _tree_container(parent: tk.Misc, *, bg: str = CARD) -> tk.Frame:
    """Treeview 的容器：提前建好，Treeview 必须直接创建在容器里。"""
    wrap = tk.Frame(parent, bg=bg)
    wrap.pack(fill="both", expand=True, padx=8, pady=8)
    wrap.grid_rowconfigure(0, weight=1)
    wrap.grid_columnconfigure(0, weight=1)
    return wrap


def _attach_tree_scroll(wrap: tk.Frame, tree: ttk.Treeview) -> None:
    """给容器里的 Treeview 装上下、左右滚动条和滚轮。"""
    vsb = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
    hsb = ttk.Scrollbar(wrap, orient="horizontal", command=tree.xview)
    tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
    tree.grid(row=0, column=0, sticky="nsew")
    vsb.grid(row=0, column=1, sticky="ns", padx=(6, 0))
    hsb.grid(row=1, column=0, sticky="ew", pady=(6, 0))

    def wheel(event) -> str:
        step = max(1, abs(int(event.delta)) // 120) * 3
        direction = -1 if event.delta > 0 else 1
        try:
            if event.state & 0x0001:
                tree.xview_scroll(direction * step, "units")
            else:
                tree.yview_scroll(direction * step, "units")
        except tk.TclError:
            pass
        return "break"

    tree.bind("<MouseWheel>", wheel, add="+")
    wrap.bind("<MouseWheel>", wheel, add="+")




class BaiduQRDialog:
    """官方 passport 扫码登录；扫码成功后写入 BaiduPCS-Go 配置。"""

    def __init__(self, master: tk.Misc, on_done) -> None:
        self.on_done = on_done
        self.svc = BaiduQRService()
        self.cancel = threading.Event()
        self.photo = None
        self.win = tk.Toplevel(master)
        self.win.title("扫码登录百度网盘")
        self.win.geometry("500x720")
        self.win.resizable(False, False)
        self.win.configure(bg=BG)
        self.win.transient(master)
        self.win.grab_set()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self._start()

    def _build(self) -> None:
        tk.Label(self.win, text="百度网盘扫码登录", bg=BG, fg=TEXT,
                 font=(FONT, 16, "bold")).pack(pady=(18, 4))
        tk.Label(self.win, text="使用百度 App 或手机百度扫一扫；登录后请在手机上点确认",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack()
        self.imgbox = tk.Frame(self.win, bg=CARD, width=470, height=470,
                               highlightbackground=BORDER, highlightthickness=1)
        self.imgbox.pack(pady=14, padx=15)
        self.imgbox.pack_propagate(False)
        self.img = tk.Label(self.imgbox, text="正在获取二维码…", bg=CARD, fg=MUTED,
                            font=(FONT, 10))
        self.img.pack(expand=True)
        self.status = tk.Label(self.win, text="", bg=BG, fg=MUTED, font=(FONT, 9),
                               wraplength=460, justify="center")
        self.status.pack(fill="x", padx=20)
        bar = tk.Frame(self.win, bg=BG)
        bar.pack(pady=14)
        self.btn_retry = ttk.Button(bar, text="重新获取二维码", command=self._start)
        self.btn_retry.pack(side="left")
        ttk.Button(bar, text="取消", command=self.close).pack(side="left", padx=(8, 0))
        self.btn_retry.configure(state="disabled")

    def _ui(self, fn) -> None:
        try:
            self.win.after(0, fn)
        except Exception:  # noqa: BLE001
            pass

    def _start(self) -> None:
        self.cancel.set()
        self.cancel = threading.Event()
        self.photo = None
        self.img.configure(image="", text="正在获取二维码…")
        self.status.configure(text="", fg=MUTED)
        self.btn_retry.configure(state="disabled")
        threading.Thread(target=self._prepare, daemon=True).start()

    def _prepare(self) -> None:
        try:
            r = self.svc.get_qr()
        except Exception as exc:  # noqa: BLE001
            self._ui(lambda e=str(exc): self._fail(e))
            return

        def show() -> None:
            try:
                p = tk.PhotoImage(file=r["image"])
                # 225px 的官方二维码放大两倍，手机更容易扫
                self.photo = p.zoom(2)
                self.img.configure(image=self.photo, text="")
                self.status.configure(text="等待扫码…", fg=TEXT)
                self.btn_retry.configure(state="normal")
            except Exception as exc:  # noqa: BLE001
                self._fail(f"二维码图片无法显示：{exc}")
                return
            threading.Thread(target=self._poll, daemon=True).start()

        self._ui(show)

    def _poll(self) -> None:
        try:
            temp = self.svc.poll(
                self.cancel,
                lambda s: self._ui(lambda: self.status.configure(text=s, fg=TEXT)))
            self._ui(lambda: self.status.configure(text="已确认，正在写入登录…", fg=TEXT))
            cred = self.svc.exchange(temp)
            info = self.svc.finish(cred)
        except Exception as exc:  # noqa: BLE001
            if not self.cancel.is_set():
                self._ui(lambda e=str(exc): self._fail(e))
            return
        self._ui(lambda: self._success(info))

    def _fail(self, msg: str) -> None:
        self.status.configure(text=msg, fg=ERR)
        self.btn_retry.configure(state="normal")

    def _success(self, info: dict) -> None:
        self.status.configure(
            text=f"登录成功：{info.get('name') or info.get('uid')}，正在刷新容量…",
            fg=OKG)
        try:
            self.on_done(info)
        except Exception:  # noqa: BLE001
            pass
        self.win.after(500, self.close)

    def close(self) -> None:
        self.cancel.set()
        try:
            self.win.grab_release()
        except Exception:  # noqa: BLE001
            pass
        self.win.destroy()


class TianyiLoginDialog:
    """天翼云盘账号密码登录，调用本机 cloudpan189-go。"""

    def __init__(self, master: tk.Misc, on_done) -> None:
        self.on_done = on_done
        self.win = tk.Toplevel(master)
        self.win.title("登录天翼云盘")
        self.win.geometry("500x390")
        self.win.resizable(False, False)
        self.win.configure(bg=BG)
        self.win.transient(master)
        self.win.grab_set()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self.win.update_idletasks()
        try:
            x = master.winfo_rootx() + max((master.winfo_width() - 500) // 2, 0)
            y = master.winfo_rooty() + max((master.winfo_height() - 390) // 2, 0)
            self.win.geometry(f"500x390+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass

    def _build(self) -> None:
        tk.Label(self.win, text="登录天翼云盘", bg=BG, fg=TEXT,
                 font=(FONT, 16, "bold")).pack(pady=(18, 4))
        tk.Label(self.win, bg=BG, fg=MUTED, font=(FONT, 9), justify="left",
                 wraplength=440, text=(
                     "填写天翼账号（手机号或邮箱）和密码。\n"
                     "登录由本机 cloudpan189-go 完成；账号信息保存在本机配置，不转发到别处。"
                 )).pack(padx=22, anchor="w")

        form = tk.Frame(self.win, bg=BG)
        form.pack(fill="x", padx=22, pady=14)
        tk.Label(form, text="账号", bg=BG, fg=TEXT, font=(FONT, 10)).grid(
            row=0, column=0, sticky="w", pady=4)
        self.ent_user = ttk.Entry(form, width=36)
        self.ent_user.grid(row=0, column=1, sticky="ew", pady=4, padx=(10, 0))
        tk.Label(form, text="密码", bg=BG, fg=TEXT, font=(FONT, 10)).grid(
            row=1, column=0, sticky="w", pady=4)
        self.ent_pwd = ttk.Entry(form, width=36, show="*")
        self.ent_pwd.grid(row=1, column=1, sticky="ew", pady=4, padx=(10, 0))
        form.grid_columnconfigure(1, weight=1)
        accounts = cloud.tianyi_accounts()
        if accounts:
            self.ent_user.insert(0, str(accounts[0].get("name") or ""))
        self.ent_pwd.bind("<Return>", lambda _e: self._login())

        self.status = tk.Label(self.win, text="", bg=BG, fg=MUTED, font=(FONT, 9),
                               wraplength=440, justify="left")
        self.status.pack(fill="x", padx=22)
        bar = tk.Frame(self.win, bg=BG)
        bar.pack(pady=12)
        self.btn = ttk.Button(bar, text="登录", command=self._login)
        self.btn.pack(side="left")
        ttk.Button(bar, text="取消", command=self.close).pack(side="left", padx=(8, 0))
        tk.Label(self.win, text="如果账号只支持短信登录，请先在手机天翼云盘里设置登录密码。",
                 bg=BG, fg=MUTED, font=(FONT, 8)).pack(pady=(0, 10))

    def _login(self) -> None:
        user = self.ent_user.get().strip()
        pwd = self.ent_pwd.get()
        if not user or not pwd:
            self.status.configure(text="请填写账号和密码", fg=ERR)
            return
        self.btn.configure(state="disabled")
        self.status.configure(text="正在登录天翼云盘…", fg=MUTED)
        threading.Thread(target=self._work, args=(user, pwd), daemon=True).start()

    def _work(self, user: str, pwd: str) -> None:
        ok, msg = cloud.tianyi_login(user, pwd)
        try:
            self.win.after(0, lambda: self._done(ok, msg))
        except Exception:  # noqa: BLE001
            pass

    def _done(self, ok: bool, msg: str) -> None:
        try:
            self.status.configure(text=msg, fg=OKG if ok else ERR)
            self.btn.configure(state="normal" if not ok else "disabled")
            if ok:
                try:
                    self.on_done(True)
                except Exception:  # noqa: BLE001
                    pass
                self.win.after(900, self.close)
        except Exception:  # noqa: BLE001
            pass

    def close(self) -> None:
        try:
            self.win.grab_release()
        except Exception:  # noqa: BLE001
            pass
        self.win.destroy()


class TianyiQRDialog:
    """天翼云盘官方扫码登录；扫码后写入 cloudpan189-go 配置。"""

    UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
          "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
    LOGIN_PAGE = "https://open.e.189.cn/api/logbox/separate/web/index.html?appId=cloud"

    def __init__(self, master: tk.Misc, on_done) -> None:
        self.on_done = on_done
        self.gen = 0
        self.photo = None
        self.closed = False
        self.win = tk.Toplevel(master)
        self.win.title("扫码登录天翼云盘")
        self.win.geometry("520x650")
        self.win.resizable(False, False)
        self.win.configure(bg=BG)
        self.win.transient(master)
        self.win.grab_set()
        self.win.protocol("WM_DELETE_WINDOW", self.close)
        self._build()
        self.win.update_idletasks()
        try:
            x = master.winfo_rootx() + max((master.winfo_width() - 520) // 2, 0)
            y = master.winfo_rooty() + max((master.winfo_height() - 650) // 2, 0)
            self.win.geometry(f"520x650+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass
        self._start()

    def _build(self) -> None:
        tk.Label(self.win, text="扫码登录天翼云盘", bg=BG, fg=TEXT,
                 font=(FONT, 15, "bold")).pack(pady=(16, 4))
        tk.Label(self.win, text="用手机天翼云盘 App 扫下面二维码，并在手机上确认登录。",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack()
        self.lbl_qr = tk.Label(self.win, bg=CARD, width=380, height=380,
                               relief="solid", bd=1)
        self.lbl_qr.pack(pady=14)
        self.lbl_status = tk.Label(self.win, text="正在生成二维码…", bg=BG,
                                   fg=MUTED, font=(FONT, 9), wraplength=470)
        self.lbl_status.pack(pady=(0, 8))
        bar = tk.Frame(self.win, bg=BG)
        bar.pack(pady=(0, 14))
        ttk.Button(bar, text="刷新二维码", command=self._start).pack(side="left", padx=4)
        ttk.Button(bar, text="账号密码登录", command=self._password).pack(side="left", padx=4)
        ttk.Button(bar, text="关闭", command=self.close).pack(side="left", padx=4)

    def _password(self) -> None:
        self.close()
        TianyiLoginDialog(self.win.master, self.on_done)

    def _start(self) -> None:
        self.gen += 1
        gen = self.gen
        self.lbl_status.configure(text="正在生成二维码…", fg=MUTED)
        threading.Thread(target=self._worker, args=(gen,), daemon=True).start()

    def _ui(self, fn) -> None:
        if not self.closed:
            try:
                self.win.after(0, fn)
            except Exception:  # noqa: BLE001
                pass

    def _dbg(self, msg: str) -> None:
        try:
            path = settings.APP_DIR / "_天翼扫码.log"
            stamp = datetime.now().strftime("%H:%M:%S")
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"[{stamp}] {msg}\n")
        except Exception:  # noqa: BLE001
            pass

    def _show_image(self, im) -> None:
        self.photo = ImageTk.PhotoImage(im)
        self.lbl_qr.configure(image=self.photo, text="")
        self.lbl_status.configure(text="等待手机扫码…", fg=MUTED)

    def _worker(self, gen: int) -> None:
        try:
            self._dbg("开始生成二维码")
            s = requests.Session()
            s.headers.update({"User-Agent": self.UA, "Referer": self.LOGIN_PAGE})
            r = s.get("https://cloud.189.cn/api/portal/loginUrl.action",
                      params={"redirectURL": "https://cloud.189.cn/web/main/file/folder/-11"},
                      allow_redirects=True, timeout=20)
            p = {k: v[0] for k, v in parse_qs(urlparse(r.url).query).items()}
            lt, rid = p.get("lt", ""), p.get("reqId", "")
            h = {"lt": lt, "reqId": rid, "Referer": r.url}
            conf = s.post("https://open.e.189.cn/api/logbox/oauth2/appConf.do",
                          data={"version": "2.0", "appKey": "cloud"},
                          headers=h, timeout=20).json()["data"]
            uid = s.post("https://open.e.189.cn/api/logbox/oauth2/getUUID.do",
                         data={"appId": "cloud"}, headers=h, timeout=20).json()
            img = s.get("https://open.e.189.cn/api/logbox/oauth2/image.do?uuid="
                        + uid["encodeuuid"] + "&REQID=" + rid, timeout=20)
            im = Image.open(io.BytesIO(img.content)).convert("RGB").resize((360, 360))
            if self.gen != gen:
                return
            self._dbg(f"二维码已生成 reqId={rid[:8]}…")
            self._ui(lambda: self._show_image(im))
            deadline = time.time() + 240
            last_st = "INIT"
            while time.time() < deadline and not self.closed and self.gen == gen:
                data = {
                    "appId": "cloud", "encryuuid": uid["encryuuid"],
                    "date": datetime.now().strftime("%Y-%m-%d%H:%M:%S") + "0",
                    "uuid": uid["uuid"], "returnUrl": quote(conf["returnUrl"], safe=""),
                    "clientType": 1, "timeStamp": int(time.time() * 1000),
                    "cb_SaveName": 0, "isOauth2": "true", "state": "",
                    "paramId": conf["paramId"],
                }
                j = s.post("https://open.e.189.cn/api/logbox/oauth2/qrcodeLoginState.do",
                           data=data, headers={"REQID": rid}, timeout=20).json()
                # 官方前端读的是 status；少数风控响应只给 result，两个都兼容。
                raw_state = j.get("status")
                if raw_state is None:
                    raw_state = j.get("result")
                try:
                    st = int(raw_state)
                except (TypeError, ValueError):
                    st = None
                if str(st) != str(last_st):
                    self._dbg(f"轮询状态 {st} keys={list(j.keys())} msg={j.get('msg','')}")
                    last_st = st
                if st == 0:
                    redirect = j.get("redirectUrl") or j.get("toUrl") or ""
                    if not redirect:
                        raise RuntimeError("扫码成功但没有返回跳转地址")
                    self._ui(lambda: self.lbl_status.configure(
                        text="扫码成功，正在写入天翼登录…", fg=OKG))
                    res = self._save(s, redirect)
                    self._ui(lambda: self._done(res))
                    return
                if st == -11002:
                    # 官方前端对这个状态是“已扫码，等待手机确认”，不是失效，必须继续轮询。
                    self._ui(lambda: self.lbl_status.configure(
                        text="手机已扫码，请在手机上确认登录…", fg=WARN))
                    time.sleep(1.5)
                    continue
                if st in (-20099, -11001, -134):
                    self._ui(lambda: self.lbl_status.configure(
                        text="二维码已失效，请点「刷新二维码」。", fg=ERR))
                    return
                if st == -20000:
                    self._ui(lambda: self.lbl_status.configure(
                        text="登录会话已失效，请点「刷新二维码」重新扫。", fg=ERR))
                    return
                time.sleep(2)
            if time.time() >= deadline:
                self._ui(lambda: self.lbl_status.configure(
                    text="二维码超时，请点「刷新二维码」。", fg=WARN))
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            self._dbg("扫码流程异常：" + msg)
            self._ui(lambda: self.lbl_status.configure(text="扫码登录失败：" + msg, fg=ERR))

    def _save(self, s, redirect: str) -> dict:
        self._dbg("扫码成功，开始跟随回调地址")
        s.get(redirect, allow_redirects=True, timeout=20)
        cookie = s.cookies.get("COOKIE_LOGIN_USER", "") or s.cookies.get("COOKIE_LOGIN_TOKEN", "")
        if not cookie:
            self._dbg("回调后 Cookie 名称：" + ",".join(s.cookies.keys()))
            raise RuntimeError("没有拿到天翼登录 Cookie")
        # 网页接口必须带 JSON Accept，否则 getUserInfoForPortal 会返回 XML。
        s.headers.update({"Accept": "application/json;charset=UTF-8",
                          "Referer": "https://cloud.189.cn/web/main/"})
        info = {}
        try:
            info = s.get("https://cloud.189.cn/api/open/user/getUserInfoForPortal.action",
                         timeout=20).json()
        except Exception as exc:  # noqa: BLE001
            self._dbg("读取用户信息失败：" + str(exc))
            raise RuntimeError("登录成功，但读取天翼账号信息失败") from exc
        ext = info.get("userExtResp") or {}
        login_name = str(info.get("loginName") or "")
        try:
            uid = int(str(info.get("domainName") or "").strip())
        except Exception:  # noqa: BLE001
            uid = 0
        nickname = str(ext.get("nickName") or login_name or "天翼账号")
        if not uid:
            self._dbg("用户信息无 domainName：" + str(info)[:200])
            raise RuntimeError("登录成功，但没有拿到天翼账号 UID")
        self._dbg(f"网页登录成功 uid={uid} nickname={nickname}")
        root = {
            "FileId": "-11", "ParentId": "", "FileName": "/", "Path": "/",
            "FileSize": 0, "IsFolder": True, "MediaType": 0, "SubFileCount": 0,
            "FileMd5": "", "LastOpTime": "", "CreateTime": "",
        }
        cfg = {
            "configVer": "1.0", "activeUID": uid,
            "userList": [{
                "uid": uid, "nickname": str(nickname), "accountName": login_name,
                "sex": "U", "workdir": "/", "workdirFileEntity": root,
                "familyWorkdir": "/", "familyWorkdirFileEntity": root,
                "activeFamilyId": 0, "activeFamilyInfo": {},
                "loginUserName": "", "loginUserPassword": "",
                "webToken": {"cookieLoginUser": cookie},
                "appToken": {
                    "sessionKey": "", "sessionSecret": "",
                    "familySessionKey": "", "familySessionSecret": "",
                    "accessToken": "", "refreshToken": "",
                    "sskAccessToken": "", "sskAccessTokenExpiresIn": 0,
                    "rsaPublicKey": "",
                },
            }],
        }
        path = str(cloud.TIANYI_CONFIG_FILE)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
        self._dbg(f"配置已写入 uid={uid} nickname={nickname}")
        return {"uid": uid, "name": str(nickname), "app": False}

    def _done(self, res: dict) -> None:
        self.lbl_status.configure(text="天翼登录成功：" + res.get("name", ""), fg=OKG)
        try:
            self.on_done(True)
        except Exception:  # noqa: BLE001
            pass
        self.close()

    def close(self) -> None:
        self.closed = True
        self.gen += 1
        try:
            self.win.grab_release()
            self.win.destroy()
        except Exception:  # noqa: BLE001
            pass


class CloudWindow:
    def __init__(self, master: tk.Misc) -> None:
        self.master = master
        self.states: dict[str, cloud.CloudState | None] = {}
        self._loading = False
        self._sync_active = False
        self._states_at = 0.0
        self._tree_sig: dict[int, tuple] = {}
        self.win = tk.Toplevel(master)
        self.win.title("归档管家 · 云盘中心")
        self.win.geometry("1040x700")
        self.win.minsize(920, 600)
        self.win.configure(bg=BG)
        self.win.transient(master)
        self._build()
        self.win.update_idletasks()
        try:
            x = master.winfo_rootx() + max((master.winfo_width() - 1040) // 2, 0)
            y = master.winfo_rooty() + max((master.winfo_height() - 700) // 2, 0)
            self.win.geometry(f"1040x700+{x}+{y}")
        except Exception:  # noqa: BLE001
            pass
        self.refresh()
        self._auto_job = None
        cfg = settings.load()
        if cfg.get("cloud_auto_refresh", True):
            sec = max(5, int(cfg.get("cloud_refresh_seconds", 30) or 30))
            self._auto_job = self.win.after(sec * 1000, self._auto_tick)

    def _auto_tick(self) -> None:
        try:
            # 正在读取或同步时跳过本轮，避免叠加请求导致界面发涩。
            if not self._loading and not self._sync_active:
                self.refresh()
            cfg = settings.load()
            sec = max(5, int(cfg.get("cloud_refresh_seconds", 30) or 30))
            self._auto_job = self.win.after(sec * 1000, self._auto_tick)
        except Exception:  # noqa: BLE001
            pass

    def _build(self) -> None:
        head = tk.Frame(self.win, bg=BG)
        head.pack(fill="x", padx=16, pady=(12, 6))
        tk.Label(head, text="云盘中心", bg=BG, fg=TEXT,
                 font=(FONT, 16, "bold")).pack(side="left")
        tk.Label(head, text="阿里 + 百度 + 天翼：一个界面管理，容量分别记账",
                 bg=BG, fg=MUTED, font=(FONT, 9)).pack(side="left", padx=(10, 0), pady=(4, 0))
        self.lbl_status = tk.Label(head, text="正在读取…", bg=BG, fg=MUTED,
                                   font=(FONT, 9))
        self.lbl_status.pack(side="right")

        cards = tk.Frame(self.win, bg=BG)
        cards.pack(fill="x", padx=16, pady=(0, 6))
        for i in range(3):
            cards.grid_columnconfigure(i, weight=1, uniform="cloudcard")
        self.cards: list[dict] = [
            self._card(cards, 0, "阿里云盘", "ali"),
            self._card(cards, 1, "百度网盘", "baidu"),
            self._card(cards, 2, "天翼云盘", "tianyi"),
        ]
        self.lbl_total = tk.Label(self.win, text="", bg=BG, fg=MUTED,
                                  font=(FONT, 9), anchor="w")
        self.lbl_total.pack(fill="x", padx=18, pady=(0, 6))

        self.nb = ttk.Notebook(self.win)
        self.trees: list[ttk.Treeview] = [
            self._tab("阿里云盘文件"), self._tab("百度网盘"), self._tab("天翼云盘")
        ]

        self.log = tk.Text(self.win, height=4, bg=CARD, fg=MUTED, bd=0,
                           font=(FONT, 9), wrap="word", state="disabled")
        log_wrap = tk.Frame(self.win, bg=CARD)
        log_wrap.pack(side="bottom", fill="x", padx=16, pady=(0, 10))
        self.log.pack(in_=log_wrap, side="left", fill="both", expand=True)
        log_sb = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_sb.set)
        log_sb.pack(side="right", fill="y")
        self.log.tag_configure("ok", foreground=OKG)
        self.log.tag_configure("err", foreground=ERR)
        self.log.tag_configure("warn", foreground=WARN)

        bar = tk.Frame(self.win, bg=BG)
        bar.pack(side="bottom", fill="x", padx=16, pady=(0, 6))
        ttk.Button(bar, text="刷新", command=lambda: self.refresh(force=True)).pack(side="left")
        ttk.Button(bar, text="压缩上传整库", command=lambda: self._sync("upload")).pack(
            side="left", padx=(6, 0))
        ttk.Button(bar, text="下载当前整库到 H 盘", command=lambda: self._sync("download")).pack(
            side="left", padx=(6, 0))
        ttk.Button(bar, text="打开 H 盘", command=self._open_h).pack(
            side="left", padx=(6, 0))
        self.btn_tianyi = ttk.Button(bar, text="登录天翼", command=self._login_tianyi)
        self.btn_tianyi.pack(side="right")
        self.btn_baidu = ttk.Button(bar, text="扫码登录百度", command=self._login_baidu)
        self.btn_baidu.pack(side="right", padx=(0, 6))

        self.nb.pack(fill="both", expand=True, padx=16, pady=(0, 6))

    def _card(self, parent: tk.Misc, col: int, title: str, provider: str) -> dict:
        outer = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        outer.grid(row=0, column=col, sticky="nsew", padx=(0 if col == 0 else 8, 0))
        tk.Label(outer, text=title, bg=CARD, fg=TEXT,
                 font=(FONT, 12, "bold")).pack(anchor="w", padx=12, pady=(8, 0))
        acct = tk.Label(outer, text="账号：读取中", bg=CARD, fg=MUTED, font=(FONT, 9),
                        wraplength=280, justify="left")
        acct.pack(anchor="w", padx=12)
        nums = tk.Label(outer, text="总空间 -  ·  已用 -", bg=CARD, fg=TEXT, font=(FONT, 9))
        nums.pack(anchor="w", padx=12, pady=(6, 2))
        bar = ttk.Progressbar(outer, mode="determinate", maximum=100)
        bar.pack(fill="x", padx=12, pady=2)
        foot = tk.Label(outer, text="剩余 -", bg=CARD, fg=MUTED, font=(FONT, 8),
                        wraplength=280, justify="left")
        foot.pack(anchor="w", padx=12, pady=(0, 8))
        return {"acct": acct, "nums": nums, "bar": bar, "foot": foot, "provider": provider}

    def _tab(self, title: str) -> ttk.Treeview:
        frame = tk.Frame(self.nb, bg=CARD)
        self.nb.add(frame, text=title)
        wrap = _tree_container(frame)
        tree = ttk.Treeview(wrap, columns=("kind", "size", "time"),
                            show="tree headings", selectmode="browse")
        tree.heading("#0", text="名称")
        tree.column("#0", width=540, minwidth=260, stretch=True, anchor="w")
        for col, (text, width) in {
            "kind": ("类型", 80), "size": ("大小", 110), "time": ("修改时间", 170)
        }.items():
            tree.heading(col, text=text)
            tree.column(col, width=width, minwidth=60, anchor="center")
        _attach_tree_scroll(wrap, tree)
        return tree

    # ---------------------------------------------------------------- 读取
    def refresh(self, force: bool = False) -> None:
        if self._loading:
            return
        # 自动刷新不必每 30 秒都重跑三个 CLI；45 秒内直接复用结果
        if (not force and self.states and self._states_at
                and time.time() - self._states_at < 45):
            self.lbl_status.configure(text="读取完成（缓存）")
            return
        self._loading = True
        self.lbl_status.configure(text="正在并行读取…")
        self.btn_baidu.configure(state="disabled")
        self.btn_tianyi.configure(state="disabled")
        self._log("开始并行读取阿里、百度、天翼账号…", "warn")

        def work() -> None:
            result: dict[str, cloud.CloudState] = {}
            try:
                with ThreadPoolExecutor(max_workers=3) as pool:
                    futures = {
                        pool.submit(cloud.load_state, provider): provider
                        for provider in ("ali", "baidu", "tianyi")
                    }
                    for fut in as_completed(futures):
                        provider = futures[fut]
                        try:
                            result[provider] = fut.result()
                        except Exception as exc:  # noqa: BLE001
                            result[provider] = cloud.CloudState(
                                provider=provider, message=str(exc))
                self.win.after(0, lambda: self._apply(
                    result["ali"], result["baidu"], result["tianyi"]))
            except Exception as exc:  # noqa: BLE001
                self.win.after(0, lambda e=str(exc): self._fail(e))

        threading.Thread(target=work, daemon=True).start()

    def _fail(self, msg: str) -> None:
        self._loading = False
        self.lbl_status.configure(text="读取失败")
        self.btn_baidu.configure(state="normal")
        self.btn_tianyi.configure(state="normal")
        self._log(msg, "err")

    def _apply(self, ali: cloud.CloudState, bst: cloud.CloudState,
               tst: cloud.CloudState) -> None:
        self._loading = False
        self._states_at = time.time()
        self.states = {"ali": ali, "baidu": bst, "tianyi": tst}
        for i, st in enumerate((ali, bst, tst)):
            self._apply_card(self.cards[i], st)
            self._fill(self.trees[i], st)

        self.nb.tab(0, text="阿里云盘文件")
        self.nb.tab(1, text=("百度 · " + bst.account) if bst.ok else "百度网盘（未登录）")
        self.nb.tab(2, text=("天翼 · " + tst.account) if tst.ok else "天翼云盘（未登录）")

        good = [s for s in self.states.values() if s and s.ok]
        if good:
            total = sum(cloud.size_bytes(s.total) for s in good)
            used = sum(cloud.size_bytes(s.used) for s in good)
            self.lbl_total.configure(
                text=f"已登录 {len(good)} 个账号 · 合计展示 总 {cloud.human(total)} "
                     f"· 已用 {cloud.human(used)} · 剩余 "
                     f"{cloud.human(max(total - used, 0))}（分别记账，不合并容量）")
        else:
            self.lbl_total.configure(text="还没有读取到容量；先登录百度或天翼云盘")
        self.btn_baidu.configure(
            state="normal", text="重新登录百度" if bst.ok else "扫码登录百度")
        self.btn_tianyi.configure(
            state="normal", text="切换天翼账号" if tst.ok else "登录天翼")
        self.lbl_status.configure(text="读取完成")

    def _apply_card(self, card: dict, state: cloud.CloudState | None) -> None:
        provider = card["provider"]
        hint = {
            "ali": "检查阿里云盘登录",
            "baidu": "点下方「扫码登录百度」",
            "tianyi": "点下方「登录天翼」",
        }[provider]
        if not state or not state.ok:
            card["acct"].configure(text="账号：未登录")
            card["nums"].configure(text="空间未读取")
            card["bar"]["value"] = 0
            msg = state.message if state and state.message else hint
            card["foot"].configure(text=msg or hint)
            return
        card["acct"].configure(text=f"账号：{state.account or '-'}")
        card["nums"].configure(text=f"总空间 {state.total}  ·  已用 {state.used}")
        total = cloud.size_bytes(state.total)
        used = cloud.size_bytes(state.used)
        card["bar"]["value"] = (used / total * 100) if total else 0
        card["foot"].configure(text=f"剩余 {cloud.human(max(total - used, 0))}")

    def _fill(self, tree: ttk.Treeview, state: cloud.CloudState | None) -> None:
        files = list(state.files) if state and state.ok else []
        sig = tuple((f.name, f.size, f.modified, f.is_dir) for f in files)
        # 自动刷新时列表没变化就不重建，避免 30 秒一次闪屏。
        if self._tree_sig.get(id(tree)) == sig:
            return
        self._tree_sig[id(tree)] = sig
        tree.delete(*tree.get_children())
        for f in files:
            tree.insert("", "end", text=f.name,
                        values=("目录" if f.is_dir else "文件", f.size, f.modified))

    # ---------------------------------------------------------------- 同步
    def _current(self) -> tuple[str, int | None, str]:
        idx = self.nb.index(self.nb.select())
        if idx == 0:
            return "ali", None, "阿里云盘"
        if idx == 1:
            return "baidu", None, "百度网盘"
        return "tianyi", None, "天翼云盘"

    def _sync(self, kind: str) -> None:
        provider, uid, label = self._current()
        st = self.states.get(provider)
        if not st or not st.ok:
            messagebox.showinfo("未登录", f"这个 {label} 还没有登录，先完成登录")
            return
        action = "压缩并上传整库到" if kind == "upload" else "从"
        tail = "" if kind == "upload" else "下载整库到 H 盘"
        hint = "\n所有归档项会先 7z 极限压缩，云端只保存压缩包。" if kind == "upload" else ""
        if not messagebox.askyesno(
                "确认", f"{action}{label} {tail}？{hint}\n已有同名文件会跳过，不覆盖。"):
            return
        self._log(f"{label} {kind} 开始…", "warn")
        self._sync_active = True

        def cb(line: str) -> None:
            try:
                self.win.after(0, lambda: self._log(line))
            except Exception:  # noqa: BLE001
                pass

        def work() -> None:
            rc = (cloud.upload(provider, cb, uid)
                  if kind == "upload" else cloud.download(provider, cb, uid))
            self.win.after(0, lambda: self._done(rc))

        threading.Thread(target=work, daemon=True).start()

    def _done(self, rc: int) -> None:
        self._sync_active = False
        self._log("同步完成" if rc == 0 else f"同步结束，返回码 {rc}",
                  "ok" if rc == 0 else "err")
        self.refresh()

    def _login_baidu(self) -> None:
        BaiduQRDialog(self.win, lambda _info: self.refresh())

    def _login_tianyi(self) -> None:
        if settings.load().get("cloud_login_mode", "qr") == "password":
            TianyiLoginDialog(self.win, lambda _ok: self.refresh())
        else:
            TianyiQRDialog(self.win, lambda _ok: self.refresh())

    def _open_h(self) -> None:
        try:
            os.startfile(cloud.LOCAL_ROOT)
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("打开失败", str(exc))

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
