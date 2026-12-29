"""Analyze 私有线程与会话缓存；不写 Run Store，不执行清理。"""
from __future__ import annotations

import stat
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .analyzer import MAX_COMPARISON_ENTRIES, AnalysisUpdate, SpaceAnalysis, analyze_path, directory_identity
from .macos import scan_symlink_anchor, symlink_component
from .scan_tui import PauseObservableControl
from .space_changes import SpaceChanges, compare_space
from .space_snapshots import Baseline

__all__ = [
    "AnalysisJob",
    "CachedView",
    "PauseObservableControl",
    "SpaceCache",
]


class AnalysisJob:
    def __init__(self, path, protection, analyzer=analyze_path):
        self.control = PauseObservableControl()
        self.pause_requested = False
        self.started = time.monotonic()
        self.done = threading.Event()
        self.result: SpaceAnalysis | None = None
        self.error: BaseException | None = None
        self._lock = threading.Lock()
        self._update: AnalysisUpdate | None = None

        def publish(update):
            with self._lock:
                self._update = update

        def run():
            try:
                options = {"protection": protection, "control": self.control}
                if analyzer is analyze_path:
                    options["on_update"] = publish
                    options["include_empty"] = True
                self.result = self.control.run_task(analyzer, path, **options)
            except BaseException as exc:
                self.error = exc
            finally:
                self.done.set()

        self._run = run
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analyze-session")
        self._future = None

    def start(self):
        self._future = self._pool.submit(self._run)

    def request_pause(self) -> None:
        self.pause_requested = True
        self.control.pause_confirmed.clear()
        self.control.pause()

    def resume(self) -> None:
        self.pause_requested = False
        self.control.pause_confirmed.clear()
        self.control.resume()

    @property
    def paused(self) -> bool:
        return self.pause_requested and self.control.pause_confirmed.is_set()

    @property
    def update(self):
        with self._lock:
            return self._update

    def close(self):
        self.control.cancel()
        # 重复 Ctrl-C 也不能让仍在访问目录的 worker 脱离生命周期。
        while True:
            try:
                self._pool.shutdown(wait=False, cancel_futures=True)
                # Python 3.11 的 Thread.join 被 SIGINT 中断后可能提前返回；
                # 先等 worker 自己发出的完成信号，再回收线程。
                if self._future is not None and not self._future.cancelled():
                    self.done.wait()
                self._pool.shutdown(wait=True)
                return
            except KeyboardInterrupt:
                self.control.cancel()


def _identity(path: Path):
    if symlink_component(path, anchor=scan_symlink_anchor(path)):
        return None
    value = path.lstat()
    if not stat.S_ISDIR(value.st_mode):
        return None
    return directory_identity(value)


@dataclass
class CachedView:
    analysis: SpaceAnalysis
    identity: tuple
    cursor: int = 0
    observed_at: float = 0.0
    changes: SpaceChanges | None = None
    baseline_only: bool = False

    @property
    def entry_count(self) -> int:
        count = len(self.analysis.rows) + len(self.analysis.skipped_names)
        if self.changes:
            count += sum(row.after is None for row in self.changes.rows.values())
        return count


class SpaceCache:
    def __init__(self, max_views=16, max_entries=MAX_COMPARISON_ENTRIES, *, baseline: Baseline | None = None):
        self.max_views = max_views
        self.max_entries = max_entries
        self.baseline = baseline
        self._views: OrderedDict[Path, CachedView] = OrderedDict()

    def needs_refresh(self, path: Path) -> bool:
        view = self._views.get(path)
        return bool(view and view.baseline_only)

    def put(self, analysis: SpaceAnalysis, cursor=0, *, refresh=False) -> SpaceChanges | None:
        root = analysis.root
        previous = self._views.get(root)
        pinned = self.baseline is not None and self.baseline.root == root
        if analysis.cancelled:
            return SpaceChanges("扫描已取消，本次不比较。") if refresh or pinned else None
        if refresh:
            # 父页已重扫，旧子页只能作比较依据，不可在下钻时当作新结果。
            for path, view in self._views.items():
                if path != root and path.is_relative_to(root):
                    view.baseline_only = True
        if analysis.root_identity is None:
            if previous:
                previous.baseline_only = True
            return SpaceChanges("目录身份无法核实，本次不比较。") if refresh or pinned else None
        try:
            identity = _identity(root)
        except OSError:
            identity = None
        if identity is None or identity != analysis.root_identity:
            self.discard(root)
            return SpaceChanges("目录身份无法核实，本次不比较。") if refresh or pinned else None
        if previous and identity != previous.identity:
            self.discard(root)
            previous = None
        if len(analysis.rows) + len(analysis.skipped_names) > self.max_entries or analysis.comparison_limit:
            if previous:
                previous.baseline_only = True
            return SpaceChanges("超出比较上限，请进入子目录后刷新。") if refresh or pinned else None

        now = time.monotonic()
        changes = None
        if pinned:
            changes = self.baseline.compare(analysis)
        elif refresh:
            changes = (compare_space(previous.analysis, analysis, now - previous.observed_at)
                       if previous else SpaceChanges("没有可用的同目录记录，已重新开始计量。"))
        if previous and previous.analysis.complete and not analysis.complete:
            # 仍展示刚取得的部分结果。下一次刷新继续和上次完整计量比较。
            previous.baseline_only = True
            return changes
        view = CachedView(analysis, identity, cursor, now, changes)
        # 大量路径同时迁入、迁出时，明细仍可查看，但优先缓存当前结果供下次比较。
        if view.entry_count > self.max_entries:
            view.changes = None
            view.baseline_only = pinned
        self._views[root] = view
        self._views.move_to_end(root)
        while (len(self._views) > self.max_views or
               sum(item.entry_count for item in self._views.values()) > self.max_entries or
               sum(len(item.analysis.link_groups) for item in self._views.values()) > self.max_entries):
            self._views.popitem(last=False)
        return changes

    def get(self, path):
        view = self._views.get(path)
        if view is None or view.baseline_only:
            return None
        try:
            same = _identity(path) == view.identity
        except OSError:
            same = False
        if not same:
            self._views.pop(path, None)
            return None
        self._views.move_to_end(path)
        return view

    def remember_cursor(self, path, cursor):
        if path in self._views:
            self._views[path].cursor = cursor

    def discard(self, path):
        self._views.pop(path, None)
