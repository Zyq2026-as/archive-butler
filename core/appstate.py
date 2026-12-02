"""软件状态快照：归档前备份用户配置/登录数据，移出后只补缺失，不覆盖现有。"""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

from . import settings

STATE_ROOT = Path(os.environ.get("ARCHIVEPRO_STATE_DIR")
                  or (Path(settings.APP_DIR) / "状态快照"))
CACHE_NAMES = {
    "cache", "code cache", "gpucache", "gpupersistentcache", "dawnwebgpucache",
    "dawngraphitecache", "grshadercache", "shadercache", "blob_storage",
    "logs", "crashpad", "dumps", "temp", "tmp",
}


def _safe_name(text: str) -> str:
    base = re.sub(r'[<>:"/\\|?*]', "_", text).strip(" .") or "软件"
    return base


def _key(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _roots() -> list[tuple[str, Path]]:
    vals = []
    for label, env in (("roaming", "APPDATA"), ("local", "LOCALAPPDATA"),
                       ("programdata", "PROGRAMDATA")):
        p = os.environ.get(env)
        if p:
            vals.append((label, Path(p)))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        vals.append(("local_programs", Path(local) / "Programs"))
    vals.append(("userprofile", Path.home()))
    return [(label, p) for label, p in vals if p.is_dir()]


def candidate_dirs(source: str) -> list[tuple[str, str]]:
    """按软件目录名匹配 AppData/ProgramData/用户目录下的配置目录。"""
    app_key = _key(Path(source).name)
    if len(app_key) < 4:
        return []
    out: list[tuple[str, str]] = []
    for root_label, root in _roots():
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for child in children:
            if not child.is_dir():
                continue
            key = _key(child.name)
            if not key or len(key) < 4:
                continue
            if app_key in key or key in app_key:
                out.append((f"{root_label}/{child.name}", str(child)))
    return out


def _snapshot_for(source: str) -> Path:
    return STATE_ROOT / _safe_name(Path(source).name)


def latest_snapshot(source: str) -> Path | None:
    root = _snapshot_for(source)
    if not root.is_dir():
        return None
    dirs = [p for p in root.iterdir() if p.is_dir()]
    dirs.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return dirs[0] if dirs else None


def _ignore(_dir: str, names: list[str]) -> set[str]:
    return {n for n in names if n.lower() in CACHE_NAMES}


def capture(source: str, include_caches: bool = False, cb=None) -> dict:
    """归档前快照配置/登录数据；返回结果，失败不影响归档。"""
    dirs = candidate_dirs(source)
    if not dirs:
        return {"ok": True, "dirs": 0, "msg": "没有匹配到用户配置目录"}
    root = _snapshot_for(source)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    snap = root / stamp
    snap.mkdir(parents=True, exist_ok=True)
    mapping = []
    files = 0
    total = 0
    for label, original in dirs:
        dest = snap / label
        dest.mkdir(parents=True, exist_ok=True)
        copied = 0
        for cur, ds, fs in os.walk(original):
            rel = Path(cur).relative_to(original)
            if not include_caches:
                ds[:] = [d for d in ds if d.lower() not in CACHE_NAMES]
            target_dir = dest / rel
            target_dir.mkdir(parents=True, exist_ok=True)
            for name in fs:
                if not include_caches and name.lower() in CACHE_NAMES:
                    continue
                s = Path(cur) / name
                d = target_dir / name
                try:
                    shutil.copy2(s, d)
                    copied += 1
                    total += s.stat().st_size
                except Exception:
                    continue
        files += copied
        mapping.append({"label": label, "original": original, "files": copied})
    doc = {
        "source": os.path.normpath(source),
        "created": time.time(),
        "created_text": time.strftime("%Y-%m-%d %H:%M:%S"),
        "include_caches": bool(include_caches),
        "files": files,
        "size": total,
        "dirs": mapping,
    }
    (snap / "manifest.json").write_text(
        json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    if cb:
        cb(f"[技能] 已备份 {len(mapping)} 个用户配置目录、{files} 个文件", "ok")
    return {"ok": True, "dirs": len(mapping), "files": files,
            "size": total, "snapshot": str(snap)}


def restore_missing(source: str, overwrite: bool = False, cb=None) -> dict:
    """移出后补回：默认只复制缺失文件，绝不覆盖现有设置/登录数据。"""
    snap = latest_snapshot(source)
    if snap is None:
        return {"ok": False, "msg": "没有找到状态快照"}
    manifest = snap / "manifest.json"
    if not manifest.is_file():
        return {"ok": False, "msg": "状态快照缺少 manifest.json"}
    try:
        doc = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "msg": f"状态快照清单读取失败：{exc}"}
    copied = 0
    skipped = 0
    failed = 0
    for item in doc.get("dirs") or []:
        label = str(item.get("label") or "")
        original = Path(str(item.get("original") or ""))
        src = snap / label
        if not src.is_dir() or not original:
            continue
        for cur, _ds, fs in os.walk(src):
            rel = Path(cur).relative_to(src)
            dest_dir = original / rel
            try:
                dest_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                failed += 1
                continue
            for name in fs:
                s = Path(cur) / name
                d = dest_dir / name
                try:
                    if d.exists() and not overwrite:
                        skipped += 1
                        continue
                    shutil.copy2(s, d)
                    copied += 1
                except Exception:
                    failed += 1
    if cb:
        cb(f"[技能] 状态补回：复制 {copied} 个，跳过已存在 {skipped} 个，失败 {failed} 个", "ok")
    return {"ok": failed == 0, "copied": copied, "skipped": skipped,
            "failed": failed, "snapshot": str(snap)}
