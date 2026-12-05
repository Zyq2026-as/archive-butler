"""归档后技能框架。

技能 = 归档成功、并且已经上传到云盘之后自动执行的一次动作。
以后要加新技能，只需要在这里写一个 handler 并加入 SKILLS；
设置页的「技能中心」会自动读出来，不需要再改界面。

配置保存在 配置.json 的 skills 字段：
    "skills": {
        "desktop_shortcut": {"enabled": true, "action": "recycle"}
    }
"""
from __future__ import annotations

import base64
import ctypes
import json
import os
import shutil
import subprocess
from ctypes import wintypes
from pathlib import Path

from . import settings, appstate, h_tidy, h_maintenance

_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
_POWERSHELL = ""

SKILLS: list[dict] = []


def register(meta: dict) -> None:
    """注册一个归档后技能；handler(source, state, cfg, cb) 返回 dict。"""
    SKILLS.append(meta)


def _state_template(meta: dict) -> dict:
    state = {"enabled": bool(meta.get("default_enabled", True))}
    for opt in meta.get("options") or []:
        state[str(opt["key"])] = opt.get("default")
    return state


def get_state(cfg: dict) -> dict:
    raw = cfg.get("skills") if isinstance(cfg.get("skills"), dict) else {}
    out: dict = {}
    for meta in SKILLS:
        sid = meta["id"]
        saved = raw.get(sid) if isinstance(raw.get(sid), dict) else {}
        state = _state_template(meta)
        for key in state:
            if key in saved:
                state[key] = saved[key]
        if "enabled" in state:
            state["enabled"] = bool(state["enabled"])
        out[sid] = state
    return out


def set_state(cfg: dict, skill_id: str, enabled: bool, values: dict | None = None) -> None:
    current = get_state(cfg)
    if skill_id not in current:
        return
    state = current[skill_id]
    state["enabled"] = bool(enabled)
    for k, v in (values or {}).items():
        if k in state:
            state[k] = v
    cfg["skills"] = current


def list_skills(cfg: dict) -> list[dict]:
    states = get_state(cfg)
    rows = []
    for meta in SKILLS:
        row = dict(meta)
        row["state"] = states.get(meta["id"], {})
        row["enabled"] = bool(row["state"].get("enabled", True))
        rows.append(row)
    return rows


def enabled_summary(cfg: dict) -> str:
    names = []
    for row in list_skills(cfg):
        if row.get("enabled"):
            names.append(row["name"])
    return "、".join(names)


def _norm(path: str) -> str:
    p = os.path.normpath(os.path.expandvars(str(path).strip().strip('"')))
    return os.path.normcase(p)


def _powershell_exe() -> str:
    global _POWERSHELL
    if _POWERSHELL and Path(_POWERSHELL).is_file():
        return _POWERSHELL
    for name in ("powershell.exe", "pwsh.exe", "powershell"):
        p = shutil.which(name)
        if p:
            _POWERSHELL = p
            return p
    default = Path(os.environ.get("SystemRoot", r"C:\Windows")) / \
        "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    if default.is_file():
        _POWERSHELL = str(default)
        return _POWERSHELL
    return ""


