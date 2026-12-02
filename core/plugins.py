"""插件系统：把外部格式转换/处理软件接进归档管家的右键菜单。

插件就是一个 JSON 文件，放在程序目录的 plugins 文件夹里：

{
  "id": "ffmpeg",
  "name": "FFmpeg 转码",
  "kind": "cli",                       // cli=命令行转换，gui=用软件打开后手动另存
  "enabled": true,
  "exe": "E:\\JianyingPro\\ffmpeg.exe",
  "args": ["-y", "-i", "{input}", "{output}"],
  "formats": [".mp4", ".mkv", ".mp3", ".wav", ".gif"],
  "extensions": [".mp4", ".mkv", ".avi", ".mov", ".mp3", ".wav"],
  "timeout": 3600
}

占位符：{input} 输入文件、{output} 输出文件、{outdir} 输出目录、
       {name} 原文件名（不含扩展名）、{ext} 原扩展名（不含点）、
       {out_ext} 目标扩展名（不含点）。
unique_outdir=true 时，会在用户选的输出目录下新建「原文件名_转换」子目录再转换，
适合 Filee 这类只能指定输出目录、不能指定文件名的命令行工具。
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from . import settings

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DEFAULTS = {
    "id": "",
    "name": "",
    "kind": "gui",
    "enabled": True,
    "exe": "",
    "args": ["{input}"],
    "formats": [],
    "extensions": ["*"],
    "timeout": 3600,
    "unique_outdir": False,
    "note": "",
}


def plugin_dir() -> Path:
    p = settings.APP_DIR / "plugins"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _norm_ext(values) -> list[str]:
    out = []
    for v in values or []:
        v = str(v).strip().lower()
        if not v:
            continue
        if v == "*":
            out.append("*")
            continue
        if not v.startswith("."):
            v = "." + v
        if v not in out:
            out.append(v)
    return out


def _parse(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(data, dict):
        return None
    p = dict(DEFAULTS)
    p.update({k: v for k, v in data.items() if k in DEFAULTS})
    p["id"] = str(p.get("id") or path.stem).strip() or path.stem
    p["name"] = str(p.get("name") or p["id"]).strip()
    p["kind"] = "cli" if str(p.get("kind")).lower() == "cli" else "gui"
    p["enabled"] = bool(p.get("enabled", True))
    p["exe"] = str(p.get("exe") or "").strip()
    p["args"] = [str(a) for a in (p.get("args") or [])] or ["{input}"]
    p["unique_outdir"] = bool(p.get("unique_outdir", False))
    p["formats"] = _norm_ext(p.get("formats"))
    p["extensions"] = _norm_ext(p.get("extensions")) or ["*"]
    try:
        p["timeout"] = max(30, int(p.get("timeout", 3600)))
    except Exception:  # noqa: BLE001
        p["timeout"] = 3600
    p["_file"] = str(path)
    return p


def load_all() -> list[dict]:
    """读取全部插件；坏文件不会影响其他插件。"""
    items = []
    for f in sorted(plugin_dir().glob("*.json")):
        p = _parse(f)
        if p:
            items.append(p)
    return items


def available() -> list[dict]:
    return [p for p in load_all() if p["enabled"] and Path(p["exe"]).is_file()]


def save(plugin: dict) -> Path:
    data = {k: v for k, v in plugin.items() if not k.startswith("_")}
    path = Path(plugin.get("_file") or plugin_dir() / f"{plugin['id']}.json")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def create_gui_plugin(exe: str, name: str, extensions=None) -> dict:
    """把一个现成软件登记成 gui 插件：右键用它打开文件，再在软件里另存/转换。"""
    slug = "".join(c if c.isalnum() else "-" for c in name.lower()).strip("-") or "plugin"
    base = slug
    i = 1
    existing = plugin_dir() / f"{slug}.json"
    while existing.exists():
        slug = f"{base}-{i}"
        existing = plugin_dir() / f"{slug}.json"
        i += 1
    p = {
        "id": slug,
        "name": name,
        "kind": "gui",
        "enabled": True,
        "exe": os.path.normpath(exe),
        "args": ["{input}"],
        "formats": [],
        "extensions": extensions or ["*"],
        "timeout": 3600,
        "note": "用该软件打开文件，在软件里转换/另存为其他格式",
    }
    p["_file"] = str(existing)
    save(p)
    return p


def matches(plugin: dict, path: str) -> bool:
    exts = plugin.get("extensions") or ["*"]
    if "*" in exts:
        return True
    return Path(path).suffix.lower() in exts


def _fill(template: str, input_path: str, output_path: str = "", outdir: str = "") -> str:
    p = Path(input_path)
    out_ext = Path(output_path).suffix.lstrip(".") if output_path else ""
    return (template.replace("{input}", str(p))
            .replace("{output}", str(output_path or ""))
            .replace("{outdir}", str(outdir or ""))
            .replace("{name}", p.stem)
            .replace("{ext}", p.suffix.lstrip("."))
            .replace("{out_ext}", out_ext))


def build_args(plugin: dict, input_path: str, output_path: str = "", outdir: str = "") -> list[str]:
    return [_fill(a, input_path, output_path, outdir) for a in plugin.get("args") or ["{input}"]]


def run_cli(plugin: dict, input_path: str, output_path: str, outdir: str = "") -> dict:
    exe = plugin["exe"]
    if not Path(exe).is_file():
        return {"ok": False, "msg": f"插件程序不存在：{exe}"}
    args = build_args(plugin, input_path, output_path, outdir)
    try:
        p = subprocess.run([exe] + args, capture_output=True, text=True,
                           encoding="utf-8", errors="replace",
                           timeout=int(plugin.get("timeout", 3600)),
                           creationflags=_CREATE_NO_WINDOW)
        out = ((p.stdout or "") + "\n" + (p.stderr or "")).strip()
        ok = p.returncode == 0 and (not output_path or Path(output_path).exists())
        return {"ok": ok, "rc": p.returncode, "msg": out[-800:] if out else ""}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "msg": str(exc)}


def launch_gui(plugin: dict, input_path: str) -> dict:
    exe = plugin["exe"]
    if not Path(exe).is_file():
        return {"ok": False, "msg": f"插件程序不存在：{exe}"}
    try:
        subprocess.Popen([exe] + build_args(plugin, input_path),
                         creationflags=_CREATE_NO_WINDOW)
        return {"ok": True, "msg": f"已用「{plugin['name']}」打开"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "msg": str(exc)}
