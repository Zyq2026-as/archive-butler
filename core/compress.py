"""7-Zip 压缩/解压：供「仅复制副本 + 归档后压缩」使用。"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import settings

SEVENZIP_CANDIDATES = [
    str(Path.home() / "Tools" / "7-Zip" / "7z.exe"),
    str(Path.home() / "Tools" / "7-Zip" / "7z.exe"),
    str(Path.home() / "Tools" / "7-Zip" / "7z.exe"),
]
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_LOW_PRIORITY = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def sevenzip_exe() -> str:
    configured = str(settings.load().get("sevenzip_path", "") or "").strip()
    if configured and Path(configured).is_file():
        return configured
    for p in SEVENZIP_CANDIDATES:
        if Path(p).exists():
            return p
    return ""


def _run(args: list[str], timeout: int = 3600, cwd: str | None = None) -> tuple[int, str]:
    try:
        p = subprocess.run(args, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=timeout,
                           cwd=cwd, creationflags=_CREATE_NO_WINDOW | _LOW_PRIORITY)
        return p.returncode, ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
    except Exception as exc:  # noqa: BLE001
        return 1, str(exc)


def _compress_to_arc(src: Path, arc: Path, cb, level: int | None = None) -> dict:
    exe = sevenzip_exe()
    if not exe:
        return {"ok": False, "msg": "找不到 7-Zip（E:\\7-Zip\\7z.exe）"}
    if not src.exists():
        return {"ok": False, "msg": "要压缩的路径不存在"}
    if arc.exists():
        return {"ok": False, "msg": f"压缩包已存在：{arc}"}
    cb("7z 压缩中（大目录可能需要较长时间）…")
    if level is None:
        try:
            level = int(settings.load().get("compress_level", 9) or 9)
        except Exception:  # noqa: BLE001
            level = 9
    level = max(1, min(9, int(level)))
    rc, out = _run([
        exe, "a", str(arc), src.name, "-t7z", f"-mx={level}", "-m0=lzma2",
        "-md=256m", "-mfb=273", "-ms=on", "-mmt=4", "-bso0", "-bsp0",
    ], timeout=6 * 3600, cwd=str(src.parent))
    if rc != 0 or not arc.exists():
        try:
            arc.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "msg": "7z 压缩失败：" + out[-400:]}
    rc2, out2 = _run([exe, "t", str(arc), "-bso0", "-bsp0"], timeout=3600)
    if rc2 != 0:
        try:
            arc.unlink(missing_ok=True)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "msg": "7z 压缩包完整性校验失败：" + out2[-300:]}
    return {"ok": True, "msg": "压缩完成", "path": str(arc),
            "size": arc.stat().st_size}


def compress(folder: str, cb=lambda _m: None, level: int | None = None) -> dict:
    """把目录压成同名 .7z；成功返回压缩包路径，不删除原目录。"""
    src = Path(folder)
    if not src.is_dir():
        return {"ok": False, "msg": "要压缩的目录不存在"}
    return _compress_to_arc(src, src.with_name(src.name + ".7z"), cb, level)


def compress_to(path: str, archive_path: str, cb=lambda _m: None,
                level: int | None = None) -> dict:
    """把文件或目录压到指定 .7z 路径（供云盘上传前的统一压缩使用）。"""
    src = Path(path)
    arc = Path(archive_path)
    if not src.exists():
        return {"ok": False, "msg": "要压缩的路径不存在"}
    if not (src.is_dir() or src.is_file()):
        return {"ok": False, "msg": "不是文件或文件夹"}
    if arc.suffix.lower() != ".7z":
        arc = arc.with_suffix(".7z")
    arc.parent.mkdir(parents=True, exist_ok=True)
    return _compress_to_arc(src, arc, cb, level)


def compress_any(path: str, cb=lambda _m: None, level: int | None = None) -> dict:
    """压缩文件或目录，压缩包放在源文件旁边。"""
    src = Path(path)
    if src.is_dir():
        return compress(str(src), cb, level)
    if not src.is_file():
        return {"ok": False, "msg": "要压缩的文件不存在"}
    return _compress_to_arc(src, src.with_name(src.name + ".7z"), cb, level)


def extract(archive: str, out_dir: str) -> tuple[bool, str]:
    exe = sevenzip_exe()
    if not exe:
        return False, "找不到 7-Zip（E:\\7-Zip\\7z.exe）"
    if not Path(archive).is_file():
        return False, "压缩包不存在"
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    rc, out = _run([exe, "x", archive, "-o" + out_dir, "-y", "-bso0", "-bsp0"],
                   timeout=6 * 3600)
    if rc == 0:
        return True, ""
    return False, "7z 解压失败：" + out[-400:]
