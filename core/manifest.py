"""归档清单：记录归档时的文件列表，供后续按需补全缺失文件。

归档阶段只遍历一次归档目录生成清单，不做逐文件内容比对；
真正需要检查或补全时，再由修复脚本读取清单按需核对。
"""
from __future__ import annotations

import hashlib
import json
import os
import stat as statlib
import time
from pathlib import Path

from . import settings

MANIFEST_DIR = Path(os.environ.get("ARCHIVEPRO_MANIFEST_DIR")
                    or (Path(settings.APP_DIR) / "归档清单"))
MANIFEST_VERSION = 1


def _safe_name(source: str) -> str:
    base = Path(os.path.normpath(source)).name or "归档项"
    bad = '<>:"/\\|?*'
    base = "".join("_" if c in bad else c for c in base).strip(" .") or "归档项"
    digest = hashlib.sha1(os.path.normpath(source).lower().encode("utf-8")).hexdigest()[:8]
    return f"{base}_{digest}.json"


def path_for(source: str) -> Path:
    return MANIFEST_DIR / _safe_name(source)


def build(root: str) -> dict:
    """遍历一次 root，返回文件/目录清单与汇总。不跟随链接。"""
    root = os.path.normpath(root)
    files: dict[str, int] = {}
    dirs: list[str] = []
    total = 0
    stack = [(root, "")]
    while stack:
        cur, rel = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    name = e.name
                    child_rel = f"{rel}/{name}" if rel else name
                    try:
                        st = e.stat(follow_symlinks=False)
                        if statlib.S_ISDIR(st.st_mode):
                            dirs.append(child_rel)
                            stack.append((e.path, child_rel))
                        elif statlib.S_ISREG(st.st_mode):
                            files[child_rel] = st.st_size
                            total += st.st_size
                            # 大软件目录生成清单时定期让出 GIL，避免归档期间界面发僵。
                            if len(files) % 1024 == 0:
                                time.sleep(0)
                    except OSError:
                        continue
        except OSError:
            continue
    return {"files": files, "dirs": dirs, "total_size": total,
            "file_count": len(files)}


def save(source: str, target: str, mode: str, root: str | None = None,
         extra: dict | None = None, data: dict | None = None) -> tuple[Path | None, dict]:
    """生成并保存清单；失败不影响归档主流程。返回 (清单路径, 清单内容)。"""
    try:
        data = data or build(root or target)
        doc = {
            "version": MANIFEST_VERSION,
            "source": os.path.normpath(source),
            "target": os.path.normpath(target),
            "mode": mode,
            "created": time.time(),
            "created_text": time.strftime("%Y-%m-%d %H:%M:%S"),
            "total_size": data["total_size"],
            "file_count": data["file_count"],
            "files": data["files"],
            "dirs": data["dirs"],
        }
        if extra:
            doc.update(extra)
        MANIFEST_DIR.mkdir(parents=True, exist_ok=True)
        dest = path_for(source)
        tmp = dest.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")),
                       encoding="utf-8")
        os.replace(tmp, dest)
        return dest, doc
    except Exception:
        return None, {}


def load(source_or_file: str) -> dict | None:
    p = Path(source_or_file)
    if not p.is_file():
        p = path_for(source_or_file)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def all_manifests() -> list[dict]:
    out: list[dict] = []
    if not MANIFEST_DIR.is_dir():
        return out
    for p in sorted(MANIFEST_DIR.glob("*.json")):
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
            doc["_manifest_path"] = str(p)
            out.append(doc)
        except Exception:
            continue
    return out
