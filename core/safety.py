"""安全护栏：系统目录保护 + 运行中进程检测。

原则：宁可少归档，也不碰系统关键目录和正在运行的程序。
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import psutil

from . import settings

# 永不允许归档的路径（及其所有子路径）
PROTECTED_ROOTS = [
    r"C:\Windows",
    r"C:\Program Files\Common Files",
    r"C:\Program Files\WindowsApps",
    r"C:\Program Files\Windows NT",
    r"C:\Program Files (x86)\Common Files",
    r"C:\ProgramData\Microsoft",
    r"C:\Users\Public",
    r"C:\$Recycle.Bin",
    r"C:\System Volume Information",
]

PROTECTED_USER_SUBDIRS = ["Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music"]

# 前缀保护：命中即禁止（无需精确到子路径），用于运行时、驱动、安装器元数据
PROTECTED_PREFIXES = [
    r"C:\Program Files\Common Files",
    r"C:\Program Files (x86)\Common Files",
    r"C:\Program Files\Windows Kits",
    r"C:\Program Files (x86)\Windows Kits",
    r"C:\Program Files\InstallShield Installation Information",
    r"C:\Program Files (x86)\InstallShield Installation Information",
    r"C:\Program Files\NVIDIA Corporation",
    r"C:\Program Files (x86)\NVIDIA Corporation",
    r"C:\Program Files\AMD",
    r"C:\Program Files (x86)\AMD",
    r"C:\Program Files\Python",
    r"C:\Program Files (x86)\Python",
    r"C:\ProgramData",
    r"C:\Recovery",
]


def _norm(p: str) -> str:
    return os.path.normpath(str(p)).rstrip("\\").lower()


@lru_cache(maxsize=1)
def _user_protected() -> tuple[str, ...]:
    home = Path.home()
    out = []
    for name in PROTECTED_USER_SUBDIRS:
        out.append(str(home / name))
        out.append(str(home / "OneDrive" / name))
    return tuple(out)


@lru_cache(maxsize=1)
def _protected_norm() -> tuple[tuple[str, str], ...]:
    """预先把保护路径规范化，列表刷新时不再反复 normpath。"""
    pairs: list[tuple[str, str]] = []
    for p in PROTECTED_ROOTS + list(_user_protected()):
        pairs.append((_norm(p), p))
    return tuple(pairs)


@lru_cache(maxsize=1)
def _prefix_norm() -> tuple[tuple[str, str], ...]:
    return tuple((_norm(p), p) for p in PROTECTED_PREFIXES)


def protected_reason(path: str, cfg: dict) -> str | None:
    """返回被保护的说明；未受保护返回 None。"""
    t = _norm(path)
    if not t:
        return "路径为空"
    if len(t) <= 3 and t.endswith(":"):
        return "不允许归档盘符根目录"
    if cfg.get("skip_system_paths", True):
        for n, p in _protected_norm():
            if t == n or t.startswith(n + "\\"):
                return f"属于系统/个人敏感目录：{p}"
        for n, p in _prefix_norm():
            if t == n or t.startswith(n):
                return f"属于系统运行时/驱动目录，不建议归档：{p}"
    for p in (cfg.get("archive_root", ""), str(settings.APP_DIR)):
        if not p:
            continue
        n = _norm(p)
        if t == n or t.startswith(n + "\\"):
            return "不允许归档归档库或本软件自身"
    return None


def running_hits(path: str) -> tuple[list[str], str]:
    """检测是否有进程正从该目录运行。返回 (命中进程名, 错误说明)。"""
    prefix = _norm(path) + "\\"
    hits: list[str] = []
    try:
        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                exe = proc.info.get("exe") or ""
                if not exe:
                    continue
                if _norm(exe).startswith(prefix):
                    hits.append(f"{proc.info.get('name') or '?'}(pid {proc.info['pid']})")
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
    except Exception as exc:  # noqa: BLE001
        return [], f"进程检测失败：{exc}"
    return hits, ""
