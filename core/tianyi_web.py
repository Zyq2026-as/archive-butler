"""天翼云盘网页接口：扫码登录后同时拿网页查看态和上传会话。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import socket
import time
import uuid
from email.utils import formatdate
from pathlib import Path

import requests
from Crypto.Cipher import AES

# 天翼登录 Cookie 绑定客户端 IP。IPv6 地址会随路由器前缀变化，
# 因此天翼相关请求统一走 IPv4，登录态更稳定。
try:
    import urllib3.util.connection as _u3conn
    _u3conn.allowed_gai_family = lambda: socket.AF_INET
except Exception:  # noqa: BLE001
    pass

CONFIG_FILE = Path.home() / "ArchiveButlerData" / "天翼配置" / "cloud189_config.json"
BASE = "https://cloud.189.cn"
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
      "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36")
HEADERS = {
    "User-Agent": UA,
    "Referer": BASE + "/web/main/",
    "Accept": "application/json;charset=UTF-8",
}
TIMEOUT = 20


class TianyiWebError(RuntimeError):
    pass


def _config() -> dict:
    if not CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _cookie() -> str:
    cfg = _config()
    raw = cfg.get("userList") or []
    if not raw or not isinstance(raw[0], dict):
        return ""
    return str((raw[0].get("webToken") or {}).get("cookieLoginUser") or "").strip()


def _app_token() -> dict:
    cfg = _config()
    raw = cfg.get("userList") or []
    if not raw or not isinstance(raw[0], dict):
        return {}
    return raw[0].get("appToken") or {}


def save_session(session_key: str, session_secret: str, access_token: str = "") -> None:
    """把 getSessionForPC 拿到的上传会话写进配置文件，保留网页 Cookie。"""
    cfg = _config()
    raw = cfg.get("userList") or []
    if not raw or not isinstance(raw[0], dict):
        raise TianyiWebError("天翼配置缺少账号信息")
    raw[0]["appToken"] = {
        "sessionKey": session_key,
        "sessionSecret": session_secret,
        "familySessionKey": "",
        "familySessionSecret": "",
        "accessToken": access_token,
        "refreshToken": "",
        "sskAccessToken": "",
        "sskAccessTokenExpiresIn": 0,
        "rsaPublicKey": "",
    }
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, CONFIG_FILE)


def get_session_for_pc(redirect_url: str, sson: str = "") -> dict:
    """用扫码回调地址换取上传用 sessionKey/sessionSecret（不保存明文密码）。"""
    params = {
        "redirectURL": redirect_url,
        "rand": str(int(time.time() * 1000)),
        "clientType": "TELEPC",
        "version": "7.1.8.0",
        "channelId": "web_cloud.189.cn",
    }
    s = requests.Session()
    s.headers.update({
        "User-Agent": "desktop",
        "Accept": "application/json;charset=UTF-8",
    })
    if sson:
        # 与官方客户端保持一致：SSON 属于 e.189.cn 登录域。
        s.cookies.set("SSON", sson, domain="e.189.cn")
    r = s.post("https://api.cloud.189.cn/getSessionForPC.action",
               params=params, timeout=TIMEOUT)
    if r.status_code != 200:
        raise TianyiWebError(
            f"换取上传会话失败 HTTP {r.status_code}: {r.text[:300]}")
    try:
        data = r.json()
    except ValueError as exc:
        raise TianyiWebError("换取上传会话返回不是 JSON") from exc
    key = str(data.get("sessionKey") or "").strip()
    secret = str(data.get("sessionSecret") or "").strip()
    if not key or not secret:
        msg = data.get("res_message") or data.get("msg") or "没有返回 sessionKey"
        raise TianyiWebError(f"换取上传会话失败：{msg}")
    save_session(key, secret, str(data.get("accessToken") or ""))
    return {"sessionKey": key, "sessionSecret": secret,
            "accessToken": str(data.get("accessToken") or "")}



def session() -> requests.Session:
    cookie = _cookie()
    if not cookie:
        raise TianyiWebError("天翼尚未登录")
    s = requests.Session()
    s.headers.update(HEADERS)
    s.cookies.set("COOKIE_LOGIN_USER", cookie, domain=".cloud.189.cn")
    return s


def _get_json(path: str, params: dict | None = None) -> dict:
    s = session()
    r = s.get(BASE + path, params=params or {}, timeout=TIMEOUT)
    if r.status_code != 200:
        raise TianyiWebError(f"天翼接口 HTTP {r.status_code}")
    try:
        data = r.json()
    except ValueError as exc:
        raise TianyiWebError("天翼接口返回不是 JSON") from exc
    if data.get("res_code") not in (None, 0):
        raise TianyiWebError(str(data.get("res_message") or "天翼接口失败"))
    return data


def user_info() -> dict:
    return _get_json("/api/open/user/getUserInfoForPortal.action")


def list_files(folder_id: str = "-11", page_size: int = 60) -> list[dict]:
    data = _get_json("/api/open/file/listFiles.action", {
        "folderId": folder_id, "pageNum": "1",
        "pageSize": str(page_size), "mediaType": "0",
    })
    items = ((data.get("fileListAO") or {}).get("fileList") or [])
    out: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        size = int(item.get("size") or 0)
        out.append({
            "name": name,
            "size": size,
            "modified": str(item.get("lastOpTime") or item.get("createDate") or ""),
            "is_dir": bool(item.get("isDir")) or item.get("mediaType") == 1,
        })
    return out


def state() -> dict:
    info = user_info()
    capacity = int(info.get("capacity") or 0)
    available = int(info.get("available") or 0)
    used = max(0, capacity - available)
    return {
        "uid": int(str(info.get("domainName") or 0).strip() or 0),
        "account": str(info.get("loginName") or ""),
        "nickname": str((info.get("userExtResp") or {}).get("nickName") or ""),
        "total": capacity,
        "used": used,
        "available": available,
        "files": list_files(),
    }


_UPLOAD_BASE = "https://upload.cloud.189.cn"
_SLICE_SIZE = 10 << 20
_DECODE_FIELDS = ("familyId,parentFolderId,fileName,fileMd5,fileSize,sliceMd5,"
                  "sliceSize,albumId,extend,lazyCheck,isLog")


def _aes_params(params: dict, secret: str) -> str:
    """复刻官方客户端的 AES-ECB + PKCS7，加密上传参数。"""
    key = secret[:16].encode("utf-8")
    raw = "&".join(f"{k}={v}" for k, v in params.items()).encode("utf-8")
    pad = 16 - len(raw) % 16
    raw += bytes([pad]) * pad
    return AES.new(key, AES.MODE_ECB).encrypt(raw).hex()


def _sign_headers(method: str, path: str, encrypted: str) -> dict:
    token = _app_token()
    key = str(token.get("sessionKey") or "").strip()
    secret = str(token.get("sessionSecret") or "").strip()
    if not key or not secret:
        raise TianyiWebError("天翼上传会话未授权，请重新扫码登录")
    date = formatdate(timeval=None, localtime=False, usegmt=True)
    data = (f"SessionKey={key}&Operate={method}&RequestURI={path}"
            f"&Date={date}&params={encrypted}")
    signature = hmac.new(secret.encode("utf-8"), data.encode("utf-8"),
                         hashlib.sha1).hexdigest()
    return {
        "Date": date,
        "SessionKey": key,
        "Signature": signature,
        "X-Request-ID": str(uuid.uuid4()),
        "user-agent": "desktop",
        "Accept": "application/json;charset=UTF-8",
        "decodefields": _DECODE_FIELDS,
    }


def _upload_requests(method: str, path: str, params: dict) -> dict:
    encrypted = _aes_params(params, str(_app_token().get("sessionSecret") or ""))
    headers = _sign_headers(method, path, encrypted)
    url = _UPLOAD_BASE + path
    if method == "GET":
        r = requests.get(url, params={"params": encrypted}, headers=headers,
                         timeout=120)
    else:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        r = requests.post(url, data={"params": encrypted}, headers=headers,
                          timeout=120)
    if r.status_code != 200:
        raise TianyiWebError(f"天翼上传接口 HTTP {r.status_code}: {r.text[:200]}")
    try:
        data = r.json()
    except ValueError as exc:
        raise TianyiWebError("天翼上传接口返回不是 JSON") from exc
    code = str(data.get("code") or "")
    if code and code != "SUCCESS":
        raise TianyiWebError(f"天翼上传接口失败：{code} {data.get('message') or ''}")
    return data


def _md5_parts(path: Path) -> tuple[str, str, list[bytes]]:
    whole = hashlib.md5()
    part_digests: list[bytes] = []
    with open(path, "rb") as f:
        while True:
            chunk = f.read(_SLICE_SIZE)
            if not chunk:
                break
            whole.update(chunk)
            part_digests.append(hashlib.md5(chunk).digest())
    file_md5 = whole.hexdigest().upper()
    if len(part_digests) <= 1:
        slice_md5 = file_md5
    else:
        joined = "\n".join(d.hex().upper() for d in part_digests).encode("ascii")
        slice_md5 = hashlib.md5(joined).hexdigest().upper()
    return file_md5, slice_md5, part_digests


def upload_file(local_path: str, parent_folder_id: str = "-11",
                cb=lambda _m: None) -> dict:
    """上传单个文件到天翼云盘；需要扫码时换取的 sessionKey。"""
    p = Path(local_path)
    if not p.is_file():
        return {"ok": False, "msg": "要上传的不是文件"}
    if not _app_token().get("sessionKey") or not _app_token().get("sessionSecret"):
        return {"ok": False, "msg": "天翼上传需要重新扫码授权一次"}
    try:
        size = p.stat().st_size
        cb(f"计算文件校验：{p.name}")
        file_md5, slice_md5, parts = _md5_parts(p)
        payload = {
            "fileName": p.name,
            "fileSize": str(size),
            "sliceSize": str(_SLICE_SIZE),
            "extend": json.dumps({"opScene": "1", "relativepath": "",
                                  "rootfolderid": ""}, separators=(",", ":")),
            "parentFolderId": str(parent_folder_id),
            "fileMd5": file_md5,
            "sliceMd5": slice_md5,
        }
        cb("创建上传任务")
        init = _upload_requests("POST", "/person/initMultiUpload", payload)
        info = init.get("data") or {}
        upload_id = str(info.get("uploadFileId") or "")
        if not upload_id:
            raise TianyiWebError("天翼没有返回 uploadFileId")
        if int(info.get("fileDataExists") or 0) == 1:
            cb("云端已有相同文件，执行秒传提交")
            return _commit(upload_id, file_md5, slice_md5, uploaded=False)
        for idx, digest in enumerate(parts, 1):
            part_name = base64.b64encode(digest).decode("ascii")
            cb(f"获取分片地址 {idx}/{len(parts)}")
            urls = _upload_requests("GET", "/person/getMultiUploadUrls", {
                "uploadFileId": upload_id,
                "partInfo": f"{idx}-{part_name}",
            })
            target = (urls.get("uploadUrls") or {}).get(f"partNumber_{idx}") or {}
            url = str(target.get("requestURL") or "")
            if not url:
                raise TianyiWebError(f"没有拿到第 {idx} 个分片上传地址")
            headers = {}
            for item in str(target.get("requestHeader") or "").split("&"):
                if "=" in item:
                    k, v = item.split("=", 1)
                    if k:
                        headers[k] = v
            with open(p, "rb") as f:
                f.seek((idx - 1) * _SLICE_SIZE)
                chunk = f.read(_SLICE_SIZE)
            cb(f"上传分片 {idx}/{len(parts)}")
            r = requests.put(url, data=chunk, headers=headers, timeout=180)
            if r.status_code != 200:
                raise TianyiWebError(
                    f"第 {idx} 个分片上传失败 HTTP {r.status_code}: {r.text[:160]}")
        cb("提交上传")
        return _commit(upload_id, file_md5, slice_md5, uploaded=True)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "msg": str(exc)}


def _commit(upload_id: str, file_md5: str, slice_md5: str,
            uploaded: bool) -> dict:
    params = {"uploadFileId": upload_id, "opertype": "1",
              "ResumePolicy": "1", "isLog": "0"}
    if uploaded:
        params.update({"fileMd5": file_md5, "sliceMd5": slice_md5,
                       "lazyCheck": "1"})
    result = _upload_requests("POST", "/person/commitMultiUploadFile", params)
    file_info = result.get("file") or {}
    return {"ok": True, "id": str(file_info.get("userFileId") or upload_id),
            "name": str(file_info.get("fileName") or ""),
            "size": int(file_info.get("fileSize") or 0)}

