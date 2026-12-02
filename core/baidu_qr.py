"""百度网盘官方扫码登录（passport 网页扫码 → BDUSS → BaiduPCS-Go）。

只用于用户本人主动扫码登录；不读取浏览器 Cookie，不保存密码。
扫码成功后把登录凭据交给 BaiduPCS-Go 自己的配置保存，界面刷新后只显示账号与容量。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.parse
import urllib.request
import http.cookiejar
from pathlib import Path

from . import settings

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
BAIDU_EXE_CANDIDATES = [
    str(Path.home() / "Tools" / "BaiduPCS-Go" / "BaiduPCS-Go.exe"),
    str(Path.home() / "Tools" / "BaiduPCS-Go" / "BaiduPCS-Go.exe"),
    str(Path.home() / "Tools" / "BaiduPCS-Go" / "BaiduPCS-Go.exe"),
]
BAIDU_CONFIG = str(Path.home() / "Tools" / "BaiduPCS-Go" / "config")
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

GETQR = "https://passport.baidu.com/v2/api/getqrcode?lp=pc"
QRIMG = "https://passport.baidu.com/v2/api/qrcode?sign={sign}&lp=pc"
UNICAST = ("https://passport.baidu.com/channel/unicast?"
           "channel_id={sign}&callback=this_is_callback")
QRLOGIN = "https://passport.baidu.com/v3/login/main/qrbdusslogin?bduss={token}"


class QRLoginError(RuntimeError):
    pass


def _exe() -> str:
    for p in BAIDU_EXE_CANDIDATES:
        if Path(p).exists():
            return p
    return ""


def _env() -> dict:
    env = os.environ.copy()
    env["BAIDUPCS_GO_CONFIG_DIR"] = BAIDU_CONFIG
    return env


def _json_from_text(text: str):
    text = (text or "").strip()
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001
        pass
    # 百度 passport 的 qrbdusslogin 响应会把 data 键写成单引号，先归一化
    fixed = re.sub(r"'([^']+)'\s*:", r'"\1":', text).replace("\\&", "&")
    try:
        return json.loads(fixed)
    except Exception:  # noqa: BLE001
        pass
    m = re.search(r"\(([\s\S]*)\)\s*$", text)
    if m:
        return json.loads(re.sub(r"'([^']+)'\s*:", r'"\1":', m.group(1)))
    raise ValueError("接口没有返回 JSON")


def _cli_login(bduss: str, stoken: str = "", ptoken: str = "") -> dict:
    exe = _exe()
    if not exe:
        raise QRLoginError("未找到 BaiduPCS-Go.exe")
    args = [exe, "login", "-bduss=" + bduss]
    if stoken:
        args.append("-stoken=" + stoken)
    if ptoken:
        args.append("-ptoken=" + ptoken)
    try:
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=90, env=_env(),
                           creationflags=_CREATE_NO_WINDOW)
    except Exception as exc:  # noqa: BLE001
        raise QRLoginError(f"写入百度登录失败：{exc}") from exc
    out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    if p.returncode != 0:
        # 不把命令行里的凭据带进错误提示
        raise QRLoginError("BaiduPCS-Go 登录失败：" + out[-300:])
    who = subprocess.run([exe, "who"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=30,
                         env=_env(), creationflags=_CREATE_NO_WINDOW)
    wt = ((who.stdout or "") + "\n" + (who.stderr or "")).strip()
    m = re.search(r"uid[:\s]+(\d+)", wt, re.I)
    uid = int(m.group(1)) if m else 0
    if not uid:
        raise QRLoginError("登录命令已执行，但没有读到百度账号 UID")
    nm = re.search(r"用户名[:\s]+([^,，\n]+)", wt)
    return {"uid": uid, "name": (nm.group(1).strip() if nm else str(uid)),
            "who": wt}


class BaiduQRService:
    """一次扫码会话：二维码、轮询、换正式 BDUSS、写入 CLI。"""

    def __init__(self) -> None:
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(self.cj))
        self.sign = ""
        self.image_path = ""
        self.prompt = ""

    def _get(self, url: str, timeout: int = 15) -> str:
        req = urllib.request.Request(url, headers={
            "User-Agent": UA,
            "Referer": "https://pan.baidu.com/",
            "Accept": "*/*",
        })
        with self.opener.open(req, timeout=timeout) as r:
            return r.read().decode("utf-8", "replace")

    def get_qr(self) -> dict:
        obj = _json_from_text(self._get(GETQR))
        if int(obj.get("errno", 0)) != 0 or not obj.get("sign"):
            raise QRLoginError("获取百度二维码失败：" + str(obj.get("errno", "")))
        self.sign = str(obj["sign"])
        self.prompt = str(obj.get("prompt") or "请用百度 App 扫码登录")
        img = str(obj.get("imgurl") or "")
        if not img:
            raise QRLoginError("百度没有返回二维码地址")
        if img.startswith("passport."):
            img = "https://" + img
        raw = self.opener.open(urllib.request.Request(
            img, headers={"User-Agent": UA, "Referer": "https://pan.baidu.com/"}),
            timeout=20).read()
        tmp = Path(settings.APP_DIR) / "临时"
        tmp.mkdir(parents=True, exist_ok=True)
        self.image_path = str(tmp / f"百度扫码_{self.sign[:10]}.png")
        Path(self.image_path).write_bytes(raw)
        return {"sign": self.sign, "image": self.image_path,
                "prompt": self.prompt}

    def poll(self, cancel, on_status) -> str:
        """轮询扫码结果，返回临时 bduss。"""
        while not cancel.is_set():
            try:
                text = self._get(UNICAST.format(sign=urllib.parse.quote(self.sign)),
                                 timeout=12)
                m = re.search(r'"channel_v"\s*:\s*"((?:\\.|[^"\\])*)"', text)
                if not m:
                    time.sleep(1.5)
                    continue
                inner = json.loads('"' + m.group(1) + '"')
                data = json.loads(inner)
                status = int(data.get("status", 0) or 0)
                v = str(data.get("v") or "")
                if v and len(v) > 20:
                    return v
                if status == 1:
                    on_status("已扫码，请在手机上确认登录")
                elif status == 2:
                    on_status("二维码已取消，请重新获取")
                else:
                    on_status("等待扫码…")
            except Exception as exc:  # noqa: BLE001
                if cancel.is_set():
                    break
                on_status("等待扫码…（网络重试）")
                time.sleep(1.5)
        raise QRLoginError("已取消扫码登录")

    def exchange(self, temp_bduss: str) -> dict:
        text = self._get(QRLOGIN.format(token=urllib.parse.quote(temp_bduss)),
                         timeout=20)
        try:
            obj = _json_from_text(text)
        except Exception as exc:  # noqa: BLE001
            raise QRLoginError("扫码确认后换取登录凭据失败") from exc
        data = obj.get("data") or {}
        err = obj.get("errInfo") or {}
        if str(err.get("no") or "0") not in ("0", ""):
            raise QRLoginError(str(err.get("msg") or obj.get("message") or "扫码登录失败"))
        sess = data.get("session") or {}
        user = data.get("user") or {}
        bduss = str(sess.get("bduss") or "")
        stoken = str(sess.get("stoken") or "")
        ptoken = str(sess.get("ptoken") or "")
        if not bduss:
            # 少数版本把凭据放在 Set-Cookie 里，CookieJar 已经收下
            for c in self.cj:
                if c.name == "BDUSS":
                    bduss = c.value
                    break
        if not bduss:
            raise QRLoginError("百度返回成功，但没有拿到登录凭据")
        return {
            "bduss": bduss,
            "stoken": stoken,
            "ptoken": ptoken,
            "username": str(user.get("username") or user.get("displayName") or ""),
        }

    def finish(self, cred: dict) -> dict:
        info = _cli_login(cred["bduss"], cred.get("stoken", ""), cred.get("ptoken", ""))
        if not info.get("name") and cred.get("username"):
            info["name"] = cred["username"]
        return info
