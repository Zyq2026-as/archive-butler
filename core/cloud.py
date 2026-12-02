"""云盘后端：阿里云盘 + 百度网盘 + 天翼云盘（分别记账，不合并容量）。"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import tianyi_web

ALI_EXE_CANDIDATES = [
    str(Path.home() / "Tools" / "aliyunpan" / "aliyunpan.exe"),
    str(Path.home() / "Tools" / "aliyunpan" / "aliyunpan.exe"),
    str(Path.home() / "Tools" / "aliyunpan" / "aliyunpan.exe"),
]
ALI_CONFIG = str(Path.home() / "Tools" / "aliyunpan" / "config")
BAIDU_EXE_CANDIDATES = [
    str(Path.home() / "Tools" / "BaiduPCS-Go" / "BaiduPCS-Go.exe"),
    str(Path.home() / "Tools" / "BaiduPCS-Go" / "BaiduPCS-Go.exe"),
    str(Path.home() / "Tools" / "BaiduPCS-Go" / "BaiduPCS-Go.exe"),
]
BAIDU_CONFIG = str(Path.home() / "Tools" / "BaiduPCS-Go" / "config")
BAIDU_CONFIG_FILE = Path(BAIDU_CONFIG) / "pcs_config.json"
TIANYI_EXE_CANDIDATES = [
    str(Path.home() / "Tools" / "cloud189-safe" / "cloud189.exe"),
    str(Path.home() / "Tools" / "cloud189-safe" / "cloud189.exe"),
]
TIANYI_CONFIG = str(Path.home() / "ArchiveButlerData" / "天翼配置")
TIANYI_CONFIG_FILE = Path(TIANYI_CONFIG) / "cloud189_config.json"
TIANYI_SAFE_CONFIG = str(Path(TIANYI_CONFIG) / "cloud189_safe.json")
REMOTE = "/软件归档"
LOCAL_ROOT = str(Path.home() / "SoftwareArchive")
# 默认锁定“资源库”，避免当前网盘被切到“备份盘”后，上传内容在客户端看不到
ALI_DRIVE_ID = ""


def _ali_drive_args() -> list[str]:
    """返回阿里云盘网盘ID参数；配置 ali_drive_id 可覆盖。"""
    try:
        from . import settings
        did = str(settings.load().get("ali_drive_id") or ALI_DRIVE_ID).strip()
    except Exception:  # noqa: BLE001
        did = ALI_DRIVE_ID
    return ["--driveId", did] if did else []


def local_root() -> str:
    """本地归档目录，跟随设置中心的“归档库目录”。"""
    try:
        from . import settings
        return str(settings.load().get("archive_root") or LOCAL_ROOT)
    except Exception:  # noqa: BLE001
        return LOCAL_ROOT

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


@dataclass
class CloudFile:
    name: str
    size: str
    modified: str
    is_dir: bool = False


@dataclass
class CloudState:
    provider: str
    ok: bool = False
    uid: int = 0
    account: str = ""
    total: str = ""
    used: str = ""
    ratio: str = ""
    message: str = ""
    files: list[CloudFile] = field(default_factory=list)


def _exe(candidates: list[str]) -> str:
    for p in candidates:
        if Path(p).exists():
            return p
    return ""


def size_bytes(text: str) -> int:
    m = re.match(r"\s*([0-9.]+)\s*([KMGT]?B|[KMGT])", str(text), re.I)
    if not m:
        return 0
    n = float(m.group(1))
    unit = m.group(2).upper()
    if not unit.endswith("B"):
        unit += "B"
    return int(n * {"B": 1, "KB": 1024, "MB": 1024 ** 2,
                    "GB": 1024 ** 3, "TB": 1024 ** 4}.get(unit, 1))


def human(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"


def _emit(cb, msg: str, kind: str = "") -> None:
    """兼容只接收一个参数的 UI 回调。"""
    try:
        cb(msg, kind)
    except TypeError:
        try:
            cb(msg)
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


def ali_exe() -> str:
    return _exe(ALI_EXE_CANDIDATES)


def baidu_exe() -> str:
    return _exe(BAIDU_EXE_CANDIDATES)


def tianyi_exe() -> str:
    return _exe(TIANYI_EXE_CANDIDATES)


def tianyi_safe_ready() -> bool:
    """上传授权是否已就绪（cloud189-safe 的 sessionKey/sessionSecret）。"""
    try:
        cfg = json.loads(Path(TIANYI_SAFE_CONFIG).read_text(encoding="utf-8"))
        ses = cfg.get("session") or {}
        return bool(ses.get("sessionKey") and ses.get("sessionSecret"))
    except Exception:  # noqa: BLE001
        return False


def _env(provider: str) -> dict:
    env = os.environ.copy()
    if provider == "ali":
        env["ALIYUNPAN_CONFIG_DIR"] = ALI_CONFIG
    elif provider == "baidu":
        env["BAIDUPCS_GO_CONFIG_DIR"] = BAIDU_CONFIG
    else:
        env["CLOUD189_CONFIG_DIR"] = TIANYI_CONFIG
    return env


def _provider_exe(provider: str) -> str:
    if provider == "ali":
        return ali_exe()
    if provider == "baidu":
        return baidu_exe()
    return tianyi_exe()


def run(provider: str, args: list[str], timeout: int = 45) -> tuple[int, str]:
    exe = _provider_exe(provider)
    if not exe:
        return 127, "未找到云盘命令行工具"
    try:
        cmd = [exe]
        if provider == "tianyi":
            cmd += ["--config", TIANYI_SAFE_CONFIG]
        p = subprocess.run(
            cmd + args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=_env(provider),
            creationflags=_CREATE_NO_WINDOW,
        )
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception as exc:  # noqa: BLE001
        return 1, str(exc)


def _quota_fields(text: str) -> dict:
    out: dict[str, str] = {}
    m = re.search(r"账号[:：]\s*([^,，]+)", text)
    if m:
        out["account"] = m.group(1).strip()
    for key, pattern in (
        ("total", r"(?:个人空间总额|总空间|总容量)[:：]\s*([0-9.]+\s*[KMGT]?B)"),
        ("used", r"(?:个人空间已使用|已用空间|已使用空间|已使用)[:：]\s*([0-9.]+\s*[KMGT]?B)"),
        ("ratio", r"(?:比率|使用率)[:：]\s*([0-9.]+%)"),
    ):
        m = re.search(pattern, text, re.I)
        if m:
            out[key] = m.group(1).strip()
    return out


def _parse_listing(text: str) -> list[CloudFile]:
    rows: list[CloudFile] = []
    for line in text.splitlines():
        m = re.match(
            r"^\s*(?:\d+\s+)?([0-9.]+\s*[KMGT]?B|-)\s+"
            r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+(.+?)\s*$",
            line,
        )
        if not m:
            continue
        raw = m.group(3).strip()
        is_dir = raw.endswith("/") or raw.endswith("\\")
        name = raw.rstrip("/\\").strip()
        if not name:
            continue
        rows.append(CloudFile(name=name, size=m.group(1), modified=m.group(2),
                              is_dir=is_dir))
    return rows


# ---------------------------------------------------------------- 百度多账号
def _accounts_from_config() -> list[dict]:
    if not BAIDU_CONFIG_FILE.exists():
        return []
    try:
        cfg = json.loads(BAIDU_CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return []
    active = int(cfg.get("baidu_active_uid") or 0)
    raw = cfg.get("baidu_user_list") or []
    out: list[dict] = []
    seen: set[int] = set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        uid = int(item.get("uid") or item.get("id") or 0)
        if not uid or uid in seen:
            continue
        seen.add(uid)
        name = str(item.get("username") or item.get("user_name")
                   or item.get("name") or uid)
        out.append({"uid": uid, "name": name, "active": uid == active})
    if active and active not in seen:
        out.insert(0, {"uid": active, "name": str(active), "active": True})
    # 当前账号排最前，其余保持配置顺序
    out.sort(key=lambda x: (not x["active"], x["uid"]))
    return out


def baidu_accounts() -> list[dict]:
    """返回已登录的百度账号列表；当前账号在第一位。"""
    accts = _accounts_from_config()
    if accts:
        # 用 who 补齐显示名（配置里可能只有 UID）
        rc, who = run("baidu", ["who"])
        uid_m = re.search(r"uid[:\s]+(\d+)", who, re.I)
        name_m = re.search(r"用户名[:\s]+([^,，\n]+)", who)
        cur = int(uid_m.group(1)) if uid_m else 0
        if cur:
            for a in accts:
                if a["uid"] == cur:
                    a["active"] = True
                    if name_m and name_m.group(1).strip():
                        a["name"] = name_m.group(1).strip()
            accts.sort(key=lambda x: (not x["active"], x["uid"]))
        return accts
    rc, who = run("baidu", ["who"])
    m = re.search(r"uid[:\s]+(\d+)", who, re.I)
    if rc == 0 and m and int(m.group(1)) > 0:
        nm = re.search(r"用户名[:\s]+([^,，\n]+)", who)
        return [{"uid": int(m.group(1)),
                 "name": nm.group(1).strip() if nm else m.group(1),
                 "active": True}]
    return []


def baidu_activate(uid: int) -> tuple[bool, str]:
    if not uid:
        return True, ""
    rc, text = run("baidu", ["su", str(uid)], timeout=30)
    if rc != 0:
        rc, text = run("baidu", ["su", "-uid=" + str(uid)], timeout=30)
    return (rc == 0, text)


def baidu_current_uid() -> int:
    rc, who = run("baidu", ["who"])
    m = re.search(r"uid[:\s]+(\d+)", who, re.I)
    return int(m.group(1)) if rc == 0 and m else 0


def _parse_tianyi_listing(text: str) -> list[CloudFile]:
    """解析 cloudpan189-go ls 的表格输出（用 | 分列）。"""
    rows: list[CloudFile] = []
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|") or s.startswith("+-"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if len(cells) < 4:
            continue
        if cells[0] == "#" or "文件大小" in cells[1]:
            continue
        try:
            int(cells[0])
        except ValueError:
            continue
        size, modified, raw = cells[1], cells[2], cells[3]
        size = size or "-"
        is_dir = raw.endswith("/") or raw.endswith("\\")
        name = raw.rstrip("/\\").strip()
        if not name:
            continue
        rows.append(CloudFile(name=name, size=size, modified=modified,
                              is_dir=is_dir))
    return rows


def _parse_tianyi_cli_listing(text: str) -> list[CloudFile]:
    """解析 cloud189.exe ls 的表格：大小  修改时间  名称。"""
    rows: list[CloudFile] = []
    for line in text.splitlines():
        m = re.match(
            r"^\s*([0-9.]+\s*[KMGT]?B?|-)\s+"
            r"(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\s+(.+?)\s*$",
            line, re.I,
        )
        if not m:
            continue
        raw_size, modified, name = m.group(1), m.group(2), m.group(3).strip()
        if not name:
            continue
        is_dir = raw_size.strip() == "-"
        rows.append(CloudFile(name=name, size=raw_size.strip(),
                              modified=modified, is_dir=is_dir))
    return rows


def _tianyi_config() -> dict:
    if not TIANYI_CONFIG_FILE.exists():
        return {}
    try:
        return json.loads(TIANYI_CONFIG_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def tianyi_accounts() -> list[dict]:
    cfg = _tianyi_config()
    active = int(cfg.get("activeUID") or 0)
    raw = cfg.get("userList") or []
    out: list[dict] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        uid = int(item.get("uid") or 0)
        if not uid:
            continue
        name = str(item.get("nickname") or item.get("accountName")
                   or item.get("loginUserName") or uid)
        out.append({"uid": uid, "name": name, "active": uid == active})
    out.sort(key=lambda x: (not x["active"], x["uid"]))
    return out


def tianyi_current_uid() -> int:
    accts = tianyi_accounts()
    for a in accts:
        if a["active"]:
            return int(a["uid"])
    return int(accts[0]["uid"]) if accts else 0


def tianyi_activate(uid: int) -> tuple[bool, str]:
    # 网页扫码版只有一个登录态，不运行第三方 CLI 切换账号。
    return True, ""


def tianyi_login(username: str, password: str) -> tuple[bool, str]:
    # 已停用 cloudpan189-go：其依赖含恶意下载执行代码，天翼改为官方网页扫码。
    return False, "密码登录已关闭，请使用「扫码登录天翼」"


def load_state(provider: str, uid: int | None = None) -> CloudState:
    state = CloudState(provider=provider, uid=uid or 0)
    if provider == "ali":
        if not ali_exe():
            state.message = "未找到 aliyunpan.exe"
            return state
        rc, text = run("ali", ["quota"])
        if rc != 0:
            state.message = text or "读取阿里云盘容量失败"
            return state
        fields = _quota_fields(text)
        state.account = fields.get("account", "")
        state.total = fields.get("total", "")
        state.used = fields.get("used", "")
        state.ratio = fields.get("ratio", "")
        state.ok = bool(state.total)
        if not state.ok:
            state.message = "未读取到容量，请检查阿里云盘登录"
            return state
        rc2, listing = run("ali", ["ls", REMOTE] + _ali_drive_args())
        if rc2 == 0:
            state.files = _parse_listing(listing)
        else:
            state.message = listing[-200:] if listing else "读取云端文件失败"
        return state

    if provider == "tianyi":
        # 优先使用已验证可用的 cloud189 安全 CLI；网页 Cookie 经常因会话/IP
        # 变化返回 400，走网页会让云盘中心误显示“未登录”。
        if tianyi_exe() and tianyi_safe_ready():
            rc, df = run("tianyi", ["df"], timeout=60)
            if rc == 0:
                m = re.search(
                    r"^\s*([0-9.]+\s*[KMGT])\s+([0-9.]+\s*[KMGT])\s+"
                    r"([0-9.]+\s*[KMGT])\s+([0-9.]+%)",
                    df, re.M | re.I)
                if m:
                    total = size_bytes(m.group(1))
                    used = size_bytes(m.group(2))
                    state.total = human(total)
                    state.used = human(used)
                    state.ratio = m.group(4)
                    state.ok = bool(total)
                    try:
                        data = json.loads(Path(TIANYI_SAFE_CONFIG).read_text(
                            encoding="utf-8"))
                        login = str((data.get("session") or {}).get("loginName") or "")
                        if login:
                            local = login.split("@", 1)[0]
                            state.account = (local[:3] + "***" + local[-4:]
                                             if len(local) >= 7 else login)
                    except Exception:  # noqa: BLE001
                        pass
                    rc2, listing = run("tianyi", ["ls", REMOTE], timeout=60)
                    if rc2 == 0:
                        state.files = _parse_tianyi_cli_listing(listing)
                    else:
                        state.message = (listing[-160:] if listing
                                         else "读取天翼云端文件失败")
                    return state
                state.message = "天翼 CLI 返回的容量格式无法识别"
                return state
            state.message = df[-200:] if df else "读取天翼容量失败"
            return state

        accts = tianyi_accounts()
        if not accts:
            state.message = "未登录天翼云盘，点「登录天翼」"
            return state
        try:
            data = tianyi_web.state()
        except Exception as exc:  # noqa: BLE001
            state.message = "天翼网页接口读取失败：" + str(exc)
            return state
        state.uid = int(data.get("uid") or (uid or 0))
        state.account = str(data.get("nickname") or data.get("account") or "")
        total = int(data.get("total") or 0)
        used = int(data.get("used") or 0)
        state.total = human(total)
        state.used = human(used)
        state.ratio = f"{used / total:.0%}" if total else ""
        state.ok = bool(total)
        for f in data.get("files") or []:
            size = int(f.get("size") or 0)
            state.files.append(CloudFile(
                name=str(f.get("name") or ""),
                size=human(size) if size > 0 else "-",
                modified=str(f.get("modified") or ""),
                is_dir=bool(f.get("is_dir")),
            ))
        return state

    if not baidu_exe():
        state.message = "未找到 BaiduPCS-Go.exe"
        return state
    if uid:
        ok, msg = baidu_activate(uid)
        if not ok:
            state.message = "切换百度账号失败：" + (msg[-160:] if msg else "")
            return state
    rc, who = run("baidu", ["who"])
    m = re.search(r"uid[:\s]+(\d+)", who, re.I)
    if rc != 0 or not m or int(m.group(1)) == 0:
        state.message = "未登录百度网盘"
        return state
    state.uid = int(m.group(1))
    nm = re.search(r"用户名[:\s]+([^,，\n]+)", who)
    state.account = nm.group(1).strip() if nm else str(state.uid)
    rc2, quota = run("baidu", ["quota"])
    if rc2 != 0:
        state.message = quota or "读取百度容量失败"
        return state
    fields = _quota_fields(quota)
    state.total = fields.get("total", "")
    state.used = fields.get("used", "")
    state.ratio = fields.get("ratio", "")
    state.ok = bool(state.total)
    if not state.ok:
        state.message = quota[:200]
        return state
    rc3, listing = run("baidu", ["ls", REMOTE], timeout=60)
    if rc3 == 0:
        state.files = _parse_listing(listing)
    else:
        state.message = listing[-200:] if listing else "读取云端文件失败"
    return state


def _stream(provider: str, args: list[str], cb, uid: int | None = None) -> int:
    exe = _provider_exe(provider)
    if not exe:
        cb("未找到云盘命令行工具")
        return 127
    p = subprocess.Popen(
        ([exe, "--config", TIANYI_SAFE_CONFIG] if provider == "tianyi" else [exe]) + args,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        env=_env(provider),
        creationflags=_CREATE_NO_WINDOW,
    )
    assert p.stdout is not None
    for line in p.stdout:
        cb(line.rstrip())
    return p.wait()


def _inside(path: Path, root: Path) -> bool:
    try:
        a = os.path.normcase(os.path.normpath(str(path)))
        b = os.path.normcase(os.path.normpath(str(root)))
        return a == b or a.startswith(b + "\\")
    except Exception:  # noqa: BLE001
        return False


def _upload_staging_root() -> Path:
    from . import settings
    cfg = settings.load()
    return Path(cfg.get("cloud_compress_staging")
                or (Path(local_root()) / "_云端压缩"))


def _skip_upload_item(path: Path) -> bool:
    """跳过临时/压缩工作目录，避免把压缩包再次压进压缩包。"""
    if path.name.startswith("_"):
        return True
    from . import settings
    cfg = settings.load()
    for key in ("drop_staging_root", "cloud_compress_staging"):
        raw = str(cfg.get(key) or "").strip()
        if raw and _inside(path, Path(raw)):
            return True
    return False


def _prepare_cloud_package(src: Path, staging: Path, cb) -> tuple[Path | None, str]:
    """把归档项压成 7z；已经是 .7z 的直接复用。返回 (包路径, 错误)。"""
    from . import compress
    if src.is_file() and src.suffix.lower() == ".7z":
        return src, ""
    # 压缩包名带日期，避免云端同名文件被 --skip 跳过而看不到新内容
    stamp = time.strftime("%Y%m%d")
    arc = staging / f"{src.name}_{stamp}.7z"
    i = 2
    while arc.exists():
        arc = staging / f"{src.name}_{stamp}_{i}.7z"
        i += 1
    r = compress.compress_to(str(src), str(arc), cb)
    if not r.get("ok"):
        return None, str(r.get("msg") or "7z 压缩失败")
    return Path(r["path"]), ""


def upload(provider: str, cb, uid: int | None = None,
           paths: list[str] | None = None) -> int:
    """上传归档库到云盘；所有归档项先 7z 极限压缩，再上传。

    paths 为 None 时上传整个归档库；指定 paths 时只上传这些归档项，
    供「归档选中后自动上云」复用。
    """
    if provider == "tianyi":
        if not tianyi_exe() or not tianyi_safe_ready():
            _emit(cb, "天翼上传授权未完成：请先在云盘中心点「登录天翼」完成扫码授权。")
            return 1
    elif provider not in ("ali", "baidu"):
        _emit(cb, "未知云盘：" + provider)
        return 1
    if not _provider_exe(provider):
        _emit(cb, "未找到云盘命令行工具")
        return 1
    if uid and provider == "baidu":
        ok, msg = baidu_activate(uid)
        if not ok:
            _emit(cb, "切换百度账号失败：" + (msg[-160:] if msg else ""))
            return 1

    if paths is None:
        root = Path(local_root())
        if not root.exists():
            _emit(cb, "本地归档目录不存在：" + local_root())
            return 1
        items = [p for p in sorted(root.iterdir(), key=lambda p: p.name.lower())
                 if not _skip_upload_item(p)]
    else:
        items = [Path(p) for p in paths if p]
        items = [p for p in items if p.exists()]

    if not items:
        _emit(cb, "没有可上传的归档项")
        return 0

    from . import settings
    cfg = settings.load()
    staging = _upload_staging_root() / time.strftime("%Y%m%d_%H%M%S")
    staging.mkdir(parents=True, exist_ok=True)
    keep_zip = bool(cfg.get("cloud_keep_staged_zip", False))
    failures = 0
    total = len(items)
    _emit(cb, f"准备压缩并上传 {total} 项到 {REMOTE} …")
    try:
        for idx, src in enumerate(items, 1):
            if paths is None and _skip_upload_item(src):
                continue
            _emit(cb, f"[{idx}/{total}] 压缩：{src.name}")
            pkg, err = _prepare_cloud_package(src, staging,
                                              lambda m: _emit(cb, "      " + str(m)))
            if pkg is None:
                failures += 1
                _emit(cb, f"压缩失败：{src.name}：{err}", "err")
                continue
            _emit(cb, f"[{idx}/{total}] 上传：{pkg.name}")
            rc = upload_file(provider, str(pkg), REMOTE,
                             lambda m: _emit(cb, "      " + str(m)))
            if rc != 0:
                failures += 1
                _emit(cb, f"上传失败：{pkg.name}，压缩包保留在 {pkg}", "err")
                continue
            _emit(cb, f"完成：{pkg.name}", "ok")
            if not keep_zip and pkg != src:
                try:
                    pkg.unlink(missing_ok=True)
                except OSError as exc:
                    _emit(cb, f"压缩包未能删除：{exc}", "warn")
    finally:
        try:
            if staging.exists() and not any(staging.iterdir()):
                staging.rmdir()
        except OSError:
            pass
    return 0 if failures == 0 else 1


def download(provider: str, cb, uid: int | None = None) -> int:
    if provider == "ali":
        return _stream("ali", ["download", "--saveto", str(Path.home() / "SoftwareArchive"), REMOTE], cb)
    if provider == "tianyi":
        cb("天翼云盘扫码登录版目前支持查看容量和文件；下载请使用天翼云盘网页版。")
        return 1
    if uid:
        ok, msg = baidu_activate(uid)
        if not ok:
            cb("切换百度账号失败：" + (msg[-160:] if msg else ""))
            return 1
    rc = _stream("baidu", ["download", REMOTE, "--saveto", local_root(),
                           "--mtime", "--retry", "3"], cb, uid)
    if rc != 0:
        cb("默认模式失败，尝试 pcs 模式…")
        rc = _stream("baidu", ["download", REMOTE, "--saveto", local_root(),
                               "--mtime", "--retry", "3", "--mode", "pcs"], cb, uid)
    return rc


def upload_file(provider: str, local_file: str, remote_dir: str, cb) -> int:
    """上传单个文件到指定云盘目录，供拖入归档使用。"""
    p = Path(local_file)
    if not p.is_file():
        cb("要上传的文件不存在：" + local_file)
        return 1
    if provider == "tianyi":
        if not tianyi_exe():
            cb("未找到 cloud189.exe")
            return 1
        if not tianyi_safe_ready():
            cb("天翼上传授权未完成：请先在云盘中心点「登录天翼」完成扫码授权。")
            return 1
        run("tianyi", ["mkdir", remote_dir], timeout=60)
        remote_path = remote_dir.rstrip("/") + "/" + p.name
        return _stream("tianyi", ["up", "--input", str(p), "--path", remote_path,
                                 "--policy", "overwrite", "-p", "2"], cb)
    if provider == "ali":
        run("ali", ["mkdir", remote_dir] + _ali_drive_args(), timeout=30)
        return _stream("ali", ["upload", "--skip", "-p", "2", "--retry", "3",
                               "--timeout", "60", str(p), remote_dir]
                       + _ali_drive_args(), cb)
    if provider == "baidu":
        run("baidu", ["mkdir", remote_dir], timeout=30)
        return _stream("baidu", ["upload", str(p), remote_dir, "--policy", "skip",
                                 "-p", "2", "-l", "1", "--retry", "3"], cb)
    cb("未知云盘：" + provider)
    return 1


def open_baidu_login() -> bool:
    """保留旧入口；新版云盘中心使用官方扫码登录。"""
    cmd = Path(__file__).resolve().parent.parent / "tools" / "百度网盘登录.cmd"
    if not cmd.exists():
        return False
    subprocess.Popen(["cmd.exe", "/k", 'title 百度网盘登录 & call "' + str(cmd) + '"'],
                     creationflags=0x00000010)
    return True

