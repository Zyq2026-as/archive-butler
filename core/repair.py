"""归档补全：按需检查清单、从本地原件或 7z 包补回缺失文件。

设计原则：归档阶段不做逐文件比对；只有运行本模块时才核对清单。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
import time
from pathlib import Path

from . import compress, manifest


def _is_link(path: str) -> bool:
    try:
        return os.path.islink(path) or os.path.isjunction(path)
    except OSError:
        return False


def _iter_files(root: Path) -> dict[str, int]:
    files: dict[str, int] = {}
    if not root.is_dir():
        return files
    stack = [(str(root), "")]
    while stack:
        cur, rel = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    child = f"{rel}/{e.name}" if rel else e.name
                    try:
                        if e.is_dir(follow_symlinks=False):
                            stack.append((e.path, child))
                        elif e.is_file(follow_symlinks=False):
                            files[child] = e.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return files


def audit_one(doc: dict) -> dict:
    target = str(doc.get("target") or "")
    expected = doc.get("files") or {}
    if not target.lower().endswith(".7z") and not Path(target).is_dir():
        return {"ok": False, "name": Path(target).name or target,
                "source": doc.get("source"), "target": target,
                "msg": "归档目录不存在，无法核对"}
    if target.lower().endswith(".7z"):
        return {"ok": False, "name": Path(target).stem, "source": doc.get("source"),
                "target": target, "msg": "目标已是 7z，请用 package 模式从压缩包补全"}
    actual = _iter_files(Path(target))
    missing = sorted(set(expected) - set(actual))
    missing_dirs = [d for d in (doc.get("dirs") or [])
                    if not (Path(target) / d).is_dir()]
    changed = sorted(rel for rel, size in expected.items()
                     if rel in actual and actual[rel] != size)
    extra = sorted(set(actual) - set(expected))
    return {
        "ok": not missing,
        "name": Path(target).name,
        "source": doc.get("source"),
        "target": target,
        "expected_files": len(expected),
        "actual_files": len(actual),
        "missing": missing,
        "missing_count": len(missing),
        "missing_dirs": missing_dirs,
        "changed": changed,
        "changed_count": len(changed),
        "extra_count": len(extra),
        "missing_bytes": sum(int(expected.get(x, 0)) for x in missing),
    }


def _copy_missing(src_root: Path, dst_root: Path, doc: dict,
                  missing: list[str] | None = None,
                  dirs: list[str] | None = None) -> dict:
    expected = doc.get("files") or {}
    missing = missing or sorted(set(expected) - set(_iter_files(dst_root)))
    dirs = dirs or []
    copied, failed = [], []
    for rel in dirs:
        try:
            (dst_root / rel).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    for rel in missing:
        s = src_root / rel
        d = dst_root / rel
        try:
            if not s.is_file():
                failed.append({"file": rel, "reason": "源文件不存在"})
                continue
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)
            copied.append(rel)
        except Exception as exc:  # noqa: BLE001
            failed.append({"file": rel, "reason": str(exc)})
    return {"copied": len(copied), "failed": len(failed),
            "copied_files": copied[:50], "failures": failed[:20]}


def repair_local(name_or_path: str, apply: bool = False) -> dict:
    doc = find_manifest(name_or_path)
    if not doc:
        return {"ok": False, "msg": "找不到对应清单"}
    info = audit_one(doc)
    if info.get("msg"):
        return info
    if info["missing_count"] == 0:
        return {**info, "ok": True, "msg": "没有缺失文件"}
    source = str(doc.get("source") or "")
    if not source or not os.path.isdir(source) or _is_link(source):
        return {**info, "ok": False,
                "msg": "原位置已是链接或原目录不存在；请用 package 模式从 7z 补全"}
    if not apply:
        return {**info, "ok": False, "dry_run": True,
                "msg": f"发现 {info['missing_count']} 个缺失文件；加 --apply 执行补全"}
    res = _copy_missing(Path(source), Path(str(doc["target"])), doc,
                        missing=info["missing"], dirs=info.get("missing_dirs"))
    return {**info, **res, "ok": res["failed"] == 0,
            "msg": f"已从本地原件补回 {res['copied']} 个文件，失败 {res['failed']} 个"}


def repair_package(name_or_path: str, archive: str, apply: bool = False) -> dict:
    doc = find_manifest(name_or_path)
    if not doc:
        return {"ok": False, "msg": "找不到对应清单"}
    info = audit_one(doc)
    if info.get("msg", "").startswith("目标已是 7z"):
        info = {"ok": False, "name": Path(str(doc["target"])).stem,
                "source": doc.get("source"), "target": doc.get("target"),
                "missing_count": len(doc.get("files") or {})}
    if not Path(archive).is_file():
        return {**info, "ok": False, "msg": "指定的 7z 不存在"}
    if info.get("missing_count", 0) == 0:
        return {**info, "ok": True, "msg": "没有缺失文件"}
    if not apply:
        return {**info, "ok": False, "dry_run": True,
                "msg": f"发现 {info['missing_count']} 个缺失文件；加 --apply 执行补全"}
    tmp = tempfile.mkdtemp(prefix="归档补全_")
    try:
        ok, err = compress.extract(archive, tmp)
        if not ok:
            return {**info, "ok": False, "msg": err}
        tops = [p for p in Path(tmp).iterdir() if p.is_dir()]
        top = tops[0] if len(tops) == 1 else Path(tmp)
        target = Path(str(doc["target"]))
        if target.suffix.lower() == ".7z":
            target = Path(str(doc["source"]))
            if not target.is_dir():
                return {**info, "ok": False,
                        "msg": "目标是 7z 且原目录不存在，无法确定补全位置"}
        res = _copy_missing(top, target, doc, missing=info.get("missing"),
                            dirs=info.get("missing_dirs"))
        return {**info, **res, "ok": res["failed"] == 0,
                "msg": f"已从压缩包补回 {res['copied']} 个文件，失败 {res['failed']} 个"}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def find_manifest(name_or_path: str) -> dict | None:
    doc = manifest.load(name_or_path)
    if doc:
        return doc
    q = os.path.normpath(name_or_path).lower()
    qname = Path(q).name
    hits = []
    for d in manifest.all_manifests():
        if (os.path.normpath(str(d.get("source", ""))).lower() == q
                or Path(str(d.get("target", ""))).name.lower() == qname
                or Path(str(d.get("source", ""))).name.lower() == qname):
            hits.append(d)
    return hits[0] if hits else None


def main() -> int:
    ap = argparse.ArgumentParser(description="归档管家缺失文件检查与补全")
    sub = ap.add_subparsers(dest="cmd")
    a = sub.add_parser("audit", help="只检查清单，不复制")
    a.add_argument("name", nargs="?", help="归档项名或原始路径；省略表示全部")
    l = sub.add_parser("local", help="从原位置补全")
    l.add_argument("name", help="归档项名或原始路径")
    l.add_argument("--apply", action="store_true", help="实际复制")
    p = sub.add_parser("package", help="从 7z 压缩包补全")
    p.add_argument("name", help="归档项名或原始路径")
    p.add_argument("--archive", required=True, help="本地 7z 路径")
    p.add_argument("--apply", action="store_true", help="实际解压并复制")
    args = ap.parse_args()
    if args.cmd == "audit":
        docs = manifest.all_manifests()
        if args.name:
            d = find_manifest(args.name)
            docs = [d] if d else []
        out = [audit_one(d) for d in docs]
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if all(x.get("ok") or x.get("msg") for x in out) else 1
    if args.cmd == "local":
        print(json.dumps(repair_local(args.name, args.apply), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "package":
        print(json.dumps(repair_package(args.name, args.archive, args.apply),
                         ensure_ascii=False, indent=2))
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