def _desktop_shortcuts() -> tuple[list[dict], str]:
    """用 WScript.Shell 读取桌面（含公共桌面）的 .lnk 目标，返回 JSON 列表。"""
    if os.name != "nt":
        return [], "只支持 Windows 桌面"
    exe = _powershell_exe()
    if not exe:
        return [], "找不到 PowerShell，无法读取快捷方式"
    script = r"""
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
$ProgressPreference='SilentlyContinue'
$WarningPreference='SilentlyContinue'
$roots = @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('CommonDesktopDirectory'))
$shell = New-Object -ComObject WScript.Shell
$items = New-Object System.Collections.ArrayList
foreach ($root in $roots) {
  if ($root -and (Test-Path -LiteralPath $root)) {
    Get-ChildItem -LiteralPath $root -Filter '*.lnk' -File -ErrorAction SilentlyContinue | ForEach-Object {
      try {
        $sc = $shell.CreateShortcut($_.FullName)
        [void]$items.Add([pscustomobject]@{
          path=[string]$_.FullName
          target=[string]$sc.TargetPath
          args=[string]$sc.Arguments
          workdir=[string]$sc.WorkingDirectory
        })
      } catch { }
    }
  }
}
ConvertTo-Json -InputObject @($items) -Compress -Depth 4
"""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        p = subprocess.run(
            [exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-EncodedCommand", encoded],
            capture_output=True, timeout=45, creationflags=_CREATE_NO_WINDOW,
        )
    except Exception as exc:  # noqa: BLE001
        return [], str(exc)
    text = p.stdout.decode("utf-8", "replace").lstrip("\ufeff").strip()
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip()
        return [], (err or text)[-300:]
    if not text:
        return [], ""
    # PowerShell 5.1 偶尔会在 stdout 前面带 CLIXML 进度块，从第一个 JSON 括号开始取。
    if not text.startswith(("[", "{")):
        start = min([i for i in (text.find("["), text.find("{")) if i >= 0] or [-1])
        if start >= 0:
            text = text[start:]
    try:
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        return [], f"快捷方式列表解析失败：{exc}"
    if isinstance(data, dict):
        data = [data]
    return [d for d in (data or []) if isinstance(d, dict)], ""


def desktop_matches(source: str) -> tuple[list[dict], str]:
    """返回桌面中指向 source 的快捷方式；只读，不删除。"""
    src = _norm(source)
    if not src:
        return [], ""
    src_name = os.path.basename(src.rstrip("\\/"))
    name_key = "".join(ch for ch in src_name.lower() if ch.isalnum())
    links, err = _desktop_shortcuts()
    if err:
        return [], err
    matched: list[dict] = []
    for link in links:
        raw_target = str(link.get("target") or "").strip()
        if not raw_target:
            continue
        target = _norm(raw_target)
        hit = False
        if os.path.isdir(source):
            hit = target == src or target.startswith(src + "\\")
        else:
            hit = target == src
        # 少数 UWP/包装器快捷方式的目标不在软件目录，但快捷方式名与软件同名。
        if not hit and name_key:
            stem = Path(str(link.get("path") or "")).stem
            link_key = "".join(ch for ch in stem.lower() if ch.isalnum())
            hit = bool(link_key and link_key == name_key)
        if hit:
            matched.append(link)
    return matched, ""


def _recycle(path: str) -> tuple[bool, str]:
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
        return (rc == 0 and not op.fAnyOperationsAborted), \
            "" if rc == 0 else f"错误码 {rc}"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


def _desktop_shortcut_handler(source: str, state: dict, cfg: dict, cb) -> dict:
    action = str(state.get("action") or "recycle")
    links, err = desktop_matches(source)
    if err:
        cb(f"[技能] 读取桌面快捷方式失败：{err}", "warn")
        return {"ok": False, "msg": err, "matched": 0, "removed": 0}
    if not links:
        cb("[技能] 桌面没有指向该软件的快捷方式，无需处理", "")
        return {"ok": True, "msg": "桌面没有对应快捷方式", "matched": 0, "removed": 0}
    removed = 0
    failed = 0
    for link in links:
        path = str(link.get("path") or "")
        if not path or not os.path.isfile(path):
            continue
        try:
            if action == "delete":
                os.remove(path)
                ok, msg = True, ""
            else:
                ok, msg = _recycle(path)
        except Exception as exc:  # noqa: BLE001
            ok, msg = False, str(exc)
        if ok:
            removed += 1
            cb(f"[技能] 已清理桌面快捷方式：{Path(path).name}"
               + ("（永久删除）" if action == "delete" else "（移入回收站）"), "ok")
        else:
            failed += 1
            cb(f"[技能] 快捷方式清理失败：{Path(path).name}（{msg}）", "warn")
    msg = f"清理 {removed} 个桌面快捷方式"
    if failed:
        msg += f"，{failed} 个失败"
    return {"ok": failed == 0, "msg": msg, "matched": len(links), "removed": removed}


register({
    "id": "desktop_shortcut",
    "name": "归档后清理桌面快捷方式",
    "trigger": "归档已上云且成功",
    "description": "归档并成功上传云盘后，把桌面上指向该软件的 .lnk 快捷方式移入回收站，"
                   "让桌面保持干净；默认不会永久删除。",
    "default_enabled": True,
    "options": [{
        "key": "action",
        "label": "处理方式",
        "default": "recycle",
        "values": [("recycle", "移入回收站（推荐）"), ("delete", "直接永久删除")],
    }],
    "handler": _desktop_shortcut_handler,
})


def _app_state_pre(source: str, state: dict, cfg: dict, cb) -> dict:
    include = str(state.get("include_caches") or "no") == "yes"
    r = appstate.capture(source, include_caches=include, cb=cb)
    return r


def _app_state_restore(source: str, state: dict, cfg: dict, cb) -> dict:
    overwrite = str(state.get("restore_mode") or "missing") == "overwrite"
    return appstate.restore_missing(source, overwrite=overwrite, cb=cb)


register({
    "id": "app_state",
    "name": "归档/还原保持软件设置与登录",
    "trigger": "归档前备份，移出后补回",
    "description": "归档前自动备份该软件在 AppData、ProgramData 和用户目录中的配置/登录数据；"
                   "移出还原后默认只补缺失文件，不覆盖现有设置和登录状态。"
                   "适合需要保持登录、偏好、插件配置的软件。",
    "default_enabled": True,
    "options": [
        {
            "key": "include_caches",
            "label": "同时备份缓存",
            "default": "no",
            "values": [("no", "否（只备份设置/登录）"), ("yes", "是（体积更大）")],
        },
        {
            "key": "restore_mode",
            "label": "移出后处理",
            "default": "missing",
            "values": [("missing", "只补缺失，不覆盖现有（推荐）"),
                       ("overwrite", "覆盖为归档前状态")],
        },
    ],
    "pre_handler": _app_state_pre,
    "restore_handler": _app_state_restore,
})


def _fclones_exe() -> str:
    """定位 fclones.exe：exe 旁边、源码目录的 tools，最后找 PATH。"""
    import sys as _sys
    candidates = []
    try:
        candidates.append(Path(_sys.executable).resolve().parent / "tools" / "fclones.exe")
    except Exception:  # noqa: BLE001
        pass
    here = Path(__file__).resolve().parent.parent
    candidates.extend([here / "tools" / "fclones.exe", here / "tools" / "fclones"])
    for cand in candidates:
        if cand.is_file():
            return str(cand)
    return shutil.which("fclones") or ""


def _human_size(num: float) -> str:
    num = float(num or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024 or unit == "GB":
            return f"{num:.0f}B" if unit == "B" else f"{num:.1f}{unit}"
        num /= 1024
    return f"{num:.1f}TB"


def _dedupe_pre_handler(source: str, state: dict, cfg: dict, cb) -> dict:
    """归档前用 fclones 把待归档目录和归档库做内容哈希比对，只提示不删除。"""
    root = str(cfg.get("archive_root") or "").strip()
    if not root or not os.path.isdir(root):
        return {"ok": True, "msg": "未设置归档库，跳过查重"}
    src = str(source or "").strip()
    if not src or not os.path.isdir(src):
        return {"ok": True, "msg": "归档源不是目录，跳过查重"}
    try:
        src_abs = os.path.abspath(src)
        root_abs = os.path.abspath(root)
        if src_abs == root_abs or src_abs.startswith(root_abs + os.sep):
            return {"ok": True, "msg": "归档源位于归档库内，跳过查重"}
    except Exception:  # noqa: BLE001
        pass
    exe = _fclones_exe()
    if not exe:
        cb("[技能] 没找到 fclones.exe，查重已跳过（可放到程序目录的 tools 文件夹）", "warn")
        return {"ok": False, "msg": "缺少 fclones"}
    try:
        min_mb = int(state.get("min_size_mb") or 1)
    except Exception:  # noqa: BLE001
        min_mb = 1
    min_size = "0" if min_mb <= 0 else f"{min_mb}MiB"
    cmd = [exe, "group", src, root, "-I", "--min", min_size, "--format", "json"]
    try:
        p = subprocess.run(cmd, capture_output=True, timeout=240,
                           creationflags=_CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired:
        cb("[技能] fclones 查重超过 4 分钟，已跳过本次比对", "warn")
        return {"ok": False, "msg": "查重超时"}
    except Exception as exc:  # noqa: BLE001
        cb(f"[技能] fclones 启动失败：{exc}", "warn")
        return {"ok": False, "msg": str(exc)}
    text = p.stdout.decode("utf-8", "replace").lstrip("\ufeff").strip()
    if p.returncode != 0 or not text:
        err = p.stderr.decode("utf-8", "replace").strip()
        cb(f"[技能] fclones 查重失败：{(err or '没有输出')[-200:]}", "warn")
        return {"ok": False, "msg": "fclones 执行失败"}
    try:
        data = json.loads(text)
    except Exception as exc:  # noqa: BLE001
        cb(f"[技能] 查重结果解析失败：{exc}", "warn")
        return {"ok": False, "msg": str(exc)}
    stats = ((data or {}).get("header") or {}).get("stats") or {}
    try:
        count = int(stats.get("redundant_file_count") or 0)
        size = float(stats.get("redundant_file_size") or 0)
    except Exception:  # noqa: BLE001
        count, size = 0, 0.0
    if count <= 0:
        cb("[技能] 与归档库比对完成：没有内容完全相同的文件", "")
        return {"ok": True, "msg": "无重复文件", "redundant": 0, "bytes": 0}
    root_norm = os.path.normcase(os.path.abspath(root))
    shown = 0
    for group in (data or {}).get("groups") or []:
        files = [str(f) for f in (group.get("files") or [])]
        if not files:
            continue
        in_arc = [f for f in files if os.path.normcase(os.path.abspath(f)).startswith(root_norm)]
        in_src = [f for f in files if f not in in_arc]
        if not in_arc or not in_src:
            continue
        try:
            rel = os.path.relpath(in_arc[0], root)
        except Exception:  # noqa: BLE001
            rel = in_arc[0]
        cb(f"[技能] 重复：{Path(in_src[0]).name} 与归档库中的 {rel} 内容完全一致", "warn")
        shown += 1
        if shown >= 3:
            break
    msg = f"发现 {count} 个文件已被归档过（{_human_size(size)}）"
    cb(f"[技能] {msg}，建议先确认再归档，避免重复占用空间", "warn")
    return {"ok": True, "msg": msg, "redundant": count, "bytes": size}


register({
    "id": "dedupe_precheck",
    "name": "归档前与归档库查重",
    "trigger": "归档复制前",
    "description": "调用开源工具 fclones（GitHub: pkolaczk/fclones，MIT 协议）对待归档目录和归档库"
                   "做内容哈希比对，找出已经归档过的相同文件并提醒，避免同一份数据重复占空间。"
                   "只读扫描，不会删除、移动或修改任何文件。",
    "default_enabled": True,
    "options": [{
        "key": "min_size_mb",
        "label": "最小参与查重的文件",
        "default": "1",
        "values": [("0", "全部文件（最慢）"), ("1", "≥1MB（推荐）"), ("10", "≥10MB（最快）")],
    }],
    "pre_handler": _dedupe_pre_handler,
})

def run_pre_archive(source: str, cfg: dict, cb) -> list[dict]:
    """在归档复制前执行；失败只提醒，不阻塞归档。"""
    state = get_state(cfg)
    results = []
    for meta in SKILLS:
        handler = meta.get("pre_handler")
        if not handler:
            continue
        st = state.get(meta["id"], {})
        if not st.get("enabled", True):
            continue
        try:
            r = handler(source, st, cfg, cb) or {}
            results.append({"id": meta["id"], **r})
        except Exception as exc:  # noqa: BLE001
            cb(f"[技能] {meta['name']} 归档前执行异常：{exc}", "warn")
            results.append({"id": meta["id"], "ok": False, "msg": str(exc)})
    return results


def run_post_restore(source: str, cfg: dict, cb) -> list[dict]:
    """移出还原成功后执行；只补缺失，不覆盖当前登录。"""
    state = get_state(cfg)
    results = []
    for meta in SKILLS:
        handler = meta.get("restore_handler")
        if not handler:
            continue
        st = state.get(meta["id"], {})
        if not st.get("enabled", True):
            continue
        try:
            r = handler(source, st, cfg, cb) or {}
            results.append({"id": meta["id"], **r})
        except Exception as exc:  # noqa: BLE001
            cb(f"[技能] {meta['name']} 移出后执行异常：{exc}", "warn")
            results.append({"id": meta["id"], "ok": False, "msg": str(exc)})
    return results


def run_post_archive(source: str, info: dict, cfg: dict, cb) -> list[dict]:
    """在“归档成功且上传成功”后调用；每个技能独立报错，不影响归档结果。"""
    if not info.get("ok") or not info.get("cloud_ok"):
        return []
    state = get_state(cfg)
    results = []
    for meta in SKILLS:
        st = state.get(meta["id"], {})
        if not st.get("enabled", True):
            continue
        handler = meta.get("handler")
        if not handler:
            continue
        if str(info.get("mode") or "").lower().startswith("copy") \
                and not meta.get("apply_copy"):
            continue
        try:
            r = handler(source, st, cfg, cb) or {}
            results.append({"id": meta["id"], **r})
            if r.get("ok", True) and r.get("removed"):
                cb(f"[技能] {meta['name']}：{r.get('msg', '完成')}", "ok")
        except Exception as exc:  # noqa: BLE001
            cb(f"[技能] {meta['name']} 执行异常：{exc}", "warn")
            results.append({"id": meta["id"], "ok": False, "msg": str(exc)})
    return results


def run_manual(skill_id: str, cfg: dict, values: dict | None = None,
               cb=None) -> dict:
    """在技能中心点“执行一次”时调用；不参与归档前后的自动钩子。"""
    meta = next((m for m in SKILLS if m.get("id") == skill_id), None)
    if not meta or not meta.get("manual_handler"):
        return {"ok": False, "msg": "这个技能不支持手动执行"}
    state = get_state(cfg).get(skill_id, {})
    if isinstance(values, dict):
        state.update(values)
    try:
        result = meta["manual_handler"](None, state, cfg, cb or (lambda *_a, **_k: None))
        return result or {"ok": True, "msg": "执行完成"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "msg": str(exc)}


def _h_tidy_manual(source, state: dict, cfg: dict, cb) -> dict:
    return h_tidy.run(mode=str(state.get("mode") or "preview"),
                      scope=str(state.get("scope") or "safe"),
                      min_age_days=int(state.get("min_age_days") or 1),
                      cfg=cfg, cb=cb)


register({
    "id": "h_tidy",
    "name": "H 盘安全整理",
    "trigger": "手动执行（默认只预览，不移动）",
    "description": "扫描 H 盘根目录和“豆包生成的文件”的散落文件，按文档、表格、图片、"
                   "音视频、压缩包等类型整理到 H:\\整理归档。程序目录、归档库、脚本、"
                   "快捷方式、配置、数据库、隐藏/系统/云占位文件和最近修改的文件一律不动；"
                   "不覆盖同名文件，默认先出预览报告，确认后才移动。"
                   "可在 H:\\整理归档\\保护名单.txt 中每行写一个绝对路径，永久排除该目录/文件。",
    "default_enabled": True,
    "options": [
        {
            "key": "mode",
            "label": "执行方式",
            "default": "preview",
            "values": [("preview", "只预览，不移动（推荐）"),
                       ("move", "按分类移动文件")],
        },
        {
            "key": "scope",
            "label": "扫描范围",
            "default": "safe",
            "values": [("safe", "H盘散落文件（推荐）"),
                       ("all", "H盘全盘（跳过工程/程序目录）")],
        },
        {
            "key": "min_age_days",
            "label": "最少闲置天数",
            "default": "1",
            "values": [("0", "0 天（包含刚修改的文件）"),
                       ("1", "1 天（推荐）"),
                       ("7", "7 天（更保守）")],
        },
    ],
    "manual_handler": _h_tidy_manual,
    "manual_label": "立即整理",
})


def _h_maintenance_manual(source, state: dict, cfg: dict, cb) -> dict:
    return h_maintenance.run(state, cfg, cb)


register({
    "id": "h_maintenance",
    "name": "H 盘清理、优化与保护",
    "trigger": "手动执行（先整理，再做维护）",
    "description": "在 H 盘整理后继续做四件事：清理临时/半截文件；分析或优化 H 盘；"
                   "生成或安装 H 盘回收站保护脚本（避免损坏的回收站索引越满越卡）；"
                   "检查或准备 BitLocker 加密。加密不会自动执行，必须由管理员手动运行确认，"
                   "避免把盘锁死。",
    "default_enabled": True,
    "options": [
        {
            "key": "clean",
            "label": "垃圾清理",
            "default": "preview",
            "values": [("preview", "只预览临时文件（推荐）"),
                       ("execute", "删除临时/半截文件"),
                       ("off", "不清理")],
        },
        {
            "key": "optimize",
            "label": "H 盘优化",
            "default": "analyze",
            "values": [("analyze", "只分析（推荐）"),
                       ("execute", "执行 defrag 优化"),
                       ("off", "不优化")],
        },
        {
            "key": "recycle",
            "label": "回收站保护",
            "default": "script",
            "values": [("script", "只生成保护脚本（推荐）"),
                       ("install", "安装为每小时计划任务"),
                       ("off", "不处理")],
        },
        {
            "key": "encrypt",
            "label": "H 盘加密",
            "default": "check",
            "values": [("check", "检查状态并生成准备脚本"),
                       ("prepare", "生成加密脚本（不自动加密）"),
                       ("off", "不处理")],
        },
    ],
    "manual_handler": _h_maintenance_manual,
    "manual_label": "执行维护",
})


