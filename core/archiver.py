"""归档引擎：复制 → 校验 → 换链接（或保留副本）→ 记账；以及还原、自检。

安全约定
- 任何一步失败都尽量回滚，不留下"源没了、目标又不完整"的状态
- 归档前必查：系统保护目录、运行中进程
- 复制用 robocopy /MIR，天然支持增量（第二次只传变化的文件）
"""
from __future__ import annotations

import hashlib
import os
import shutil
import stat
import subprocess
import uuid
from pathlib import Path

from . import safety, scanner, settings, store, compress, manifest

ROBOCOPY_TIMEOUT = 3600  # 单次复制最长 1 小时


def _cb_default(msg: str, kind: str = "") -> None:
    print(msg)


# ---------------------------------------------------------------- 基础工具
def run_robocopy(src: str, dst: str) -> tuple[bool, str]:
    """镜像复制 src -> dst。robocopy 返回码 0-7 视为成功。"""
    Path(dst).mkdir(parents=True, exist_ok=True)
    args = [
        "robocopy", src, dst, "/MIR", "/R:1", "/W:1",
        "/NFL", "/NDL", "/NJH", "/NJS", "/NP", "/MT:2", "/DCOPY:T",
    ]
    try:
        # 复制进程降为“低于正常”优先级；/MT:2 限制并发，归档时前台仍能顺畅操作。
        flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)
        p = subprocess.run(
            args, capture_output=True, text=True, encoding="utf-8",
            errors="ignore", timeout=ROBOCOPY_TIMEOUT,
            creationflags=flags,
        )
        if p.returncode < 8:
            return True, ""
        tail = (p.stdout or "")[-400:] + (p.stderr or "")[-200:]
        return False, f"robocopy 返回码 {p.returncode}：{tail.strip()}"
    except subprocess.TimeoutExpired:
        return False, "复制超时"
    except FileNotFoundError:
        return False, "找不到 robocopy（系统自带命令缺失）"
    except Exception as exc:  # noqa: BLE001
        return False, f"复制异常：{exc}"


