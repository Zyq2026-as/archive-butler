"""安卓 USB 归档后端：列出设备/应用，拉取 APK 或公共目录并压成 zip。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from pathlib import Path

from . import settings

ADB_CANDIDATES = [
    str(Path.home() / "Tools" / "platform-tools" / "adb.exe"),
    str(Path.home() / "Tools" / "platform-tools" / "adb.exe"),
    r"C:\platform-tools\adb.exe",
]
ANDROID_ROOT = str(Path.home() / "SoftwareArchive" / "安卓备份")
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def backup_root() -> str:
    cfg = settings.load()
    root = os.path.normpath(str(cfg.get("android_backup_root", ANDROID_ROOT)))
    os.makedirs(root, exist_ok=True)
    return root


def manifest_path() -> str:
    return os.path.join(backup_root(), "安卓归档清单.json")


def adb_exe() -> str:
    cfg = settings.load()
    configured = str(cfg.get("android_adb_path", "") or "").strip()
    if configured and Path(configured).is_file():
        return configured
    for p in ADB_CANDIDATES:
        if Path(p).exists():
            return p
    return ""


def run(args: list[str], timeout: int = 90) -> tuple[int, str]:
    exe = adb_exe()
    if not exe:
        return 127, "未找到 adb.exe（D:\\Tools\\platform-tools\\adb.exe）"
    try:
        p = subprocess.run(
            [exe] + args, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, creationflags=_CREATE_NO_WINDOW,
        )
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception as exc:  # noqa: BLE001
        return 1, str(exc)


def devices() -> list[dict]:
    rc, text = run(["devices", "-l"], timeout=20)
    out = []
    if rc != 0:
        return out
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = re.split(r"\s+", line)
        if len(parts) < 2 or parts[1] != "device":
            continue
        info = {"serial": parts[0], "model": "", "product": ""}
        for p in parts[2:]:
            if p.startswith("model:"):
                info["model"] = p[6:]
            elif p.startswith("product:"):
                info["product"] = p[8:]
        out.append(info)
    return out


def device_info(serial: str) -> dict:
    props = {}
    for key, prop in (("model", "ro.product.model"), ("brand", "ro.product.manufacturer"),
                      ("version", "ro.build.version.release"), ("sdk", "ro.build.version.sdk")):
        rc, text = run(["shell", "getprop", prop], timeout=20)
        props[key] = text.strip() if rc == 0 else ""
    rc, storage = run(["shell", "df", "-h", "/sdcard"], timeout=20)
    props["storage"] = storage.splitlines()[-1].strip() if rc == 0 and storage else ""
    return props


def list_apps(serial: str) -> list[dict]:
    rc, text = run(["shell", "pm", "list", "packages", "-3", "-f"], timeout=60)
    if rc != 0:
        return []
    apps = []
    seen = set()
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("package:"):
            continue
        body = line[8:]
        if "=" not in body:
            continue
        apk, pkg = body.rsplit("=", 1)
        if pkg in seen:
            continue
        seen.add(pkg)
        apps.append({"package": pkg, "apk": apk})
    apps.sort(key=lambda a: a["package"].lower())
    return apps


def app_apks(serial: str, package: str) -> list[str]:
    rc, text = run(["shell", "pm", "path", package], timeout=30)
    if rc != 0:
        return []
    return [line[8:].strip() for line in text.splitlines()
            if line.strip().startswith("package:")]


def _safe(text: str) -> str:
    return re.sub(r'[<>:"/\\|?*\s]+', "_", text).strip("._") or "android"


def _stamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def _ensure_root() -> None:
    os.makedirs(os.path.join(backup_root(), "应用"), exist_ok=True)
    os.makedirs(os.path.join(backup_root(), "文件"), exist_ok=True)


def _unique(path: str) -> str:
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    i = 2
    while os.path.exists(f"{stem}_{i}{ext}"):
        i += 1
    return f"{stem}_{i}{ext}"


def _zip_dir(src: str, dest: str) -> int:
    total = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for root, _, files in os.walk(src):
            for name in files:
                full = os.path.join(root, name)
                rel = os.path.relpath(full, src)
                z.write(full, rel)
                total += os.path.getsize(full)
    return total


def _log_record(rec: dict) -> None:
    _ensure_root()
    rows = []
    if os.path.exists(manifest_path()):
        try:
            rows = json.loads(Path(manifest_path()).read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                rows = []
        except Exception:  # noqa: BLE001
            rows = []
    rows.append(rec)
    Path(manifest_path()).write_text(json.dumps(rows, ensure_ascii=False, indent=2),
                             encoding="utf-8")


def backup_app(serial: str, package: str, cb=None) -> tuple[bool, str]:
    def say(m: str) -> None:
        if cb:
            cb(m)

    apks = app_apks(serial, package)
    if not apks:
        return False, "pm path 没有返回 APK（应用可能已卸载）"
    _ensure_root()
    temp = tempfile.mkdtemp(prefix="app_", dir=os.path.join(backup_root(), "应用"))
    try:
        used = set()
        for remote in apks:
            leaf = os.path.basename(remote.rstrip("/")) or "base.apk"
            if leaf in used:
                leaf = f"{len(used)}_{leaf}"
            used.add(leaf)
            say(f"拉取 {leaf} …")
            rc, out = run(["pull", remote, os.path.join(temp, leaf)], timeout=600)
            if rc != 0:
                return False, f"拉取失败：{out[-200:]}"
        info = (
            f"应用包名：{package}\n"
            f"来源设备：{serial}\n"
            f"备份时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"APK 文件：{'、'.join(sorted(used))}\n"
            "说明：只备份安装包，不包含应用数据；刷机或换机后需重新登录。\n"
        )
        Path(temp, "应用信息.txt").write_text(info, encoding="utf-8")
        dest = _unique(os.path.join(backup_root(), "应用",
                                    f"{_safe(package)}_{_stamp()}.zip"))
        say("压缩 …")
        raw = _zip_dir(temp, dest)
        _log_record({"type": "app", "package": package, "device": serial,
                     "archive": dest, "raw_bytes": raw,
                     "archive_bytes": os.path.getsize(dest),
                     "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                     "note": "仅安装包，不含应用数据"})
        return True, dest
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def install_apk(serial: str, apk: str, cb=None) -> tuple[bool, str]:
    """把本地 APK 安装/覆盖安装到当前 USB 设备（-r 保留数据）。"""
    def say(m: str) -> None:
        if cb:
            cb(m)

    if not serial:
        return False, "没有选择设备"
    p = Path(apk)
    if not p.is_file() or p.suffix.lower() != ".apk":
        return False, "请选择 .apk 文件"
    say(f"安装 {p.name} …")
    rc, out = run(["-s", serial, "install", "-r", "-d", str(p.resolve())], timeout=900)
    if rc == 0 and "Success" in out:
        return True, f"已安装到设备：{p.name}"
    return False, "安装失败：" + (out[-300:] or f"adb 返回码 {rc}")


def install_archive(serial: str, archive: str, cb=None) -> tuple[bool, str]:
    """从「应用」备份 zip 里取出 APK 并安装（支持 split APK）。"""
    def say(m: str) -> None:
        if cb:
            cb(m)

    p = Path(archive)
    if not p.is_file() or p.suffix.lower() != ".zip":
        return False, "请选择应用备份 zip"
    tmp = tempfile.mkdtemp(prefix="install_", dir=os.path.join(backup_root(), "应用"))
    try:
        with zipfile.ZipFile(p) as z:
            names = [n for n in z.namelist() if n.lower().endswith(".apk")]
            if not names:
                return False, "这个压缩包里没有 APK"
            z.extractall(tmp, members=names)
        apks = sorted(str(Path(tmp) / n) for n in names)
        say(f"从归档取出 {len(apks)} 个 APK，开始安装…")
        if len(apks) == 1:
            return install_apk(serial, apks[0], cb)
        rc, out = run(["-s", serial, "install-multiple", "-r", "-d"] + apks,
                      timeout=1200)
        if rc == 0 and "Success" in out:
            return True, f"已安装到设备：{p.name}"
        return False, "安装失败：" + (out[-300:] or f"adb 返回码 {rc}")
    except Exception as exc:  # noqa: BLE001
        return False, f"读取归档失败：{exc}"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def backup_dir(serial: str, remote: str, cb=None) -> tuple[bool, str]:
    def say(m: str) -> None:
        if cb:
            cb(m)

    remote = remote.strip().rstrip("/")
    if not re.match(r"^/(sdcard|storage/emulated/0)(/|$)", remote):
        return False, "只允许 /sdcard 或 /storage/emulated/0 下的公共目录"
    _ensure_root()
    temp = tempfile.mkdtemp(prefix="dir_", dir=os.path.join(backup_root(), "文件"))
    try:
        say(f"拉取 {remote} …（大目录请耐心等）")
        rc, out = run(["pull", remote, temp], timeout=1800)
        if rc != 0:
            return False, f"拉取失败：{out[-200:]}"
        leaf = os.path.basename(remote) or "sdcard"
        candidates = [os.path.join(temp, x) for x in os.listdir(temp)]
        if len(candidates) == 1 and os.path.isdir(candidates[0]):
            payload = candidates[0]
        else:
            payload = temp
        if not any(Path(payload).rglob("*")):
            return False, "设备目录为空或没有拉到内容"
        dest = _unique(os.path.join(backup_root(), "文件",
                                    f"{_safe(leaf)}_{_stamp()}.zip"))
        say("压缩 …")
        raw = _zip_dir(payload, dest)
        _log_record({"type": "files", "device": serial, "remote": remote,
                     "archive": dest, "raw_bytes": raw,
                     "archive_bytes": os.path.getsize(dest),
                     "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                     "note": "设备公共目录备份"})
        return True, dest
    finally:
        shutil.rmtree(temp, ignore_errors=True)

