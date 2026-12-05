"""配置读写：全部设置保存在项目目录下的 配置.json。"""
from __future__ import annotations

import json
import os
import sys
from fnmatch import fnmatch
from pathlib import Path

if getattr(sys, "frozen", False):
    # 打包成 exe 后，配置与记录放在 exe 同目录，而不是临时解包目录
    APP_DIR = Path(sys.executable).resolve().parent
else:
    APP_DIR = Path(__file__).resolve().parent.parent
CONFIG_PATH = APP_DIR / "配置.json"

APP_VERSION = "1.6.38"
# 更新方式与原「软件归档助手」一致：从本地更新源目录挑版本最高的安装包
DEFAULT_UPDATE_SOURCE = str(APP_DIR / "更新")

DEFAULTS: dict = {
    "archive_root": r"H:\软件归档",
    "scan_roots": [r"C:\Program Files", r"C:\Program Files (x86)"],
    "link_mode": "junction",          # junction | symlink | copy
    "min_size_mb": 200,
    "idle_days": 30,
    "keep_archive_after_restore": False,
    # 默认直接归档，不做逐文件内容比对；如出现缺失，用「修复工具」按清单补全
    "archive_verify_after_copy": False,
    "compress_after_archive": False,  # 仅 copy 模式：归档后 7z 极限压缩
    "compress_level": 9,              # 5 快速 / 7 标准 / 9 极限
    "sevenzip_path": "",              # 空 = 自动查找
    # 云盘上传统一压缩：所有归档项先压成 7z，再上传
    "cloud_compress_before_upload": True,
    "cloud_compress_staging": r"H:\软件归档\_云端压缩",
    "cloud_keep_staged_zip": False,
    # 归档完成后自动压缩并上传（默认阿里云盘）
    "archive_auto_cloud": True,
    "archive_cloud_provider": "ali",  # ali | baidu
    "exclude": [],
    # 规则引擎（参考 organize-tool / DropIt 的同类设置）
    "naming_template": "{drive}_{name}",   # 归档目录命名模板，变量见 settings.render_name
    "conflict_policy": "rename",           # rename=自动编号 | skip=跳过 | overwrite=覆盖
    "min_free_gb": 5,                      # 归档盘剩余空间低于该值时拒绝归档
    "exclude_glob": [],                    # 通配符排除：*.tmp、*\\Cache\\*、re:^D:\\Temp
    "theme": "light",
    "show_disk_banner": True,         # 主界面顶部显示硬盘可用容量
    "update_source": DEFAULT_UPDATE_SOURCE,
    "update_auto_check": False,
    # 安全与操作习惯
    "confirm_archive": True,
    "confirm_restore": True,
    "skip_system_paths": True,
    "auto_scan_on_start": False,
    # 云盘中心
    "cloud_login_mode": "qr",         # qr | password
    "cloud_auto_refresh": True,
    "cloud_refresh_seconds": 30,
    # 安卓 USB 归档
    "android_adb_path": "",
    "android_backup_root": r"H:\软件归档\安卓备份",
    "android_backup_apps": True,
    "android_backup_files": True,
    # 归档后技能：归档成功并上云后自动执行；配置在 core/skills.py 注册
    "skills": {},
    # 拖入归档：先复制到 H 盘压缩，再上传云盘
    "drop_staging_root": r"H:\软件归档\_拖入压缩",
    "drop_remote_dir": "/软件归档/拖入归档",
    "drop_provider": "ali",           # ali | baidu | tianyi
    "drop_move_to_recycle": True,     # 上传成功后把本地原件移入回收站
    "drop_keep_h_zip": False,         # 上传成功后保留 H 盘 7z
    # 以下 4 项由 drop_ui.py 写入、core/drop_archive.py 读取：
    # 必须登记在 DEFAULTS，否则 load() 会过滤掉，save() 再抹除（v1.6.34 修复）
    "drop_cloud_enabled": True,       # 是否上传云盘；关闭则只保存到本地目录
    "drop_local_dir": r"H:\软件归档\拖入归档",  # 本地归档目录
    "drop_local_keep": False,         # 上传成功后本地再保留一份归档包
    "drop_compress_level": 9,         # 7z 压缩级别：0=不压缩（单文件）/ 1=快速 / 9=极限
}