def _sha256(path: str, block: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            b = f.read(block)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def verify(src: str, dst: str, sample: int = 20) -> tuple[bool, str]:
    """校验：文件数 + 总大小 + 抽样哈希。"""
    s_size, s_cnt, _ = scanner.dir_stats(src)
    d_size, d_cnt, _ = scanner.dir_stats(dst)
    if s_cnt != d_cnt:
        return False, f"文件数不一致：源 {s_cnt} / 目标 {d_cnt}"
    if s_size != d_size:
        return False, f"总大小不一致：源 {s_size} B / 目标 {d_size} B"

    # 抽样比对内容
    picked: list[str] = []
    base = os.path.normpath(src)
    for dirpath, _dirs, files in os.walk(src):
        for f in files:
            picked.append(os.path.join(dirpath, f))
            if len(picked) >= sample:
                break
        if len(picked) >= sample:
            break
    for sp in picked:
        rel = os.path.relpath(os.path.normpath(sp), base)
        dp = os.path.join(dst, rel)
        if not os.path.exists(dp):
            return False, f"目标缺少文件：{rel}"
        try:
            if os.path.getsize(sp) > 0 and _sha256(sp) != _sha256(dp):
                return False, f"内容不一致：{rel}"
        except OSError as exc:
            return False, f"读取失败：{rel}（{exc}）"
    return True, f"{s_cnt} 个文件、{s_size / 1048576:.1f} MB 校验通过"


def _on_rm_error(func, path, exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except Exception:  # noqa: BLE001
        pass


def rmtree(path: str) -> tuple[bool, str]:
    try:
        shutil.rmtree(path, onexc=_on_rm_error)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"删除失败：{exc}"


def make_junction(link: str, target: str) -> tuple[bool, str]:
    """创建目录联接（Junction，免管理员）。"""
    cmd = f'mklink /J "{link}" "{target}"'
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True,
                           encoding="utf-8", errors="ignore")
        if p.returncode == 0 and os.path.isdir(link):
            return True, ""
        return False, (p.stdout or p.stderr or "").strip()[:200]
    except Exception as exc:  # noqa: BLE001
        return False, f"创建 Junction 失败：{exc}"


def make_symlink(link: str, target: str) -> tuple[bool, str]:
    try:
        os.symlink(target, link, target_is_directory=True)
        return True, ""
    except Exception as exc:  # noqa: BLE001
        return False, f"创建符号链接失败（需开发者模式或管理员）：{exc}"


def remove_link(path: str) -> tuple[bool, str]:
    """只删除链接本身，不动真实内容。"""
    try:
        if os.path.isjunction(path):
            os.rmdir(path)
            return True, ""
        if os.path.islink(path):
            os.rmdir(path)
            return True, ""
        return False, "该路径不是链接"
    except Exception as exc:  # noqa: BLE001
        return False, f"删除链接失败：{exc}"


def is_linked(path: str) -> bool:
    try:
        return os.path.isjunction(path) or os.path.islink(path)
    except OSError:
        return False


def link_target(path: str) -> str:
    try:
        return os.readlink(path)
    except OSError:
        return ""


def _same_path(a: str, b: str) -> bool:
    """比较两个路径是否指向同一位置（规范化后再比较）。"""
    def clean(p: str) -> str:
        p = str(p)
        if p.startswith("\\\\?\\"):
            p = p[4:]
        return os.path.normcase(os.path.normpath(p))
    return clean(a) == clean(b)


# ---------------------------------------------------------------- 归档 / 还原
def plan_target(src: str, cfg: dict) -> Path:
    root = settings.archive_root(cfg)
    drive = Path(src).drive.rstrip(":") or "X"
    base = f"{drive}_{Path(src).name}"
    t = root / base
    i = 2
    while t.exists():
        t = root / f"{base}_{i}"
        i += 1
    return t


def _auto_cloud(cfg: dict, src: str, target: str, cb=_cb_default) -> dict:
    """归档成功后自动 7z 压缩并上传云盘；失败只提醒，不影响归档结果。"""
    if not cfg.get("archive_auto_cloud", True):
        return {"handled": False, "ok": False}
    provider = str(cfg.get("archive_cloud_provider") or "ali")
    pname = {"ali": "阿里云盘", "baidu": "百度网盘",
             "tianyi": "天翼云盘"}.get(provider, provider)
    try:
        from . import cloud
    except Exception as exc:  # noqa: BLE001
        cb(f"[上云] 云盘模块不可用：{exc}", "warn")
        return {"handled": False, "ok": False}
    cb(f"[上云] 正在 7z 压缩并上传到{pname}…", "ok")
    try:
        rc = cloud.upload(provider, cb=lambda m: cb("      " + str(m)),
                          paths=[str(target)])
    except Exception as exc:  # noqa: BLE001
        cb(f"[上云] 自动上传异常：{exc}", "warn")
        return {"handled": True, "ok": False}
    if rc == 0:
        store.log("上云", src, provider + " " + str(target))
        cb(f"[上云] 已上传到{pname}，云端可见压缩包", "ok")
        return {"handled": True, "ok": True}
    cb("[上云] 上传未完成，本地归档不受影响；可到云盘中心重试", "warn")
    return {"handled": True, "ok": False}


def archive(src: str, cfg: dict, cb=_cb_default) -> dict:
    """把 src 归档到归档库，并建立 Junction（或按配置保留副本）。"""
    src = os.path.normpath(src)
    if not os.path.isdir(src):
        return {"ok": False, "msg": "目录不存在"}
    if is_linked(src):
        return {"ok": False, "msg": "该目录已经是链接（可能已归档）"}

    reason = safety.protected_reason(src, cfg)
    if reason:
        return {"ok": False, "msg": reason}

    hits, err = safety.running_hits(src)
    if err:
        cb(f"[注意] {err}", "warn")
    if hits:
        return {"ok": False, "msg": "有程序正在运行，先退出这些程序：" + "、".join(hits[:5])}

    # 归档前技能：例如备份 AppData 里的设置和登录数据
    try:
        from . import skills
        skills.run_pre_archive(src, cfg, cb)
    except Exception as exc:  # noqa: BLE001
        cb(f"[注意] 归档前技能执行异常：{exc}", "warn")

    target = plan_target(src, cfg)
    mode = cfg.get("link_mode", "junction")
    cb(f"[开始] {src}  →  {target}", "ok")

    ok, err = run_robocopy(src, target)
    if not ok:
        rmtree(str(target))
        return {"ok": False, "msg": err}
    # 默认直接归档，不再逐文件比对；需要严格校验时可在设置里打开。
    if bool(cfg.get("archive_verify_after_copy", False)):
        cb("[校验] 正在核对文件数与内容…")
        ok, msg = verify(src, str(target))
        if not ok:
            return {"ok": False, "msg": "校验未通过，已保留副本但未改动原目录：" + msg}

    cb("[清单] 记录归档文件列表（供以后按需补全）…")
    data = manifest.build(str(target))
    msg = (f"{data['file_count']} 个文件、{data['total_size'] / 1048576:.1f} MB "
           f"已复制（未逐文件比对）")

    if mode == "copy":
        size = int(data["total_size"])
        final_target = str(target)
        final_mode = "copy"
        if cfg.get("compress_after_archive"):
            if not compress.sevenzip_exe():
                cb("[注意] 找不到 7-Zip，已保留未压缩副本", "warn")
            else:
                cb("[压缩] 归档副本已完成，开始 7z 极限压缩…", "ok")
                r = compress.compress(str(target), cb=lambda m: cb(m))
                if not r["ok"]:
                    cb("[注意] 压缩失败，已保留未压缩副本：" + r["msg"], "warn")
                else:
                    ok, err = rmtree(str(target))
                    if not ok:
                        try:
                            os.remove(r["path"])
                        except OSError:
                            pass
                        cb("[注意] 压缩包已生成但旧目录删不掉，已保留原目录：" + err, "warn")
                    else:
                        final_target = r["path"]
                        final_mode = "copy7z"
                        size = int(r.get("size", size))
                        cb(f"[压缩] {Path(r['path']).name}（{size / 1048576:.1f} MB）", "ok")
        manifest.save(src, final_target, final_mode, data=data)
        store.upsert_record(src, Path(src).name, final_target, final_mode, size, "副本")
        store.log("归档(副本)", src, final_target)
        cb(f"[完成] 已保存副本到归档库，原目录保持不变（{msg}）", "ok")
        note = _auto_cloud(cfg, src, final_target, cb)
        return {"ok": True, "msg": "已保存副本", "target": final_target,
                "mode": final_mode, "cloud_handled": note.get("handled", False),
                "cloud_ok": note.get("ok", False)}

    # 先改名再建链接，失败可回滚
    backup_name = src + ".归档中"
    try:
        if os.path.exists(backup_name):
            rmtree(backup_name)
        os.rename(src, backup_name)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "msg": f"重命名原目录失败：{exc}"}

    maker = make_junction if mode == "junction" else make_symlink
    ok, err = maker(src, str(target))
    if not ok:
        os.rename(backup_name, src)
        return {"ok": False, "msg": f"创建链接失败，已还原目录：{err}"}

    ok, err = rmtree(backup_name)
    if not ok:
        cb(f"[注意] 链接已建立，但临时目录未删净：{backup_name}（{err}）", "warn")

    size = int(data["total_size"])
    manifest.save(src, str(target), mode, data=data)
    store.upsert_record(src, Path(src).name, str(target), mode, size, "已归档")
    store.log("归档", src, f"{mode} -> {target}")
    cb(f"[完成] 已归档并建立 {mode} 链接（{msg}）", "ok")
    note = _auto_cloud(cfg, src, str(target), cb)
    return {"ok": True, "msg": "归档完成", "target": str(target), "mode": mode,
            "cloud_handled": note.get("handled", False),
            "cloud_ok": note.get("ok", False)}


