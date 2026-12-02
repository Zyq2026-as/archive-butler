"""拖入归档：定位主程序 → 复制到 H 盘临时区 → 按设置压缩/上传/本地保留。"""
from __future__ import annotations

import ctypes
import os
import shutil
import time
from ctypes import wintypes
from pathlib import Path

from . import cloud, compress, safety, settings, store, skills, applocator


def _cb_default(msg: str, kind: str = "") -> None:
    print(msg)


def _desktop_dir() -> str:
    """取当前用户真实桌面（兼容 OneDrive 重定向），不能用 Path.home()/Desktop 硬猜。"""
    try:
        buf = ctypes.create_unicode_buffer(260)
        rc = ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)
        if rc == 0 and buf.value:
            return os.path.normcase(os.path.normpath(buf.value))
    except Exception:  # noqa: BLE001
        pass
    return os.path.normcase(os.path.normpath(str(Path.home() / "Desktop")))


def drop_block_reason(path: str, cfg: dict) -> str | None:
    """拖入场景允许桌面上的单个项目，但不允许整个桌面或系统目录。"""
    p = Path(path)
    if not p.exists():
        return "路径不存在"
    if not (p.is_dir() or p.is_file()):
        return "不是文件或文件夹"
    desktop = _desktop_dir()
    here = os.path.normcase(os.path.normpath(str(p)))
    if here == desktop:
        return "不能直接归档整个桌面，请拖入桌面里的具体文件或文件夹"
    parent = os.path.normcase(os.path.normpath(str(p.parent)))
    try:
        archive_root = os.path.normcase(os.path.normpath(
            str(settings.archive_root(cfg))))
    except Exception:  # noqa: BLE001
        archive_root = ""
    if archive_root and (here == archive_root or here.startswith(archive_root + "\\")):
        return "不能归档归档库自身"
    if parent == desktop:
        return None
    return safety.protected_reason(str(p), cfg)


