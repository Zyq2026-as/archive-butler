"""应用主程序定位。

解决“归档时抓到快捷方式/配置目录/子文件，却没归档主程序”的问题：
- .lnk 先解析快捷方式目标
- .exe 找它所属的应用根目录
- 目录优先找根目录里的主程序，找不到再向下找
- 按名称查找时，先查注册表卸载项，再查开始菜单/桌面快捷方式，最后查常见安装根目录
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

try:
    import winreg
except Exception:  # 非 Windows
    winreg = None

_EXE_BAD = (
    "unins", "uninstall", "setup", "install", "update", "updater", "helper",
    "crash", "service", "repair", "report", "feedback", "elevate", "notification",
    "squirrel", "ffmpeg", "ffprobe", "crashpad", "node.exe", "python.exe",
    "pythonw.exe", "uninstall.exe", "unins000.exe",
)
_DIR_SKIP = (".git", "node_modules", "cache", "crashpad", "logs", "temp", "tmp")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _name_match(want: str, got: str) -> bool:
    a, b = _norm(want), _norm(got)
    if not a or not b:
        return False
    return a == b or a in b or b in a


def _resolve_lnk_fields(path: str) -> tuple[str, str, str]:
    """返回快捷方式的 目标、参数、工作目录；用 UTF-8 输出避免中文乱码。"""
    q = str(path).replace("'", "''")
    sep = "[char]31"
    script = ("$OutputEncoding = [Console]::OutputEncoding = [Text.Encoding]::UTF8; "
              "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('"
              + q + "'); [Console]::Out.Write($s.TargetPath + " + sep
              + " + $s.Arguments + " + sep + " + $s.WorkingDirectory)")
    try:
        p = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True, text=True, encoding="utf-8-sig",
            errors="replace", timeout=15,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        parts = (p.stdout or "").strip().split("\x1f")
        return tuple((parts + ["", "", ""])[:3])
    except Exception:  # noqa: BLE001
        return "", "", ""


def _resolve_lnk(path: str) -> str:
    """用系统自带的 WScript.Shell 解析 .lnk，避免额外依赖。"""
    return _resolve_lnk_fields(path)[0].strip('"')


def _exe_score(exe: Path, want: str = "") -> float:
    name = exe.name.lower()
    stem = exe.stem.lower()
    score = 0.0
    if any(x in name for x in _EXE_BAD):
        score -= 100
    if want and _name_match(want, stem):
        score += 30
    try:
        score += min(exe.stat().st_size / (1024 * 1024), 500)
    except OSError:
        pass
    return score


def _main_in_dir(root: Path, want: str = "", depth: int = 2) -> Path | None:
    if not root.is_dir():
        return None
    found: list[Path] = []
    for cur, dirs, files in os.walk(root, followlinks=False):
        rel = Path(cur).relative_to(root)
        if len(rel.parts) > depth:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d.lower() not in _DIR_SKIP]
        for name in files:
            if name.lower().endswith(".exe"):
                found.append(Path(cur) / name)
    if not found:
        return None
    found.sort(key=lambda p: (_exe_score(p, want), -len(p.relative_to(root).parts)),
               reverse=True)
    for exe in found:
        if _exe_score(exe, want) > 0:
            return exe
    return None


def _app_root(exe: Path) -> Path:
    """从 exe 回到应用根目录；如果 exe 在 bin/resources/runtime 下，往上退。"""
    p = exe.parent
    for _ in range(3):
        if p.name.lower() in ("bin", "resources", "runtime", "app", "current"):
            p = p.parent
        else:
            break
    return p


def _result(app_dir: Path, exe: Path | None, reason: str) -> dict:
    return {"ok": app_dir.is_dir(), "app_dir": str(app_dir),
            "main": str(exe) if exe else "", "reason": reason}


def locate_path(path: str, want: str = "") -> dict:
    """定位一个路径对应的应用主程序/根目录。"""
    raw = os.path.normpath(str(path))
    if not os.path.exists(raw):
        return {"ok": False, "app_dir": "", "main": "", "reason": "路径不存在"}
    p = Path(raw)
    if p.is_file() and p.suffix.lower() == ".lnk":
        target, args, workdir = _resolve_lnk_fields(raw)
        target = target.strip().strip('"')
        if not target:
            return {"ok": False, "app_dir": raw, "main": "",
                    "reason": "无法解析快捷方式目标"}
        # pythonw.exe/python.exe 只是解释器，真正程序在快捷方式参数里的 .py/.pyw
        if Path(target).stem.lower() in ("python", "pythonw", "py", "pyw"):
            script = ""
            for m in re.findall(r'"([^"]+)"', args):
                if Path(m).suffix.lower() in (".py", ".pyw"):
                    script = m
                    break
            if not script:
                bare = args.strip().strip('"')
                if Path(bare).suffix.lower() in (".py", ".pyw"):
                    script = bare
            if script:
                script_path = Path(os.path.expandvars(script))
                if not script_path.is_absolute():
                    script_path = Path(workdir) / script_path
                if script_path.exists():
                    app_dir = Path(workdir) if workdir and Path(workdir).is_dir() \
                        else script_path.parent
                    return _result(app_dir, script_path, "快捷方式脚本目录")
            return {"ok": False, "app_dir": raw, "main": "",
                    "reason": "快捷方式指向通用解释器，未找到脚本"}
        return locate_path(target, want or p.stem)
    if p.is_file():
        if p.suffix.lower() not in (".exe", ".com"):
            return {"ok": False, "app_dir": str(p.parent), "main": str(p),
                    "reason": "不是可执行主程序"}
        return _result(_app_root(p), p, "可执行文件所在目录")
    # 目录：先看根目录，再向下找一层；仍在子目录则回到最近的含主程序父目录
    main = _main_in_dir(p, want, depth=2)
    if main is not None:
        return _result(_app_root(main), main, "目录内主程序")
    # 目录内没有 exe 时，看看是否有同名快捷方式，按快捷方式目标定位
    for lnk in list(p.glob("*.lnk"))[:10]:
        if want and not _name_match(want, lnk.stem):
            continue
        target = _resolve_lnk(str(lnk))
        if target and os.path.exists(target):
            r = locate_path(target, want)
            if r.get("ok"):
                r["reason"] = f"目录内快捷方式：{lnk.name}"
                return r
    # 只有直接父目录本身有主程序时才向上兜底；不跨多层猜，避免把配置目录
    # 误判成别的软件（例如把 AppData 配置目录识别成输入法）。
    parent = p.parent
    if parent != p:
        m = _main_in_dir(parent, want, depth=1)
        if m is not None:
            return _result(_app_root(m), m, "父级主程序")
    return {"ok": False, "app_dir": str(p), "main": "", "reason": "没有找到主程序 exe"}


def _registry_candidates(want: str) -> list[dict]:
    if winreg is None:
        return []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    out: list[dict] = []
    for hive, sub in roots:
        try:
            key = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        try:
            for i in range(winreg.QueryInfoKey(key)[0]):
                try:
                    name = winreg.EnumKey(key, i)
                    with winreg.OpenKey(key, name) as item:
                        def get(v):
                            try:
                                return str(winreg.QueryValueEx(item, v)[0])
                            except OSError:
                                return ""
                        display = get("DisplayName")
                        if not display or not _name_match(want, display):
                            continue
                        loc = get("InstallLocation")
                        icon = get("DisplayIcon")
                        exe = ""
                        if icon:
                            exe = icon.split(",")[0].strip().strip('"')
                        app = ""
                        if loc and os.path.isdir(loc):
                            app = loc
                        if not app and exe and os.path.exists(exe):
                            app = str(Path(exe).parent)
                        if app:
                            out.append({"path": app, "exe": exe, "reason": f"注册表：{display}"})
                except OSError:
                    continue
        finally:
            try:
                winreg.CloseKey(key)
            except OSError:
                pass
    return out


def _shortcut_candidates(want: str) -> list[dict]:
    dirs = []
    for env, sub in (
            ("APPDATA", ("Microsoft", "Windows", "Start Menu", "Programs")),
            ("PROGRAMDATA", ("Microsoft", "Windows", "Start Menu", "Programs"))):
        base = os.environ.get(env)
        if base:
            dirs.append(Path(base).joinpath(*sub))
    dirs += [Path.home() / "Desktop", Path.home() / "OneDrive" / "Desktop"]
    public = os.environ.get("PUBLIC")
    if public:
        dirs.append(Path(public) / "Desktop")
    out: list[dict] = []
    seen: set[str] = set()
    for root in dirs:
        if not root.is_dir():
            continue
        for lnk in root.rglob("*.lnk"):
            if not _name_match(want, lnk.stem):
                continue
            target = _resolve_lnk(str(lnk))
            if not target or not os.path.exists(target):
                continue
            r = locate_path(target, want)
            if r.get("ok") and r["app_dir"] not in seen:
                seen.add(r["app_dir"])
                out.append({"path": r["app_dir"], "exe": r.get("main", ""),
                            "reason": f"快捷方式：{lnk.name}"})
    return out


def _root_candidates(want: str) -> list[dict]:
    roots = [
        Path(os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
        Path("C:/Program Files"), Path("C:/Program Files (x86)"),
        Path("D:/"), Path("E:/"),
    ]
    out: list[dict] = []
    seen: set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir() or not _name_match(want, child.name):
                continue
            r = locate_path(str(child), want)
            if r.get("ok") and r["app_dir"] not in seen:
                seen.add(r["app_dir"])
                out.append({"path": r["app_dir"], "exe": r.get("main", ""),
                            "reason": f"安装目录：{child}"})
    return out


def locate_application(name_or_path: str) -> dict:
    """按名称或路径定位主程序；返回 app_dir / main / reason。"""
    text = str(name_or_path).strip().strip('"')
    if not text:
        return {"ok": False, "app_dir": "", "main": "", "reason": "名称为空"}
    if os.path.exists(text):
        r = locate_path(text)
        if r.get("ok"):
            return r
        # 用户给的是具体文件/配置目录，失败就明确失败，不要拿整条路径去猜别的软件
        return r
    # 先找注册表，再找快捷方式，最后扫描常见安装根目录
    for finder in (_registry_candidates, _shortcut_candidates, _root_candidates):
        try:
            cands = finder(text)
        except Exception:  # noqa: BLE001
            cands = []
        for c in cands:
            r = locate_path(c["path"], text)
            if r.get("ok"):
                r["reason"] = c.get("reason", r.get("reason", ""))
                return r
    # 最后用当前进程路径兜底
    try:
        import psutil
        for proc in psutil.process_iter(["name", "exe"]):
            try:
                if _name_match(text, proc.info.get("name") or "") or \
                        _name_match(text, Path(proc.info.get("exe") or "").stem):
                    exe = proc.info.get("exe") or ""
                    if exe and os.path.exists(exe):
                        r = locate_path(exe, text)
                        if r.get("ok"):
                            r["reason"] = "运行中进程"
                            return r
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass
    return {"ok": False, "app_dir": "", "main": "", "reason": "未找到主程序"}