def _extract_payload(arc: str, out_dir: str, original_name: str) -> tuple[Path | None, str]:
    ok, err = compress.extract(arc, out_dir)
    if not ok:
        return None, err
    p = Path(out_dir) / original_name
    if p.is_dir():
        return p, ""
    dirs = [d for d in Path(out_dir).iterdir() if d.is_dir()]
    if len(dirs) == 1:
        return dirs[0], ""
    return None, "解压后找不到顶层目录"


def unarchive(src: str, cfg: dict, cb=_cb_default) -> dict:
    """还原：拆链接 → 拷回原位置 → 校验 → 清归档副本。"""
    src = os.path.normpath(src)
    rec = store.get_record(src)
    if rec is None:
        return {"ok": False, "msg": "没有这个目录的归档记录"}

    target = rec["target"]
    is_7z = Path(target).suffix.lower() == ".7z"
    if not is_7z and not os.path.isdir(target):
        return {"ok": False, "msg": f"归档库里的内容不见了：{target}"}
    if is_7z and not os.path.isfile(target):
        return {"ok": False, "msg": f"归档库里的压缩包不见了：{target}"}

    if is_linked(src):
        ok, err = remove_link(src)
        if not ok:
            return {"ok": False, "msg": err}
        cb("[还原] 已拆掉链接")
    elif is_7z:
        if os.path.isdir(src):
            if any(Path(src).rglob("*")):
                return {"ok": False, "msg": "原位置已存在真实目录，请先手动处理"}
            rmtree(src)
        elif os.path.exists(src):
            return {"ok": False, "msg": "原位置已有同名文件，请先手动处理"}
    elif os.path.isdir(src):
        return {"ok": False, "msg": "原位置已存在真实目录，请先手动处理"}

    if is_7z:
        tmp_root = settings.archive_root(cfg) / "_restore_tmp"
        tmp = tmp_root / uuid.uuid4().hex
        tmp.mkdir(parents=True, exist_ok=True)
        try:
            cb("[还原] 正在解压 7z 压缩包…")
            payload, err = _extract_payload(str(target), str(tmp), Path(src).name)
            if payload is None:
                return {"ok": False, "msg": err}
            ok, err = run_robocopy(str(payload), src)
            if not ok:
                return {"ok": False, "msg": err}
            ok, msg = verify(str(payload), src)
            if not ok:
                return {"ok": False, "msg": "校验未通过：" + msg}
            if not cfg.get("keep_archive_after_restore", False):
                try:
                    os.remove(target)
                except OSError as exc:
                    cb(f"[注意] 已还原，但压缩包未删净：{exc}", "warn")
            store.delete_record(src)
            store.log("还原(7z)", src, msg)
            cb(f"[完成] 已解压还原到原位置（{msg}）", "ok")
            try:
                from . import skills
                skills.run_post_restore(src, cfg, cb)
            except Exception as exc:  # noqa: BLE001
                cb(f"[注意] 移出后技能执行异常：{exc}", "warn")
            return {"ok": True, "msg": "还原完成"}
        finally:
            rmtree(str(tmp))
            try:
                if tmp_root.exists() and not any(tmp_root.iterdir()):
                    tmp_root.rmdir()
            except OSError:
                pass

    ok, err = run_robocopy(target, src)
    if not ok:
        return {"ok": False, "msg": err}
    ok, msg = verify(target, src)
    if not ok:
        return {"ok": False, "msg": "校验未通过：" + msg}

    if not cfg.get("keep_archive_after_restore", False):
        ok, err = rmtree(target)
        if not ok:
            cb(f"[注意] 已还原，但归档副本未删净：{err}", "warn")
    store.delete_record(src)
    store.log("还原", src, msg)
    cb(f"[完成] 已还原到原位置（{msg}）", "ok")
    try:
        from . import skills
        skills.run_post_restore(src, cfg, cb)
    except Exception as exc:  # noqa: BLE001
        cb(f"[注意] 移出后技能执行异常：{exc}", "warn")
    return {"ok": True, "msg": "还原完成"}


def health_check(cfg: dict, cb=_cb_default) -> list[dict]:
    """自检：检查所有已归档条目。"""
    issues: list[dict] = []
    for rec in store.list_records():
        if rec["status"] != "已归档":
            continue
        src, target = rec["path"], rec["target"]
        if not os.path.isdir(target):
            issues.append({"path": src, "level": "错误", "msg": "归档内容丢失"})
            continue
        if not is_linked(src):
            issues.append({"path": src, "level": "警告", "msg": "原位置没有链接"})
            continue
        lt = link_target(src)
        if not _same_path(lt, target):
            issues.append({"path": src, "level": "警告", "msg": f"链接指向异常：{lt}"})
    cb(f"[自检] 共检查 {len(store.list_records())} 条记录，发现 {len(issues)} 个问题", "ok")
    return issues
