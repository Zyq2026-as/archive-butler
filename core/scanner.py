"""扫描引擎：多线程统计目录大小，并按"体积 + 闲置时间"打分推荐。

设计要点
- 每个扫描根下的第一层子目录视为一个"软件条目"
- 用 os.scandir 递归（比 PowerShell 的 Get-ChildItem 快约 5 倍）
- 不跟随符号链接/Junction，避免把归档库重复统计进来
"""
from __future__ import annotations

import ctypes
import os
import stat as statlib
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass

from . import settings


@dataclass
class Entry:
    path: str
    name: str
    size_bytes: int = 0
    file_count: int = 0
    last_used: float = 0.0          # 目录内最新修改时间（秒）
    score: float = 0.0
    status: str = "未归档"
    target: str = ""
    note: str = ""

    @property
    def size_mb(self) -> float:
        return self.size_bytes / (1024 * 1024)

    @property
    def idle_days(self) -> float:
        if not self.last_used:
            return 0.0
        return max(0.0, (time.time() - self.last_used) / 86400)


def _lower_current_thread() -> None:
    """扫描线程主动降一级优先级，别和 Tk 主线程抢 CPU/磁盘。"""
    if os.name != "nt":
        return
    try:
        k32 = ctypes.windll.kernel32
        k32.SetThreadPriority(k32.GetCurrentThread(), -1)  # BELOW_NORMAL
    except Exception:  # noqa: BLE001
        pass


def dir_stats(path: str) -> tuple[int, int, float]:
    """返回 (总字节, 文件数, 最新修改时间)。不跟随链接。"""
    total = 0
    count = 0
    newest = 0.0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        if statlib.S_ISDIR(st.st_mode):
                            stack.append(e.path)
                        elif statlib.S_ISREG(st.st_mode):
                            total += st.st_size
                            count += 1
                            # 每 1024 个文件让出一次 GIL，避免大目录统计时界面卡顿。
                            if count % 1024 == 0:
                                time.sleep(0)  # noqa: PYI
                            if st.st_mtime > newest:
                                newest = st.st_mtime
                    except OSError:
                        pass
        except OSError:
            pass
    if newest == 0.0:
        try:
            newest = os.stat(path, follow_symlinks=False).st_mtime
        except OSError:
            pass
    return total, count, newest


def score_of(size_mb: float, idle_days: float, cfg: dict) -> float:
    """0-100 分：越占地方、越久没用，分数越高（越值得归档）。"""
    big = min(size_mb / max(cfg.get("min_size_mb", 200) * 5, 1), 1.0)
    idle = min(idle_days / max(cfg.get("idle_days", 30) * 6, 1), 1.0)
    return round(big * 60 + idle * 40, 1)


def list_candidates(cfg: dict) -> list[str]:
    """列出扫描根下的第一层子目录（即候选软件目录）。"""
    out: list[str] = []
    for root in cfg.get("scan_roots", []):
        if not root or not os.path.isdir(root):
            continue
        try:
            with os.scandir(root) as it:
                for e in it:
                    try:
                        if not e.is_dir(follow_symlinks=False):
                            continue
                    except OSError:
                        continue
                    p = e.path
                    if settings.is_excluded(p, cfg):
                        continue
                    if os.path.islink(p) or os.path.isjunction(p):
                        continue
                    out.append(p)
        except OSError:
            continue
    return out


def scan(cfg: dict, progress=None, workers: int | None = None) -> list[Entry]:
    """扫描候选目录，返回按分数从高到低排序的条目列表。"""
    cands = list_candidates(cfg)
    # 已归档的条目在原位置是链接，会被 list_candidates 跳过，
    # 这里从记录库把它们补回列表，否则无法在界面上选中还原。
    archived: list[tuple[str, object]] = []
    try:
        from . import store as store_mod
        for rec in store_mod.list_records("已归档"):
            p = rec["path"]
            if p not in cands and os.path.lexists(p):
                archived.append((p, rec))
    except Exception:  # noqa: BLE001
        archived = []
    archived_paths = {p for p, _ in archived}
    total = len(cands)
    done = 0
    entries: list[Entry] = []

    for p, rec in archived:
        e = Entry(path=p, name=os.path.basename(p),
                  size_bytes=int(rec["size_bytes"] or 0), note="已归档")
        e.score = 0.0
        entries.append(e)

    def work(p: str) -> Entry:
        _lower_current_thread()
        size, cnt, newest = dir_stats(p)
        e = Entry(path=p, name=os.path.basename(p), size_bytes=size,
                  file_count=cnt, last_used=newest)
        e.score = score_of(e.size_mb, e.idle_days, cfg)
        return e

    # 8 个线程同时啃多个大目录会挤满机械盘/杀软扫描队列，界面反而更卡。
    # 默认最多 4 个，并按 0.1 秒合并进度消息，减少 Tk 回调次数。
    if workers is None:
        workers = min(4, max(2, (os.cpu_count() or 4) // 2))
    last_progress = [0.0]

    def report(done: int, total: int, name: str) -> None:
        now = time.monotonic()
        if done < total and now - last_progress[0] < 0.1:
            return
        last_progress[0] = now
        if progress:
            progress(done, total, name)

    with ThreadPoolExecutor(max_workers=max(2, workers)) as pool:
        futures = {pool.submit(work, p): p for p in cands}
        for fut in as_completed(futures):
            p = futures[fut]
            done += 1
            try:
                entries.append(fut.result())
            except Exception:  # noqa: BLE001
                entries.append(Entry(path=p, name=os.path.basename(p), note="统计失败"))
            report(done, total, os.path.basename(p))

    for e in entries:
        if e.path in archived_paths:
            continue
        if e.size_mb < cfg.get("min_size_mb", 0) and not e.note:
            e.note = "低于最小体积"
    # 已归档的排在最上面，方便找到并还原；其余按推荐分降序
    entries.sort(key=lambda x: (0 if x.path in archived_paths else 1, -x.score))
    return entries