def _recycle(path: str) -> tuple[bool, str]:
    """把文件/目录移入 Windows 回收站，不做永久删除。"""
    if os.name != "nt":
        return False, "只支持 Windows 回收站"
    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", wintypes.WORD),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", wintypes.LPVOID),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]
    op = SHFILEOPSTRUCTW()
    op.wFunc = 3  # FO_DELETE
    op.pFrom = str(path) + "\0\0"
    op.fFlags = 0x40 | 0x10 | 0x4  # ALLOWUNDO | NOCONFIRMATION | SILENT
    try:
        rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
        return (rc == 0 and not op.fAnyOperationsAborted), "" if rc == 0 else f"错误码 {rc}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _copy_work(src: Path, work: Path) -> tuple[bool, str]:
    if src.is_dir():
        from .archiver import run_robocopy
        return run_robocopy(str(src), str(work))
    try:
        work.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(work))
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def archive_paths(paths: list[str], cfg: dict, provider: str,
                  move_to_recycle: bool = True, keep_h_zip: bool = False,
                  cb=_cb_default) -> list[dict]:
    """返回每项的 ok / msg / h_zip / remote。失败时保留原件与 H 盘压缩包。"""
    if provider not in ("ali", "baidu", "tianyi"):
        cb("请选择阿里云盘、百度网盘或天翼云盘", "err")
        return [{"ok": False, "msg": "未知云盘"}]
    cloud_enabled = bool(cfg.get("drop_cloud_enabled", True))
    local_keep = bool(cfg.get("drop_local_keep", False)) or not cloud_enabled
    try:
        local_root = Path(cfg.get("drop_local_dir")
                          or (Path(cfg["archive_root"]) / "拖入归档"))
    except Exception:  # noqa: BLE001
        local_root = Path.home() / "SoftwareArchive" / "拖入归档"
    try:
        compress_level = int(cfg.get("drop_compress_level", 9) or 9)
    except Exception:  # noqa: BLE001
        compress_level = 9
    compress_level = max(0, min(9, compress_level))
    if not cloud_enabled and not str(cfg.get("drop_local_dir") or "").strip():
        cb("不上传云盘时，必须填写本地归档目录", "err")
        return [{"ok": False, "msg": "没有本地归档目录"}]
    if (compress_level > 0) and not compress.sevenzip_exe():
        cb("找不到 7-Zip，无法压缩", "err")
        return [{"ok": False, "msg": "找不到 7-Zip"}]

    staging_root = Path(cfg.get("drop_staging_root")
                       or (Path(cfg["archive_root"]) / "_拖入压缩"))
    batch = staging_root / time.strftime("%Y%m%d_%H%M%S")
    batch.mkdir(parents=True, exist_ok=True)
    remote_dir = (cfg.get("drop_remote_dir") or "/软件归档/拖入归档").rstrip("/") \
        + "/" + time.strftime("%Y%m%d")
    results: list[dict] = []
    try:
        for idx, raw in enumerate(paths):
            src = Path(raw)
            reason = drop_block_reason(str(src), cfg)
            if reason:
                results.append({"ok": False, "msg": reason, "source": str(src)})
                cb(f"跳过 {src.name}：{reason}", "warn")
                continue

            # 快捷方式/单个 exe/配置目录先定位主程序，避免只归档到 .lnk 或次文件
            work_src = src
            remove_src: Path | None = src
            found: dict = {}
            try:
                found = applocator.locate_application(str(src))
                if found.get("ok"):
                    candidate = Path(str(found["app_dir"]))
                    if candidate.exists() and os.path.normcase(str(candidate)) != \
                            os.path.normcase(str(src)):
                        work_src = candidate
                        # 只删用户拖入的快捷方式；不能删主程序目录或程序子目录
                        remove_src = src if src.suffix.lower() == ".lnk" else None
                        cb(f"[定位] {src.name} → 主程序 {found.get('main') or '已找到'}"
                           f"（程序目录 {candidate}）", "ok")
            except Exception as exc:  # noqa: BLE001
                cb(f"[定位] 主程序定位失败，按原路径处理：{exc}", "warn")

            extra = safety.protected_reason(str(work_src), cfg)
            if extra:
                results.append({"ok": False, "msg": extra, "source": str(src)})
                cb(f"跳过 {src.name}：{extra}", "warn")
                continue
            if work_src.is_dir():
                hits, err = safety.running_hits(str(work_src))
                if hits:
                    msg = "有程序正在运行：" + "、".join(hits[:4])
                    results.append({"ok": False, "msg": msg, "source": str(src)})
                    cb(f"跳过 {src.name}：{msg}", "warn")
                    continue
            name = work_src.name or f"item_{idx}"
            work = batch / name
            if work.exists():
                work = batch / f"{Path(name).stem}_{idx}{Path(name).suffix}"
            cb(f"[1/3] 复制到 H 盘临时区：{work_src.name}")
            ok, err = _copy_work(work_src, work)
            if not ok:
                results.append({"ok": False, "msg": "复制失败：" + err, "source": str(src)})
                cb(f"复制失败：{err}", "err")
                continue
            cb(f"[2/3] 准备归档包（{'不压缩' if compress_level == 0 else f'7z {compress_level} 级'}）…")
            if compress_level == 0 and work.is_dir():
                cb("目录不能原样上传，已改用 7z 快速压缩（1 级）", "warn")
                level_now = 1
            else:
                level_now = compress_level
            if level_now == 0:
                h_zip = work
                size = h_zip.stat().st_size
                cb("已跳过压缩，直接使用原文件", "ok")
            else:
                r = compress.compress_any(str(work), cb=lambda m: cb("      " + m),
                                          level=level_now)
                if not r.get("ok"):
                    results.append({"ok": False, "msg": r.get("msg", "压缩失败"),
                                    "source": str(src)})
                    cb(r.get("msg", "压缩失败"), "err")
                    try:
                        if work.is_dir():
                            shutil.rmtree(work)
                        else:
                            work.unlink(missing_ok=True)
                    except Exception:  # noqa: BLE001
                        pass
                    continue
                h_zip = Path(r["path"])
                size = h_zip.stat().st_size

            local_path = ""
            if local_keep:
                try:
                    local_root.mkdir(parents=True, exist_ok=True)
                    target = local_root / h_zip.name
                    if target.exists():
                        target = local_root / (
                            h_zip.stem + "_" + time.strftime("%H%M%S") + h_zip.suffix)
                    if os.path.normcase(str(target)) != os.path.normcase(str(h_zip)):
                        shutil.copy2(str(h_zip), str(target))
                    local_path = str(target)
                    cb(f"[本地] 已保存到 {local_path}", "ok")
                except Exception as exc:  # noqa: BLE001
                    results.append({"ok": False,
                                    "msg": "本地归档保存失败：" + str(exc),
                                    "source": str(src)})
                    cb("本地归档保存失败：" + str(exc), "err")
                    continue

            remote = ""
            if cloud_enabled:
                remote = remote_dir + "/" + h_zip.name
                cb(f"[3/3] 上传云盘：{remote}")
                rc = cloud.upload_file(provider, str(h_zip), remote_dir,
                                       lambda m: cb("      " + m))
                if rc != 0:
                    results.append({"ok": False,
                                    "msg": "云盘上传失败，原件和 H 盘压缩包已保留",
                                    "source": str(src), "h_zip": str(h_zip),
                                    "local": local_path})
                    cb("云盘上传失败，原件未动；压缩包保留在 " + str(h_zip), "err")
                    continue
            else:
                cb("[3/3] 按设置不上传云盘，只保存本地归档", "warn")
            removed = "未删除原件"
            if move_to_recycle and remove_src is not None:
                # 原件即将移入回收站，先执行归档后技能（桌面快捷方式此时还认得原目录）。
                if work_src.is_dir():
                    try:
                        skills.run_post_archive(
                            str(work_src),
                            {"ok": True, "cloud_ok": True, "mode": "drop",
                             "target": remote},
                            cfg, cb)
                    except Exception as exc:  # noqa: BLE001
                        cb(f"[技能] 执行异常：{exc}", "warn")
                ok_del, err_del = _recycle(str(remove_src))
                if ok_del:
                    removed = ("快捷方式已移入回收站" if remove_src.suffix.lower() == ".lnk"
                               else "原件已移入回收站")
                elif not remove_src.exists():
                    # 桌面快捷方式可能已经被“归档后清理快捷键”技能先移走了
                    removed = "快捷方式已清理"
                else:
                    removed = "原件保留（移入回收站失败：" + err_del + "）"
                    cb(removed, "warn")
            elif move_to_recycle and work_src != src:
                # 解析到主程序但原件不是快捷方式：保留原程序，避免把安装目录删坏
                removed = "原件保留（已定位主程序，未删除）"
            if not keep_h_zip:
                try:
                    h_zip.unlink(missing_ok=True)
                except OSError as exc:
                    cb(f"H 盘压缩包未能删除：{exc}", "warn")
                try:
                    if work.is_dir():
                        shutil.rmtree(work)
                    else:
                        work.unlink(missing_ok=True)
                except OSError:
                    pass
            store.log("拖入归档", str(src),
                      f"{provider} -> {remote or local_path}; 主程序 {work_src}; 本地 {local_path}")
            if remote:
                msg = f"已上传 {remote}（{removed}）"
            else:
                msg = f"已保存本地 {local_path}（{removed}）"
            results.append({"ok": True, "msg": msg,
                            "source": str(src), "resolved": str(work_src),
                            "main": str(found.get("main") or "") if found.get("ok") else "",
                            "remote": remote, "local": local_path, "size": size,
                            "h_zip": str(h_zip) if keep_h_zip else ""})
            cb(f"[完成] {work_src.name} → {remote or local_path}（{removed}）", "ok")
    finally:
        try:
            if batch.exists() and not any(batch.iterdir()):
                batch.rmdir()
            if staging_root.exists() and not any(staging_root.iterdir()):
                staging_root.rmdir()
        except OSError:
            pass
    return results
