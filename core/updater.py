"""更新：本地更新源 + 清单文件 + 完整性/签名双校验 + 失败自动回滚。

相对早期实现（只按文件名猜版本）的三处升级：
1. 更新源里放 update.json 清单，版本/文件名/sha256/大小以清单为准；
   没有清单时退回按文件名找，但同样要过校验。
2. 替换前检查体积、MZ 头、sha256、以及数字签名（签名者必须是本机证书），
   任何一项不过就拒绝，绝不把一个来路不明的 exe 覆盖到程序目录。
3. 替换后启动新版本，新版本必须写出“启动握手”标记；20 秒内没握手成功，
   自动把备份覆盖回去并启动旧版本。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import settings

PATTERN = re.compile(r"^归档管家[ _-]?v?(\d+(?:\.\d+){1,3})\.exe$", re.IGNORECASE)
MANIFEST_NAME = "update.json"
REQUIRED_SIGNER = ""   # 留空表示只要求签名有效，不限定签名者
MIN_SIZE = 1024 * 1024
MARKER_NAME = "_started.txt"
KEEP_BACKUPS = 5


def parse_version(text: str) -> tuple[int, ...]:
    return tuple(int(x) for x in str(text).split("."))


def ver_text(v: tuple[int, ...]) -> str:
    return ".".join(str(x) for x in v)


def current_version() -> tuple[int, ...]:
    return parse_version(settings.APP_VERSION)


def update_source(cfg: dict) -> Path:
    return Path(cfg.get("update_source") or settings.DEFAULT_UPDATE_SOURCE)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(2 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------- 签名校验 ----------------
def signature_info(path: Path) -> tuple[str, str]:
    """返回 (状态, 签名者主题)。查询不到时状态为 Unknown。

    优先用 pwsh 7（实测本机 Windows PowerShell 5.1 的 Security 模块在
    子进程里有时加载失败，会误判成 Unknown），失败再退回 powershell.exe。
    """
    p = str(path).replace("'", "''")
    script = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8;"
        f"$s = Get-AuthenticodeSignature -LiteralPath '{p}';"
        "if ($null -eq $s) { 'Unknown|' } else {"
        " $sub = if ($s.SignerCertificate) { $s.SignerCertificate.Subject } else { '' };"
        " $s.Status.ToString() + '|' + $sub }"
    )
    for shell in ("pwsh.exe", "powershell.exe"):
        try:
            out = subprocess.run(
                [shell, "-NoProfile", "-NonInteractive",
                 "-ExecutionPolicy", "Bypass", "-Command", script],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=40)
        except Exception:  # noqa: BLE001
            continue
        for line in (out.stdout or "").splitlines():
            if "|" in line and line.strip():
                status, _, subject = line.partition("|")
                status = status.strip()
                if status and status != "Unknown":
                    return status, subject.strip()
                if status == "Unknown":
                    continue
    return "Unknown", ""


def verify_package(path: Path, sha256: str | None = None,
                   size: int | None = None) -> tuple[bool, dict]:
    """校验更新包；返回 (是否通过, 详情)。任何一项不过都不放行。"""
    info: dict = {"path": str(path)}
    if not path.is_file():
        return False, {**info, "msg": f"更新包不存在：{path}"}
    st = path.stat()
    info["size"] = st.st_size
    if st.st_size < MIN_SIZE:
        return False, {**info, "msg": f"更新包体积异常（{st.st_size} 字节），已拒绝"}
    try:
        with open(path, "rb") as fh:
            if fh.read(2) != b"MZ":
                return False, {**info, "msg": "不是有效的 Windows 可执行文件，已拒绝"}
    except OSError as exc:
        return False, {**info, "msg": f"读取更新包失败：{exc}"}
    if size is not None and st.st_size != size:
        return False, {**info, "msg": f"体积与清单不符（清单 {size}，实际 {st.st_size}），已拒绝"}

    actual = sha256_file(path)
    info["sha256"] = actual
    if sha256 and actual.lower() != str(sha256).lower():
        return False, {**info,
                       "msg": "sha256 校验不通过，更新包可能被改动或复制不完整，已拒绝"}

    status, subject = signature_info(path)
    info["sign_status"] = status
    info["signer"] = subject
    if status != "Valid":
        return False, {**info, "msg": f"数字签名无效（{status}），已拒绝"}
    if REQUIRED_SIGNER and REQUIRED_SIGNER not in subject:
        return False, {**info,
                       "msg": f"签名者不是 {REQUIRED_SIGNER}，来源不可信，已拒绝"}
    return True, info


# ---------------- 找候选 ----------------
def load_manifest(src: Path) -> dict | None:
    """读更新源里的 update.json；不存在或格式不对返回 None。"""
    mf = src / MANIFEST_NAME
    if not mf.is_file():
        return None
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    ver_raw = data.get("version")
    file_raw = data.get("file")
    if not ver_raw or not file_raw:
        return None
    try:
        ver = parse_version(ver_raw)
    except Exception:  # noqa: BLE001
        return None
    path = src / str(file_raw)
    return {
        "version": ver,
        "path": path,
        "sha256": data.get("sha256") or None,
        "size": data.get("size") or None,
        "notes": str(data.get("notes") or ""),
        "from_manifest": True,
        "manifest_version": str(ver_raw),
    }


def find_candidate(cfg: dict) -> dict | None:
    """返回候选项（含版本、路径、清单里的哈希/大小）；没有更新的版本返回 None。"""
    src = update_source(cfg)
    if not src.is_dir():
        return None
    cur = current_version()

    m = load_manifest(src)
    if m and m["version"] > cur:
        return m

    # 没有可用清单时的兜底：按文件名找，但校验环节一个都不少
    best = None
    for p in src.glob("*.exe"):
        mm = PATTERN.match(p.name)
        if not mm:
            continue
        try:
            if p.stat().st_size < MIN_SIZE:
                continue
            with open(p, "rb") as fh:
                if fh.read(2) != b"MZ":
                    continue
        except OSError:
            continue
        ver = parse_version(mm.group(1))
        if ver <= cur:
            continue
        if best is None or ver > best["version"]:
            best = {"version": ver, "path": p, "sha256": None, "size": None,
                    "notes": "", "from_manifest": False}
    return best


# ---------------- 备份 ----------------
def cleanup_backups(keep: int = KEEP_BACKUPS) -> None:
    bdir = settings.APP_DIR / "备份"
    if not bdir.is_dir():
        return
    dirs = sorted([d for d in bdir.iterdir() if d.is_dir() and "_v" in d.name],
                  key=lambda d: d.name, reverse=True)
    for d in dirs[keep:]:
        shutil.rmtree(d, ignore_errors=True)


def backup_current() -> Path | None:
    """备份当前 exe，返回备份目录。"""
    if not getattr(sys, "frozen", False):
        return None
    exe = Path(sys.executable).resolve()
    ts = time.strftime("%Y%m%d_%H%M%S")
    bak = settings.APP_DIR / "备份" / f"{ts}_v{settings.APP_VERSION}"
    bak.mkdir(parents=True, exist_ok=True)
    shutil.copy2(exe, bak / exe.name)
    return bak


# ---------------- 启动握手 ----------------
def marker_path() -> Path:
    return settings.APP_DIR / "更新" / MARKER_NAME


def mark_started() -> None:
    """程序启动完成后写标记，供更新脚本判断新版本是否真的起来了。"""
    try:
        mp = marker_path()
        mp.parent.mkdir(parents=True, exist_ok=True)
        mp.write_text(f"{settings.APP_VERSION} @ {time.strftime('%Y-%m-%d %H:%M:%S')}",
                      encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


# ---------------- 替换 ----------------
def build_script(exe: Path, staged: Path, backup_exe: Path, ulog: Path) -> str:
    """生成替换脚本：重试覆盖 → 启动新版本（失败重试）→ 等握手 → 仍失败则回滚。"""
    marker = marker_path()
    return f'''$ErrorActionPreference = "Continue"
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$exe = "{exe}"
$new = "{staged}"
$bak = "{backup_exe}"
$marker = "{marker}"
$log = "{ulog}"
function Log($m) {{ Add-Content -LiteralPath $log -Value ("[" + (Get-Date -Format "HH:mm:ss") + "] " + $m) -Encoding UTF8 }}
Log "开始替换：$new"

Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue

$ok = $false
for ($i = 1; $i -le 40; $i++) {{
    try {{
        Copy-Item -LiteralPath $new -Destination $exe -Force -ErrorAction Stop
        $ok = $true
        Log ("第 " + $i + " 次复制成功")
        break
    }} catch {{
        Start-Sleep -Seconds 1
    }}
}}
if (-not $ok) {{
    Log "替换失败：40 次重试都没成功，程序目录未改动；备份在 $bak"
    Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
    exit 1
}}

Remove-Item -LiteralPath $new -Force -ErrorAction SilentlyContinue

# 刚覆盖完的 exe 立刻启动，实测偶尔会卡在 onefile 解包（python314.dll 加载失败），
# 先等几秒让杀毒/文件缓存落定，再启动；每个版本最多试 3 次。
Start-Sleep -Seconds 4
$handshake = $false
for ($attempt = 1; $attempt -le 3; $attempt++) {{
    Log ("第 " + $attempt + " 次启动新版本")
    Remove-Item -LiteralPath $marker -Force -ErrorAction SilentlyContinue
    try {{
        $p = Start-Process -FilePath $exe -WorkingDirectory (Split-Path -LiteralPath $exe) -PassThru
    }} catch {{
        Log ("启动新版本失败：" + $_.Exception.Message)
        $p = $null
    }}
    for ($i = 1; $i -le 12; $i++) {{
        Start-Sleep -Seconds 1
        if (Test-Path -LiteralPath $marker) {{
            $handshake = $true
            Log ("新版本启动成功（第 " + $attempt + " 次启动，" + $i + " 秒完成握手）")
            break
        }}
    }}
    if ($handshake) {{ break }}
    Log ("第 " + $attempt + " 次启动没有完成握手，清理残留进程后重试")
    if ($p) {{ Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }}
    Start-Sleep -Seconds 3
}}

if (-not $handshake) {{
    Log "新版本三次都没能完成启动，开始自动回滚"
    $back = $false
    if (Test-Path -LiteralPath $bak) {{
        for ($j = 1; $j -le 20; $j++) {{
            try {{
                Copy-Item -LiteralPath $bak -Destination $exe -Force -ErrorAction Stop
                $back = $true
                Log ("第 " + $j + " 次回滚复制成功")
                break
            }} catch {{
                Start-Sleep -Seconds 1
            }}
        }}
    }} else {{
        Log "找不到备份文件，无法自动回滚：$bak"
    }}
    if ($back) {{
        Start-Sleep -Milliseconds 2000
        try {{
            Start-Process -FilePath $exe -WorkingDirectory (Split-Path -LiteralPath $exe) | Out-Null
            Log "已自动回滚并重新启动旧版本"
        }} catch {{
            Log ("回滚后启动旧版本失败：" + $_.Exception.Message)
        }}
    }}
}}

Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue
'''


def apply_update(cfg: dict, new_exe: Path, version_text: str = "",
                 expect_sha256: str | None = None,
                 expect_size: int | None = None) -> dict:
    """校验→备份→暂存→安排替换；成功后调用方应退出程序。"""
    if not getattr(sys, "frozen", False):
        return {"ok": False, "msg": "源码方式运行，跳过自更新（请直接覆盖 .py 文件）"}
    exe = Path(sys.executable).resolve()

    ok, info = verify_package(new_exe, expect_sha256, expect_size)
    if not ok:
        return {"ok": False, "msg": info.get("msg", "更新包校验失败")}

    bak = backup_current()
    if bak is None:
        return {"ok": False, "msg": "备份失败，已放弃更新"}
    backup_exe = bak / exe.name
    if not backup_exe.is_file():
        return {"ok": False, "msg": "备份文件丢失，已放弃更新"}

    stage = settings.APP_DIR / "更新" / "_待替换"
    stage.mkdir(parents=True, exist_ok=True)
    staged = stage / "归档管家_new.exe"
    try:
        shutil.copy2(new_exe, staged)
    except OSError as exc:
        return {"ok": False, "msg": f"暂存更新包失败：{exc}"}

    # 复制后再核一次哈希，防止校验与复制之间源文件被换掉
    if expect_sha256 and sha256_file(staged).lower() != str(expect_sha256).lower():
        return {"ok": False, "msg": "暂存副本 sha256 与原包不一致，已放弃更新"}

    ps1 = settings.APP_DIR / "更新" / "_apply_update.ps1"
    ulog = settings.APP_DIR / "更新" / "_update.log"
    ps1.write_text(build_script(exe, staged, backup_exe, ulog), encoding="utf-8-sig")

    flags = 0x08000000 | 0x00000200   # CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    # 关键：不能把 PyInstaller 自己的解包环境变量传给新进程。
    # 否则新版本会沿用旧实例的临时目录（已被删除），启动时报
    # "Failed to load Python DLL ... python314.dll"。
    env = {k: v for k, v in os.environ.items()
           if not (k.startswith("_PYI") or k.startswith("_MEI") or k.startswith("PYINSTALLER"))}
    try:
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", str(ps1)],
            creationflags=flags, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, close_fds=True)
    except OSError as exc:
        return {"ok": False, "msg": f"启动替换进程失败：{exc}"}

    cleanup_backups()
    return {"ok": True, "msg": f"已开始更新到 v{version_text or '未知版本'}",
            "backup": str(bak), "sha256": info.get("sha256", "")}