def _norm(p: str) -> str:
    return os.path.normpath(str(p)).rstrip("\\").lower()


def load() -> dict:
    """读取配置：缺失项用默认值补齐，未知项原样保留。

    未知项不能丢：新增功能写入的键若未同步登记到 DEFAULTS，旧逻辑会在
    load() 静默过滤、save() 全量回写时把它永久抹除（拖入归档设置曾因此回退）。
    """
    cfg = dict(DEFAULTS)
    cfg["scan_roots"] = list(DEFAULTS["scan_roots"])
    cfg["exclude"] = list(DEFAULTS["exclude"])
    cfg["exclude_glob"] = list(DEFAULTS["exclude_glob"])
    if CONFIG_PATH.exists():
        try:
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    cfg[k] = v
        except Exception:
            pass
    return cfg


def save(cfg: dict) -> None:
    CONFIG_PATH.write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def archive_root(cfg: dict) -> Path:
    p = Path(cfg["archive_root"])
    p.mkdir(parents=True, exist_ok=True)
    return p


def is_excluded(path: str, cfg: dict) -> bool:
    """排除判断：路径前缀 + 通配符（glob）+ 正则（re: 开头）。

    与 organize-tool / DropIt 的规则过滤一致，三种写法可以混用：
      D:\\Temp              路径前缀，包含其所有子目录
      *.tmp                 通配符，匹配文件名或完整路径
      */Cache/*             通配符，匹配路径中任意一级目录
      re:^[A-Z]:\\\\Windows  正则，整条路径匹配
    """
    t = _norm(path)
    for e in cfg.get("exclude", []):
        if not e:
            continue
        n = _norm(e)
        if t == n or t.startswith(n + "\\"):
            return True

    raw = str(path)
    low = raw.lower().replace("/", "\\")
    name = os.path.basename(low.rstrip("\\"))
    for pat in cfg.get("exclude_glob", []) or []:
        p = str(pat).strip()
        if not p:
            continue
        if p.lower().startswith("re:"):
            try:
                import re
                if re.search(p[3:], raw, re.IGNORECASE):
                    return True
            except re.error:
                continue
            continue
        q = p.lower().replace("/", "\\")
        if fnmatch(low, q) or fnmatch(name, q):
            return True
        # 目录中间级匹配：*\Cache\*
        if q.startswith("*") or q.endswith("*"):
            if fnmatch(low, q) or fnmatch(low + "\\", q):
                return True
    return False


def render_name(template: str, src: str) -> str:
    """按模板生成归档目录名。

    支持变量：{name} 目录名、{drive} 盘符、{date} 2026-12-04、
    {yyyy} {mm} {dd}、{parent} 上级目录名、{index} 冲突序号（由调用方补）。
    模板非法字符会被替换，空模板回退到默认格式。
    """
    import datetime

    tpl = str(template or "").strip() or "{drive}_{name}"
    p = Path(src)
    now = datetime.datetime.now()
    values = {
        "name": p.name,
        "drive": (p.drive.rstrip(":") or "X"),
        "parent": p.parent.name,
        "date": now.strftime("%Y-%m-%d"),
        "yyyy": now.strftime("%Y"),
        "mm": now.strftime("%m"),
        "dd": now.strftime("%d"),
    }
    try:
        out = tpl.format(**values)
    except (KeyError, IndexError, ValueError):
        out = "{drive}_{name}".format(**values)
    for ch in '<>:"/\\|?*':
        out = out.replace(ch, "_")
    out = out.strip(" .")
    return out or values["name"]


def format_size(num: int) -> str:
    n = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} TB"











