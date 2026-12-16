"""扫描引擎 · 独立实现（依据 specs/01-scan-engine.md）。

职责：目录大小统计（硬链接去重、符号链接不跟随）、并发、协作式取消、
忽略规则、聚合结果。全部为本项目原创实现。
"""
from __future__ import annotations

import fnmatch
import os
import stat
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import nullcontext
from dataclasses import dataclass, replace
from pathlib import Path

from .application_languages import scan_application_languages
from .application_binaries import scan_application_binaries
from .application_updates import scan_chrome_versions
from .application_ownership import ApplicationResolver
from .cleanup_guards import CleanupGuardContext
from .docker import scan_docker_resources
from .caskroom import CaskScanCache, scan_caskroom_versions
from .downloads import scan_downloads
from .filesystem import entry_stamp, filesystem_id_retry, lstat_retry, scandir_entries
from .knowledge_base import KnowledgeBase
from .macos import (
    discover_darwin_user_cache,
    discover_trash_paths,
    scan_symlink_anchor,
    symlink_component,
)
from .models import (
    FILESYSTEM_RESOURCE_KINDS,
    FileFacts,
    Item,
    ScanIssue,
    ScanResult,
    normalize_path,
)
from .predicates import Predicate, ProtectionGate, SubstringPathPredicate
from .processes import capture_process_snapshot
from .project_activity import ActivityIndex, guard_artifact
from .project_artifacts import (
    ZIG_ARTIFACTS, artifact_name, assess_project_artifact, project_scope_block_reason,
)
from .progress import (
    ProgressSnapshot,
    ProgressTaskSpec,
    TaskProgress,
    WeightedProgress,
)
from .scanpoints import (
    DEFAULT_PROJECT_ROOT_NAMES,
    DOMAINS,
    PROJECT_ARTIFACT_GLOBS,
    PROJECT_ARTIFACT_NAMES,
    PROJECT_ARTIFACT_SUBDIRECTORIES,
    PROJECT_MARKER_GLOBS,
    PROJECT_MARKER_NAMES,
    SAFETY_ORDER,
    ScanPoint,
    project_artifact_note,
)
from .startup_items import scan_broken_startup_items
from .codex_home import scan_codex_home
from .storage_diagnostics import (
    scan_codex_browser_storage_diagnostics,
    scan_codex_storage_artifact_diagnostics,
    scan_darwin_temp_updater_diagnostics,
    scan_open_unlinked_diagnostics,
    scan_retention_diagnostics,
    scan_sqlite_diagnostics,
)
from .task_graph import TaskSpec as GraphTaskSpec
from .task_graph import execute_task_graph
from .workbuddy import scan_workbuddy_storage


class Cancelled(Exception):
    pass


class Control:
    """协作式控制：pause/resume/cancel（specs §控制）。"""
    def __init__(self):
        self._cancel = threading.Event()
        self._pause = threading.Event()
        self._pause.set()  # set = running
        # SIGINT handler 只赋值，不在可能被中断的锁上再次加锁。
        self.interrupt_requested = False

    def cancel(self):
        self._cancel.set()
        self._pause.set()

    def pause(self):
        self._pause.clear()

    def resume(self):
        self._pause.set()

    def checkpoint(self):
        if self.interrupt_requested:
            raise Cancelled()
        self._pause.wait()          # 阻塞直到 resume
        if self._cancel.is_set() or self.interrupt_requested:
            raise Cancelled()

    def run_task(self, action, *args, **kwargs):
        """运行实际工作；交互控制可观察其生命周期，普通 CLI 不增加状态。"""
        return action(*args, **kwargs)

    def delegating(self):
        """协调线程等待子任务时不代表仍有文件操作在进行。"""
        return nullcontext()


class IgnoreRules(ProtectionGate):
    """兼容 ``--ignore`` 的保护闸；知识库规则始终最先判定。"""

    def __init__(
        self,
        patterns: list[str] | None = None,
        knowledge_base: KnowledgeBase | None = None,
    ) -> None:
        cleaned = tuple(pattern.strip() for pattern in (patterns or []) if pattern.strip())
        predicates = (SubstringPathPredicate(cleaned),) if cleaned else ()
        super().__init__(knowledge_base=knowledge_base, predicates=predicates)


def _predicates_ignore_after_knowledge_base(
    protection: Predicate,
    facts: FileFacts,
) -> bool:
    if isinstance(protection, ProtectionGate):
        return protection.predicates_ignore(facts)
    return protection.should_ignore(facts)


@dataclass
class _DirectoryMeasurement:
    size: int = 0
    logical_size: int = 0
    allocated_size: int = 0
    cloud_file_count: int = 0
    cloud_logical_size: int = 0
    latest_mtime: float = 0.0
    excluded_paths: int = 0
    cross_device_paths: int = 0
    descendant_stamp: int = 0


@dataclass(frozen=True)
class _ScanCandidate:
    facts: FileFacts
    root: FileFacts
    path_source: str = "builtin"


@dataclass(frozen=True)
class _ScanRoot:
    path: Path
    path_source: str = "builtin"


def _measure_dir(
    root: Path,
    ctl: Control,
    seen_inodes: set[tuple[int, int]],
    protection: Predicate,
    issues: list[ScanIssue],
    task: str,
    progress: TaskProgress | None = None,
    device_boundary: int | None = None,
    hardlinks: dict[tuple[int, int], tuple[int, int]] | None = None,
    on_path: Callable[[Path], None] | None = None,
) -> _DirectoryMeasurement:
    measurement = _DirectoryMeasurement()
    root_facts = _inspect_path(
        root,
        issues,
        task,
        protection,
        missing_is_issue=True,
    )
    if root_facts is None:
        measurement.excluded_paths += 1
        return measurement
    if stat.S_ISLNK(root_facts.stat.st_mode) or not stat.S_ISDIR(
        root_facts.stat.st_mode
    ):
        return measurement
    filesystem_boundary: int | None = None
    if device_boundary is not None:
        try:
            filesystem_boundary = filesystem_id_retry(root_facts.path)
        except OSError as exc:
            _append_issue(issues, exc, root_facts.path, task)
            measurement.excluded_paths += 1
            return measurement
    directories = [root_facts]
    while directories:
        ctl.checkpoint()
        directory = directories.pop()
        if on_path is not None:
            on_path(directory.path)
        current_directory = _inspect_path(
            directory.path,
            issues,
            task,
            protection,
            missing_is_issue=True,
        )
        if (
            current_directory is None
            or stat.S_ISLNK(current_directory.stat.st_mode)
            or not stat.S_ISDIR(current_directory.stat.st_mode)
        ):
            measurement.excluded_paths += 1
            continue
        directory = current_directory
        if device_boundary is not None:
            if directory.stat.st_dev != device_boundary:
                measurement.cross_device_paths += 1
                issues.append(
                    ScanIssue(
                        code="cross_device_skipped",
                        message="检测到其它文件系统挂载点，已停止跨卷遍历",
                        task=task,
                        path=directory.path,
                        blocking=False,
                    )
                )
                continue
            try:
                current_filesystem = filesystem_id_retry(directory.path)
            except OSError as exc:
                _append_issue(issues, exc, directory.path, task)
                measurement.excluded_paths += 1
                continue
            if current_filesystem != filesystem_boundary:
                measurement.cross_device_paths += 1
                issues.append(
                    ScanIssue(
                        code="cross_device_skipped",
                        message="检测到其它文件系统挂载点，已停止跨卷遍历",
                        task=task,
                        path=directory.path,
                        blocking=False,
                    )
                )
                continue
        if directory.is_dataless:
            measurement.cloud_file_count += 1
            measurement.latest_mtime = max(
                measurement.latest_mtime,
                directory.stat.st_mtime,
            )
            continue
        try:
            for entry in scandir_entries(directory.path):
                ctl.checkpoint()
                if progress is not None:
                    progress.advance()
                if (
                    isinstance(protection, ProtectionGate)
                    and protection.knowledge_base_ignores(entry.path)
                ):
                    measurement.excluded_paths += 1
                    continue
                facts = _facts_from_entry(
                    entry,
                    issues,
                    task,
                )
                if facts is None:
                    measurement.excluded_paths += 1
                    continue
                if _predicates_ignore_after_knowledge_base(
                    protection, facts
                ):
                    measurement.excluded_paths += 1
                    continue
                measurement.descendant_stamp ^= entry_stamp(facts.path, facts.stat)
                if stat.S_ISLNK(facts.stat.st_mode):
                    continue
                if (
                    device_boundary is not None
                    and facts.stat.st_dev != device_boundary
                ):
                    measurement.cross_device_paths += 1
                    issues.append(
                        ScanIssue(
                            code="cross_device_skipped",
                            message="检测到其它文件系统挂载点，已停止跨卷遍历",
                            task=task,
                            path=facts.path,
                            blocking=False,
                        )
                    )
                    continue
                measurement.latest_mtime = max(
                    measurement.latest_mtime, facts.stat.st_mtime
                )
                if facts.is_probable_cloud_placeholder:
                    measurement.cloud_file_count += 1
                    if stat.S_ISREG(facts.stat.st_mode):
                        measurement.logical_size += facts.logical_size
                        measurement.cloud_logical_size += facts.logical_size
                elif stat.S_ISDIR(facts.stat.st_mode):
                    directories.append(facts)
                else:
                    key = (facts.stat.st_dev, facts.stat.st_ino)
                    if facts.stat.st_nlink > 1:
                        if hardlinks is not None:
                            hardlinks[key] = (facts.logical_size, facts.allocated_size)
                        if key in seen_inodes:
                            continue
                        seen_inodes.add(key)
                    measurement.logical_size += facts.logical_size
                    measurement.allocated_size += facts.allocated_size
                    measurement.size += facts.allocated_size
        except OSError as exc:
            _append_issue(issues, exc, directory.path, task)
            measurement.excluded_paths += 1
    return measurement


def _facts_from_entry(
    entry: os.DirEntry[str],
    issues: list[ScanIssue],
    task: str,
) -> FileFacts | None:
    path = Path(entry.path)
    try:
        stat_result = lstat_retry(path)
    except OSError as exc:
        _append_issue(issues, exc, path, task)
        return None
    return FileFacts(path=path, stat=stat_result)


def _inspect_path(
    path: str | os.PathLike[str],
    issues: list[ScanIssue],
    task: str,
    protection: Predicate,
    *,
    missing_is_issue: bool,
) -> FileFacts | None:
    normalized = normalize_path(path)
    if (
        isinstance(protection, ProtectionGate)
        and protection.knowledge_base_ignores(normalized)
    ):
        return None
    component = symlink_component(
        normalized,
        anchor=scan_symlink_anchor(normalized),
    )
    if component is not None and component != normalized:
        issues.append(
            ScanIssue(
                code="unsafe_symlink_ancestor",
                message="候选路径包含符号链接组件，已拒绝扫描",
                task=task,
                path=component,
            )
        )
        return None
    try:
        facts = FileFacts(path=normalized, stat=lstat_retry(normalized))
    except FileNotFoundError as exc:
        if missing_is_issue:
            _append_issue(issues, exc, normalized, task)
        return None
    except (PermissionError, OSError) as exc:
        _append_issue(issues, exc, normalized, task)
        return None
    if _predicates_ignore_after_knowledge_base(protection, facts):
        return None
    return facts


def _append_issue(
    issues: list[ScanIssue],
    error: OSError,
    path: str | os.PathLike[str],
    task: str,
) -> None:
    if isinstance(error, PermissionError):
        code = "permission_denied"
    elif isinstance(error, FileNotFoundError):
        code = "path_disappeared"
    else:
        code = "filesystem_error"
    issues.append(
        ScanIssue(code=code, message=str(error), task=task, path=normalize_path(path))
    )


def _append_dataless_issue(
    issues: list[ScanIssue],
    path: Path,
    task: str,
) -> None:
    issues.append(
        ScanIssue(
            code="dataless_directory_skipped",
            message=(
                "检测到 macOS dataless 目录；"
                "为避免触发云端枚举或下载，已停止遍历"
            ),
            task=task,
            path=path,
        )
    )


_GLOB_MAGIC = frozenset("*?[")


def _has_glob_magic(component: str) -> bool:
    return any(character in component for character in _GLOB_MAGIC)


def _scan_point_weight(point: ScanPoint) -> int:
    return max(
        1,
        len(point.paths)
        + len(point.env_paths)
        + len(point.path_globs)
        + int(point.path_provider is not None),
    )


def _safe_glob_paths(
    pattern: str,
    ctl: Control,
    protection: Predicate,
    issues: list[ScanIssue],
    task: str,
    progress: TaskProgress | None,
) -> Iterator[Path]:
    """展开非递归路径 glob，且不穿过符号链接目录。"""
    expanded = os.path.abspath(os.path.expanduser(pattern))
    parts = Path(expanded).parts
    magic_index = next(
        (
            index
            for index, component in enumerate(parts)
            if _has_glob_magic(component)
        ),
        None,
    )
    if magic_index is None:
        yield normalize_path(expanded)
        return

    prefix = Path(*parts[:magic_index])
    prefix_facts = _inspect_path(
        prefix,
        issues,
        task,
        protection,
        missing_is_issue=False,
    )
    if (
        prefix_facts is None
        or stat.S_ISLNK(prefix_facts.stat.st_mode)
        or not stat.S_ISDIR(prefix_facts.stat.st_mode)
    ):
        return
    if prefix_facts.is_dataless:
        _append_dataless_issue(issues, prefix_facts.path, task)
        return

    candidates = [prefix_facts.path]
    final_index = len(parts) - 1
    for index in range(magic_index, len(parts)):
        component = parts[index]
        next_candidates: list[Path] = []
        for parent in candidates:
            ctl.checkpoint()
            if progress is not None:
                progress.advance()
            if _has_glob_magic(component):
                parent_facts = _inspect_path(
                    parent,
                    issues,
                    task,
                    protection,
                    missing_is_issue=True,
                )
                if (
                    parent_facts is None
                    or stat.S_ISLNK(parent_facts.stat.st_mode)
                    or not stat.S_ISDIR(parent_facts.stat.st_mode)
                ):
                    continue
                if parent_facts.is_dataless:
                    _append_dataless_issue(issues, parent_facts.path, task)
                    continue
                try:
                    entries = sorted(
                        scandir_entries(parent),
                        key=lambda entry: entry.name,
                    )
                except OSError as exc:
                    _append_issue(issues, exc, parent, task)
                    continue
                for entry in entries:
                    ctl.checkpoint()
                    if progress is not None:
                        progress.advance()
                    if not fnmatch.fnmatchcase(entry.name, component):
                        continue
                    candidate = normalize_path(entry.path)
                    if (
                        isinstance(protection, ProtectionGate)
                        and protection.knowledge_base_ignores(candidate)
                    ):
                        continue
                    next_candidates.append(candidate)
            else:
                candidate = normalize_path(parent / component)
                if (
                    isinstance(protection, ProtectionGate)
                    and protection.knowledge_base_ignores(candidate)
                ):
                    continue
                next_candidates.append(candidate)

        if index < final_index:
            traversable: list[Path] = []
            for candidate in next_candidates:
                facts = _inspect_path(
                    candidate,
                    issues,
                    task,
                    protection,
                    missing_is_issue=False,
                )
                if (
                    facts is None
                    or stat.S_ISLNK(facts.stat.st_mode)
                    or not stat.S_ISDIR(facts.stat.st_mode)
                ):
                    continue
                if facts.is_dataless:
                    _append_dataless_issue(issues, facts.path, task)
                    continue
                traversable.append(facts.path)
            candidates = traversable
        else:
            candidates = next_candidates
        if not candidates:
            break

    yield from candidates


def _child_matches(point: ScanPoint, name: str) -> bool:
    if point.child_globs and not any(
        fnmatch.fnmatchcase(name, pattern) for pattern in point.child_globs
    ):
        return False
    suffix = Path(name).suffix.casefold()
    return not point.child_extensions or any(
        suffix == extension.casefold()
        for extension in point.child_extensions
    )


def _scan_point_roots(
    point: ScanPoint,
    ctl: Control,
    protection: Predicate,
    issues: list[ScanIssue],
    progress: TaskProgress | None,
) -> Iterator[_ScanRoot]:
    for raw_path in point.paths:
        ctl.checkpoint()
        if progress is not None:
            progress.advance()
        yield _ScanRoot(normalize_path(raw_path))
    trusted_environment_roots = (
        normalize_path(Path.home() / "Library" / "Caches"),
        normalize_path(Path.home() / ".cache"),
    )
    for name in point.env_paths:
        value = os.environ.get(name)
        if not value:
            continue
        ctl.checkpoint()
        if progress is not None:
            progress.advance()
        environment_path = normalize_path(value)
        if not any(
            environment_path == root
            or _is_descendant(environment_path, root)
            for root in trusted_environment_roots
        ):
            issues.append(
                ScanIssue(
                    code="unsafe_environment_path",
                    message=(
                        f"{name} 指向可信用户缓存根之外，已拒绝扫描和清理"
                    ),
                    task=point.category,
                    path=environment_path,
                )
            )
            continue
        yield _ScanRoot(environment_path, "environment")
    for pattern in point.path_globs:
        ctl.checkpoint()
        if progress is not None:
            progress.advance()
        yield from (
            _ScanRoot(path)
            for path in _safe_glob_paths(
                pattern,
                ctl,
                protection,
                issues,
                point.category,
                progress,
            )
        )
    if point.path_provider is not None:
        ctl.checkpoint()
        if progress is not None:
            progress.advance()
        if point.path_provider == "darwin-user-cache":
            discovery = discover_darwin_user_cache()
            issues.extend(discovery.issues)
            yield from (_ScanRoot(path) for path in discovery.paths)
        else:
            issues.append(
                ScanIssue(
                    code="path_discovery_failed",
                    message=f"未知路径发现器：{point.path_provider}",
                    task=point.category,
                )
            )


def _scan_point_candidates(
    point: ScanPoint,
    ctl: Control,
    protection: Predicate,
    issues: list[ScanIssue],
    progress: TaskProgress | None,
) -> Iterator[_ScanCandidate]:
    seen_roots: set[Path] = set()
    seen_candidates: set[Path] = set()
    for scan_root in _scan_point_roots(
        point, ctl, protection, issues, progress
    ):
        root = scan_root.path
        if root in seen_roots:
            continue
        seen_roots.add(root)
        root_facts = _inspect_path(
            root,
            issues,
            point.category,
            protection,
            # Analyze 路径来自本次目录枚举，消失不能当作可选扫描点未安装。
            missing_is_issue=point.domain == "analyze",
        )
        if (
            root_facts is None
            or stat.S_ISLNK(root_facts.stat.st_mode)
        ):
            continue
        if not point.expand_children:
            if root_facts.path not in seen_candidates:
                seen_candidates.add(root_facts.path)
                yield _ScanCandidate(
                    facts=root_facts,
                    root=root_facts,
                    path_source=scan_root.path_source,
                )
            continue
        if root_facts.is_dataless:
            if root_facts.path not in seen_candidates:
                seen_candidates.add(root_facts.path)
                yield _ScanCandidate(
                    facts=root_facts,
                    root=root_facts,
                    path_source=scan_root.path_source,
                )
            continue
        if not stat.S_ISDIR(root_facts.stat.st_mode):
            continue
        try:
            entries = sorted(
                scandir_entries(root_facts.path),
                key=lambda entry: entry.name,
            )
        except OSError as exc:
            _append_issue(issues, exc, root_facts.path, point.category)
            continue
        for entry in entries:
            ctl.checkpoint()
            if progress is not None:
                progress.advance()
            candidate = normalize_path(entry.path)
            if candidate in seen_candidates:
                continue
            if not _child_matches(point, entry.name):
                continue
            facts = _inspect_path(
                candidate,
                issues,
                point.category,
                protection,
                missing_is_issue=True,
            )
            if (
                facts is None
                or stat.S_ISLNK(facts.stat.st_mode)
            ):
                continue
            if point.child_extensions and not stat.S_ISREG(facts.stat.st_mode):
                continue
            seen_candidates.add(facts.path)
            yield _ScanCandidate(
                facts=facts,
                root=root_facts,
                path_source=scan_root.path_source,
            )


def _apply_scan_guards(
    item: Item, guards: CleanupGuardContext, result: ScanResult,
    checkpoint: Callable[[], None] = lambda: None,
) -> Item:
    if not item.actionable or item.resource_kind != "filesystem" or item.path is None:
        return item
    if item.domain != "trash" and item.identity is not None:
        move_reason = guards.move_block_reason(item.path, item.identity.device)
        if move_reason:
            return replace(item, actionable=False, preselected=False, action_block_reason=move_reason)
    if item.cleanup_scope == "codex-transient":
        # 专项扫描已完整判定；执行器会独立重读，扫描不重复遍历万级目录。
        return item
    assessment = guards.assess(
        item.path,
        process_markers=item.running_process_markers,
        darwin_cache_root=item.cleanup_root if item.cleanup_scope == "darwin-user-cache" else None,
        checkpoint=checkpoint,
    )
    if assessment.inspection_error:
        result.issues.append(ScanIssue(
            code="cleanup_guard_check_failed", message=assessment.inspection_error,
            task="cleanup-protection", path=item.path,
        ))
    if assessment.process_error and not any(i.code == "process_detection_failed" for i in result.issues):
        result.issues.insert(0, ScanIssue(
            code="process_detection_failed", message=assessment.process_error,
            task="running-process-protection",
        ))
    if assessment.resource_in_use and not any(i.code == "resource_in_use" for i in result.issues):
        result.issues.append(ScanIssue(
            code="resource_in_use", message="检测到相关工具正在运行，候选仅报告且不可执行",
            task=item.category, blocking=False,
        ))
    updater = assessment.updater
    actionable = not assessment.block_reason
    return replace(
        item,
        note="；".join(part for part in (item.note, assessment.note, assessment.block_reason) if part),
        actionable=actionable,
        action_block_reason=assessment.block_reason,
        running_process_markers=assessment.process_markers,
        safety="critical" if updater else item.safety,
        requires_explicit_selection=item.requires_explicit_selection or updater is not None,
        preselected=bool(item.preselected and actionable and updater is None),
        updater_status=updater.status if updater else "",
        installed_version=updater.installed_version if updater else "",
        staged_version=updater.staged_version if updater else "",
        updater_external_install=updater.external_install if updater else False,
    )


def _scan_guard_context(protection: Predicate) -> CleanupGuardContext:
    return CleanupGuardContext(protection, capture_process_snapshot,
                               application_resolver=ApplicationResolver(),
                               cask_scan_cache=CaskScanCache(protection))


def _scan_point(
    sp: ScanPoint,
    ctl: Control,
    protection: Predicate,
    progress: TaskProgress | None = None,
    guards: CleanupGuardContext | None = None,
    *,
    include_empty: bool = False,
    on_path: Callable[[Path], None] | None = None,
) -> ScanResult:
    result = ScanResult()
    guards = guards or _scan_guard_context(protection)
    try:
        for candidate in _scan_point_candidates(
            sp, ctl, protection, result.issues, progress
        ):
            facts = candidate.facts
            if on_path is not None:
                on_path(facts.path)
            hardlinks: dict[tuple[int, int], tuple[int, int]] = {}
            is_cloud_file = facts.is_probable_cloud_placeholder
            stamp = entry_stamp(facts.path, facts.stat)
            if is_cloud_file:
                logical_size = (
                    facts.logical_size if stat.S_ISREG(facts.stat.st_mode) else 0
                )
                allocated_size = 0
                size = 0
                cloud_file_count = 1
                cloud_logical_size = logical_size
                excluded_paths = 0
                cross_device_paths = 0
            elif stat.S_ISDIR(facts.stat.st_mode):
                measurement = _measure_dir(
                    facts.path,
                    ctl,
                    set(),
                    protection,
                    result.issues,
                    sp.category,
                    progress,
                    facts.stat.st_dev if sp.stay_on_device else None,
                    hardlinks,
                    on_path=on_path,
                )
                size = measurement.size
                stamp ^= measurement.descendant_stamp
                logical_size = measurement.logical_size
                allocated_size = measurement.allocated_size
                cloud_file_count = measurement.cloud_file_count
                cloud_logical_size = measurement.cloud_logical_size
                is_cloud_file = False
                excluded_paths = measurement.excluded_paths
                cross_device_paths = measurement.cross_device_paths
            else:
                is_cloud_file = False
                logical_size = facts.logical_size
                allocated_size = 0 if is_cloud_file else facts.allocated_size
                size = allocated_size
                cloud_file_count = 1 if is_cloud_file else 0
                cloud_logical_size = logical_size if is_cloud_file else 0
                excluded_paths = 0
                cross_device_paths = 0
                if facts.stat.st_nlink > 1:
                    hardlinks[(facts.stat.st_dev, facts.stat.st_ino)] = (logical_size, allocated_size)
            if size > 0 or cloud_file_count > 0 or include_empty:
                note = sp.note
                if excluded_paths:
                    suffix = f"包含 {excluded_paths} 个忽略/保护路径，默认不选"
                    note = f"{note}；{suffix}" if note else suffix
                if cross_device_paths:
                    suffix = (
                        f"包含 {cross_device_paths} 个跨卷挂载路径，"
                        "未计入容量且不可执行"
                    )
                    note = f"{note}；{suffix}" if note else suffix
                if cloud_file_count:
                    suffix = (
                        f"包含 {cloud_file_count} 个云占位文件（逻辑大小 "
                        f"{human(cloud_logical_size)}），不计入可回收容量且默认不选"
                    )
                    note = f"{note}；{suffix}" if note else suffix
                environment_override = candidate.path_source == "environment"
                exact = sp.requires_explicit_selection or environment_override
                safety = (
                    "critical"
                    if cloud_file_count
                    else "confirm"
                    if environment_override and sp.safety == "safe"
                    else sp.safety
                )
                if environment_override:
                    suffix = (
                        "来自环境变量覆盖路径；不会批量选择，执行必须逐项明确选择"
                    )
                    note = f"{note}；{suffix}" if note else suffix
                if sp.requires_privilege and "特权帮助器" not in note:
                    suffix = "需要尚未实现的特权帮助器，当前仅只读报告"
                    note = f"{note}；{suffix}" if note else suffix
                actionable = (
                    excluded_paths == 0
                    and cross_device_paths == 0
                    and cloud_file_count == 0
                    and not sp.requires_privilege
                )
                if excluded_paths:
                    action_block_reason = "包含忽略或保护路径"
                elif cross_device_paths:
                    action_block_reason = "包含跨卷挂载路径"
                elif cloud_file_count:
                    action_block_reason = "包含云占位文件"
                elif sp.requires_privilege:
                    action_block_reason = "需要尚未实现的特权帮助器"
                else:
                    action_block_reason = ""
                default_selected = (
                    safety == "safe"
                    if sp.default_selected is None
                    else sp.default_selected
                )
                result.items.append(
                    Item(
                        facts.path,
                        size,
                        sp.category,
                        safety,
                        note,
                        logical_size=logical_size,
                        allocated_size=allocated_size,
                        is_cloud_file=is_cloud_file,
                        cloud_file_count=cloud_file_count,
                        cloud_logical_size=cloud_logical_size,
                        actionable=actionable,
                        action_block_reason=action_block_reason,
                        requires_privilege=sp.requires_privilege,
                        identity=facts.identity,
                        preselected=(
                            default_selected
                            and actionable
                            and not exact
                            and size > 0
                        ),
                        excluded_paths=excluded_paths,
                        cross_device_paths=cross_device_paths,
                        domain=sp.domain,
                        path_source=candidate.path_source,
                        requires_explicit_selection=exact,
                        _review_stamp=stamp,
                        running_process_markers=sp.running_process_markers,
                        cleanup_scope=(
                            "darwin-user-cache"
                            if sp.path_provider == "darwin-user-cache"
                            else ""
                        ),
                        cleanup_root=(
                            candidate.root.path
                            if sp.path_provider == "darwin-user-cache"
                            else None
                        ),
                        cleanup_root_identity=(
                            candidate.root.identity
                            if sp.path_provider == "darwin-user-cache"
                            else None
                        ),
                    )
                )
                if not size and not cloud_file_count:
                    result.items[-1] = replace(
                        result.items[-1], actionable=False, preselected=False,
                        action_block_reason=action_block_reason or "零占用项仅供浏览",
                    )
                try:
                    result.items[-1] = _apply_scan_guards(result.items[-1], guards, result, ctl.checkpoint)
                except Cancelled:
                    result.items.pop()
                    raise
                if hardlinks:
                    result._hardlinks[result.items[-1]] = hardlinks
    except Cancelled:
        # 已完成候选仍可报告；正在计量的候选不能冒充完整结果。
        result.cancelled = True
    return result


def _deduplicate_hardlinks(result: ScanResult) -> ScanResult:
    if not result._hardlinks:
        return result
    # 先还原子任务的容量归属，再在合并后的候选中确定唯一归属。
    originals = [result._hardlink_originals.get(item, item) for item in result.items]
    measurements = {
        original: result._hardlinks[item]
        for item, original in zip(result.items, originals, strict=True)
        if item in result._hardlinks
    }
    owners: dict[tuple[int, int], Path] = {}
    for item in sorted(measurements, key=lambda item: (-len(item.path.parts), str(item.path))):
        for identity in measurements[item]:
            owners.setdefault(identity, item.path)

    deduplicated = ScanResult(issues=list(result.issues), cancelled=result.cancelled,
                              diagnostics=list(result.diagnostics))
    for original in originals:
        hardlinks = measurements.get(original, {})
        logical = allocated = 0
        for identity, sizes in hardlinks.items():
            owner = owners[identity]
            # 父项先保留其归属子项的字节，后续路径重叠处理才扣除子树。
            if owner != original.path and not _is_descendant(owner, original.path):
                logical += sizes[0]
                allocated += sizes[1]
        item = original
        if logical or allocated:
            item = replace(
                original,
                size=max(0, original.size - allocated),
                logical_size=(max(0, original.logical_size - logical)
                              if original.logical_size is not None else None),
                allocated_size=(max(0, original.allocated_size - allocated)
                                if original.allocated_size is not None else None),
                note=f"{original.note}；共享硬链接容量已计入其它候选，本路径仍可独立审阅".lstrip("；"),
            )
            deduplicated._hardlink_originals[item] = original
        deduplicated.items.append(item)
        if hardlinks:
            deduplicated._hardlinks[item] = hardlinks
    return deduplicated


def _scan_dynamic_point_with_progress(
    point: ScanPoint,
    ctl: Control,
    protection: Predicate,
    progress: TaskProgress,
    guards: CleanupGuardContext,
    *, file_roots_required: bool = False,
) -> ScanResult:
    try:
        ctl.checkpoint()
        progress.start()
        progress.advance()
        if point.scanner == "docker":
            result = scan_docker_resources()
        elif point.scanner == "broken-startup-items":
            result = scan_broken_startup_items(
                point.paths,
                protection,
                category=point.category,
                safety=point.safety,
                checkpoint=ctl.checkpoint,
                on_progress=progress.advance,
            )
        elif point.scanner == "downloads":
            result = scan_downloads(point.paths, protection, checkpoint=ctl.checkpoint,
                                    on_progress=progress.advance, require_roots=file_roots_required)
        elif point.scanner == "chrome-versions":
            result = scan_chrome_versions(point.paths, protection, checkpoint=ctl.checkpoint,
                                          on_progress=progress.advance)
        elif point.scanner == "application-binaries":
            result = scan_application_binaries(
                point.paths, protection, checkpoint=ctl.checkpoint,
                on_progress=progress.advance,
            )
        elif point.scanner == "application-languages":
            result = scan_application_languages(
                point.paths,
                protection,
                category=point.category,
                context_note=point.note,
                checkpoint=ctl.checkpoint,
                on_progress=progress.advance,
                include_resources=True,
            )
        elif point.scanner == "retention-diagnostics":
            result = scan_retention_diagnostics(protection)
        elif point.scanner == "darwin-temp-updater":
            result = scan_darwin_temp_updater_diagnostics(protection)
        elif point.scanner == "sqlite-freelist":
            result = scan_sqlite_diagnostics(protection)
        elif point.scanner == "open-unlinked":
            result = scan_open_unlinked_diagnostics(protection)
        elif point.scanner == "codex-storage-artifacts":
            result = scan_codex_storage_artifact_diagnostics(
                protection, exact_targets=True, checkpoint=ctl.checkpoint, on_progress=progress.advance,
            )
        elif point.scanner == "codex-home":
            result = scan_codex_home(
                protection, checkpoint=ctl.checkpoint, on_progress=progress.advance,
            )
        elif point.scanner == "codex-browser-storage":
            result = scan_codex_browser_storage_diagnostics(protection)
        elif point.scanner == "caskroom-versions":
            result = scan_caskroom_versions(
                protection, checkpoint=ctl.checkpoint,
                scan_cache=guards.cask_scan_cache,
            )
        elif point.scanner == "workbuddy-storage":
            result = scan_workbuddy_storage(protection)
        else:
            result = ScanResult(
                issues=[
                    ScanIssue(
                        code="scanner_unavailable",
                        message=f"未知动态扫描器：{point.scanner}",
                        task=point.category,
                    )
                ]
            )
        guarded = [_apply_scan_guards(item, guards, result, ctl.checkpoint) for item in result.items]
        if point.scanner == "codex-storage-artifacts":
            # 目标扫描器先生成结构统计，卷复核新增的阻断也必须反映在同次摘要中。
            blocks: dict[str, dict[str, int]] = {}
            for before, after in zip(result.items, guarded, strict=True):
                if before.cleanup_scope == "codex-transient" and before.actionable and not after.actionable:
                    reasons = blocks.setdefault(before.category, {})
                    reasons[after.action_block_reason] = reasons.get(after.action_block_reason, 0) + 1
            for row in result.diagnostics:
                if row.get("kind") == "codex_transient_targets":
                    for message, count in blocks.get(row["category"], {}).items():
                        row["actionable_count"] -= count
                        row["block_reasons"].append({"code": "trash_move_unavailable", "message": message, "count": count})
        result.items = guarded
        if result.cancelled:
            # 专项扫描器已经保存了完成的对象，不再通过检查点丢弃部分结果。
            progress.cancel()
            ctl.cancel()
            return result
        ctl.checkpoint()
    except Cancelled:
        progress.cancel()
        ctl.cancel()
        raise
    except Exception:
        progress.fail()
        raise
    else:
        progress.complete()
        return result


def scan_domains(domains: list[str], ctl: Control | None = None,
                 ignore: Predicate | None = None,
                 workers: int = 8,
                 on_progress: Callable[[ProgressSnapshot], None] | None = None,
                 *, file_roots: list[Path] | None = None,
                 ) -> ScanResult:
    """扫描指定域（specs §扫描器协议：配置→可清理项流）。"""
    ctl = ctl or Control()
    ignore = ignore or IgnoreRules()
    points: list[ScanPoint] = []
    dynamic_points: list[ScanPoint] = []
    setup_issues: list[ScanIssue] = []
    for d in domains:
        domain_points = DOMAINS.get(d, [])
        if file_roots is not None and d == "system":
            domain_points = [replace(p, paths=tuple(str(root) for root in file_roots))
                             if p.scanner == "downloads" else p for p in domain_points]
        if d == "trash" and len(domains) > 1:
            domain_points = [replace(p, requires_explicit_selection=True) for p in domain_points]
        dynamic_trash_points = [
            point for point in domain_points if point.category == "废纸篓"
        ]
        if d == "trash" and dynamic_trash_points:
            discovery = discover_trash_paths()
            setup_issues.extend(discovery.issues)
            dynamic_paths = tuple(str(path) for path in discovery.paths)
            assembled = [
                replace(
                    point,
                    paths=(dynamic_paths if point.category == "废纸篓" else point.paths),
                    domain=d,
                )
                for point in domain_points
            ]
        else:
            assembled = [replace(point, domain=d) for point in domain_points]
        points.extend(point for point in assembled if point.scanner is None)
        dynamic_points.extend(
            point for point in assembled if point.scanner is not None
        )
    seen_scanners: set[tuple[str, str]] = set()
    unique_dynamic: list[ScanPoint] = []
    for point in dynamic_points:
        scanner_key = (point.domain, point.scanner or "")
        if scanner_key not in seen_scanners:
            seen_scanners.add(scanner_key)
            unique_dynamic.append(point)

    guards = _scan_guard_context(ignore)

    filesystem_ids = [f"filesystem:{index}" for index in range(len(points))]
    dynamic_ids = [
        f"dynamic:{index}" for index in range(len(unique_dynamic))
    ]
    progress = WeightedProgress(
        [
            ProgressTaskSpec(
                task_id,
                point.category,
                _scan_point_weight(point),
            )
            for task_id, point in zip(filesystem_ids, points, strict=True)
        ]
        + [
            ProgressTaskSpec(task_id, point.category, 1)
            for task_id, point in zip(
                dynamic_ids, unique_dynamic, strict=True
            )
        ],
        callback=on_progress,
    )
    progress.start()
    graph_specs = [
        GraphTaskSpec(
            task_id,
            lambda point=point, task_id=task_id: ctl.run_task(_scan_point_with_progress,
                point,
                ctl,
                ignore,
                progress.task(task_id),
                guards,
            ),
        )
        for task_id, point in zip(filesystem_ids, points, strict=True)
    ]
    graph_specs.extend(
        GraphTaskSpec(
            task_id,
            lambda point=point, task_id=task_id: (
                ctl.run_task(_scan_dynamic_point_with_progress,
                    point,
                    ctl,
                    ignore,
                    progress.task(task_id),
                    guards,
                    file_roots_required=file_roots is not None,
                )
            ),
        )
        for task_id, point in zip(dynamic_ids, unique_dynamic, strict=True)
    )
    task_points = {
        task_id: point
        for task_id, point in zip(filesystem_ids, points, strict=True)
    }
    task_points.update(
        {
            task_id: point
            for task_id, point in zip(
                dynamic_ids, unique_dynamic, strict=True
            )
        }
    )
    dynamic_id_set = set(dynamic_ids)
    with ctl.delegating():
        graph_result = execute_task_graph(graph_specs, workers=workers, on_abort=ctl.cancel)
    result = ScanResult(issues=list(setup_issues))
    for outcome in graph_result.outcomes:
        point = task_points[outcome.identifier]
        if outcome.blocked_by:
            result.issues.append(
                ScanIssue(
                    code="dependency_failed",
                    message=(
                        "任务依赖失败：" + ", ".join(outcome.blocked_by)
                    ),
                    task=point.category,
                )
            )
            continue
        if outcome.error is not None:
            if isinstance(outcome.error, Cancelled):
                result.cancelled = True
                continue
            result.issues.append(
                ScanIssue(
                    code="task_failed",
                    message=(
                        f"{type(outcome.error).__name__}: {outcome.error}"
                    ),
                    task=point.category,
                )
            )
            continue
        assert outcome.value is not None
        task_result = outcome.value
        if outcome.identifier in dynamic_id_set:
            result.items.extend(
                replace(item, domain=point.domain)
                for item in task_result.items
            )
        else:
            result.items.extend(task_result.items)
            result._hardlinks.update(task_result._hardlinks)
            result._hardlink_originals.update(task_result._hardlink_originals)
        result.issues.extend(task_result.issues)
        result.diagnostics.extend(task_result.diagnostics)
        result.cancelled = result.cancelled or task_result.cancelled
    if result.cancelled:
        ctl.cancel()
        progress.cancel()
    return _deduplicate_hardlinks(result)


def _scan_point_with_progress(
    point: ScanPoint,
    ctl: Control,
    ignore: Predicate,
    progress: TaskProgress,
    guards: CleanupGuardContext,
) -> ScanResult:
    progress.start()
    try:
        result = _scan_point(
            point, ctl, ignore, progress, guards
        )
    except Cancelled:
        progress.cancel()
        ctl.cancel()
        raise
    except Exception:
        progress.fail()
        raise
    else:
        if result.cancelled:
            progress.cancel()
            ctl.cancel()
        else:
            progress.complete()
        return result


def _scan_points_with_progress(
    points: list[ScanPoint],
    ctl: Control,
    ignore: Predicate,
    workers: int,
    progress: WeightedProgress,
    task_ids: list[str],
    guards: CleanupGuardContext,
) -> ScanResult:
    result = ScanResult()
    with ctl.delegating(), ThreadPoolExecutor(max_workers=workers) as ex:
        try:
            futures = {
                ex.submit(
                    ctl.run_task,
                    _scan_point_with_progress,
                    point,
                    ctl,
                    ignore,
                    progress.task(task_id),
                    guards,
                ): point
                for point, task_id in zip(points, task_ids, strict=True)
            }
            for future, scan_point in futures.items():
                try:
                    # macOS 可能把 SIGINT 送达工作线程；有限等待让主线程
                    # 定期返回解释器处理信号，避免阻塞在无期限的锁等待中。
                    while not future.done():
                        wait((future,), timeout=0.05)
                    task_result = future.result()
                    result.extend(task_result)
                except Cancelled:
                    result.cancelled = True
                    ctl.cancel()
                    progress.cancel()
                    break
                except Exception as exc:  # noqa: BLE001 - isolate worker failures
                    result.issues.append(
                        ScanIssue(
                            code="task_failed",
                            message=f"{type(exc).__name__}: {exc}",
                            task=scan_point.category,
                        )
                    )
        except BaseException:
            ctl.cancel()
            raise
    if result.cancelled:
        progress.cancel()
    return _deduplicate_hardlinks(result)


def scan_points(
    points: list[ScanPoint],
    ctl: Control | None = None,
    ignore: Predicate | None = None,
    workers: int = 8,
    on_progress: Callable[[ProgressSnapshot], None] | None = None,
) -> ScanResult:
    """扫描显式扫描点集合，供域装配和集成测试共用。"""
    ctl = ctl or Control()
    ignore = ignore or IgnoreRules()
    task_ids = [f"filesystem:{index}" for index in range(len(points))]
    progress = WeightedProgress(
        (
            ProgressTaskSpec(
                task_id,
                point.category,
                _scan_point_weight(point),
            )
            for task_id, point in zip(task_ids, points, strict=True)
        ),
        callback=on_progress,
    )
    progress.start()
    result = _scan_points_with_progress(
        points,
        ctl,
        ignore,
        workers,
        progress,
        task_ids,
        _scan_guard_context(ignore),
    )
    return result


_DOMAIN_SPECIFICITY = {
    "system": 10,
    "project": 20,
    "developer": 30,
    "ai": 30,
    "trash": 30,
}

def _overlap_ownership_priority(item: Item) -> tuple[int, bool]:
    """同路径先按域具体度归属，同域时优先保留专用只读诊断。"""

    return (
        _DOMAIN_SPECIFICITY.get(item.domain, 0),
        bool(item.diagnostic_kind),
    )


def _merge_same_path_guards(preferred: Item, other: Item) -> Item:
    """分类归属可以替换，运行保护与已知阻断不能因入口不同丢失。"""
    actionable = preferred.actionable and other.actionable
    reasons = tuple(dict.fromkeys(
        item.action_block_reason for item in (preferred, other)
        if not item.actionable and item.action_block_reason
    ))
    updaters = [item for item in (preferred, other) if item.updater_status]
    updater_fields = ("updater_status", "installed_version", "staged_version", "updater_external_install")
    updater_values = {tuple(getattr(item, field) for field in updater_fields) for item in updaters}
    if len(updater_values) > 1:
        actionable = False
        reasons += ("同路径 updater 版本证据不一致，需重新扫描",)
    updater_metadata = (
        {field: getattr(updaters[0], field) for field in updater_fields}
        if updaters and preferred.resource_kind == "filesystem" else {}
    )
    # 具体分类可细化通用分级，但精确选择及 updater 的领域风险门必须保留。
    safety = max(
        [preferred.safety] + [item.safety for item in (preferred, other) if item.requires_explicit_selection],
        key=SAFETY_ORDER.__getitem__,
    )
    requires_explicit = preferred.requires_explicit_selection or other.requires_explicit_selection or bool(updaters)
    # 只读诊断可能没有预选状态。仅在需要逐项确认或候选失去执行资格时取消预选。
    preselected = preferred.preselected
    if requires_explicit or (preferred.actionable and not actionable):
        preselected = False
    return replace(
        preferred,
        safety="critical" if updaters else safety,
        actionable=actionable,
        action_block_reason="；".join(reasons) if reasons else preferred.action_block_reason,
        preselected=preselected,
        running_process_markers=tuple(dict.fromkeys(
            (*preferred.running_process_markers, *other.running_process_markers)
        )),
        requires_privilege=preferred.requires_privilege or other.requires_privilege,
        requires_explicit_selection=requires_explicit,
        **updater_metadata,
    )


def _is_descendant(candidate: Path, root: Path) -> bool:
    if candidate == root:
        return False
    try:
        return os.path.commonpath((str(candidate), str(root))) == str(root)
    except ValueError:
        return False


def _residual_metric(
    item: Item,
    descendants: list[Item],
    field: str,
) -> int | None:
    parent_value = getattr(item, field)
    child_values = [getattr(child, field) for child in descendants]
    if parent_value is None or any(value is None for value in child_values):
        return None
    return max(0, parent_value - sum(child_values))


def _retention_residual_updates(
    item: Item,
    descendants: list[Item],
) -> dict[str, object]:
    if item.diagnostic_kind != "retention":
        return {}
    updates: dict[str, object] = {
        field: _residual_metric(item, descendants, field)
        for field in (
            "retention_file_count", "open_handle_count", "retention_7d_bytes",
            "retention_14d_bytes", "retention_30d_bytes",
        )
    }
    updates.update(latest_mtime=None, age_days=None)
    buckets = tuple(
        updates[field]
        for field in (
            "retention_7d_bytes",
            "retention_14d_bytes",
            "retention_30d_bytes",
        )
    )
    if all(value is not None for value in buckets) and not (
        buckets[0] >= buckets[1] >= buckets[2]
    ):
        updates.update(
            retention_7d_bytes=None,
            retention_14d_bytes=None,
            retention_30d_bytes=None,
        )
    return updates


def finalize_overlapping_result(result: ScanResult) -> ScanResult:
    """把重叠扫描点分配给最具体项，避免 clean 汇总重复计数。"""
    result = _deduplicate_hardlinks(result)
    by_path: dict[Path, Item] = {}
    non_overlapping_items: list[Item] = []
    separate_diagnostics: dict[tuple[Path, str], Item] = {}
    for item in result.items:
        if item.diagnostic_kind in {"application_binaries", "application_updates", "downloads", "disk_image"}:
            separate_diagnostics[(item.path, item.diagnostic_kind)] = item
            continue
        if (
            item.path is None
            or item.resource_kind not in FILESYSTEM_RESOURCE_KINDS
        ):
            non_overlapping_items.append(item)
            continue
        current = by_path.get(item.path)
        if current is None:
            by_path[item.path] = item
        elif _overlap_ownership_priority(item) > _overlap_ownership_priority(current):
            by_path[item.path] = _merge_same_path_guards(item, current)
        else:
            by_path[item.path] = _merge_same_path_guards(current, item)

    items = [
        item
        for item in by_path.values()
        if item.resource_kind == "filesystem"
    ]
    subset_items = [
        item
        for item in by_path.values()
        if item.resource_kind == "filesystem_subset"
    ]
    # Only the nearest scanned ancestor owns a child's bytes. Subset diagnostics
    # are deliberately absent: they never subtract an entire directory tree.
    children: dict[Path, list[Item]] = {item.path: [] for item in items}
    ordered = sorted(items, key=lambda candidate: len(candidate.path.parts))
    if any(item.path.anchor == "//" for item in items):
        # Preserve the old, order-sensitive commonpath treatment of POSIX //.
        # Such paths do not form the same tree as pathlib's lexical parents.
        for item in items:
            direct = children[item.path]
            for candidate in ordered:
                if _is_descendant(candidate.path, item.path) and not any(
                    _is_descendant(candidate.path, parent.path) for parent in direct
                ):
                    direct.append(candidate)
    else:
        for child in ordered:
            for ancestor in child.path.parents:
                # commonpath does not treat the relative path "." as a root.
                if ancestor.parts and ancestor in children:
                    children[ancestor].append(child)
                    break

    finalized: list[Item] = []
    for item in items:
        direct_descendants = children[item.path]

        if not direct_descendants:
            finalized.append(item)
            continue
        residual_size = max(
            0, item.size - sum(child.size for child in direct_descendants)
        )
        residual_logical_size = max(
            0,
            (item.logical_size if item.logical_size is not None else item.size)
            - sum(
                child.logical_size
                if child.logical_size is not None
                else child.size
                for child in direct_descendants
            ),
        )
        residual_allocated_size = max(
            0,
            (
                item.allocated_size
                if item.allocated_size is not None
                else item.size
            )
            - sum(
                child.allocated_size
                if child.allocated_size is not None
                else child.size
                for child in direct_descendants
            ),
        )
        residual_cloud_file_count = max(
            0,
            item.cloud_file_count
            - sum(child.cloud_file_count for child in direct_descendants),
        )
        residual_cloud_logical_size = max(
            0,
            item.cloud_logical_size
            - sum(child.cloud_logical_size for child in direct_descendants),
        )
        if residual_size == 0 and residual_cloud_file_count == 0:
            continue
        if item.diagnostic_kind == "retention":
            note = (
                f"已扣除 {len(direct_descendants)} 个更具体子路径；"
                "当前父项仅表示剩余内容，默认不选"
            )
        else:
            suffix = (
                f"{len(direct_descendants)} 个子路径已归入更具体分类，父项默认不选"
            )
            note = f"{item.note}；{suffix}" if item.note else suffix
        residual_updates = _retention_residual_updates(
            item,
            direct_descendants,
        )
        finalized.append(
            replace(
                item,
                size=residual_size,
                logical_size=residual_logical_size,
                allocated_size=residual_allocated_size,
                cloud_file_count=residual_cloud_file_count,
                cloud_logical_size=residual_cloud_logical_size,
                actionable=False,
                action_block_reason="与更具体的清理分类重叠",
                preselected=False,
                note=note,
                **residual_updates,
            )
        )

    finalized.extend(subset_items)
    finalized.extend(separate_diagnostics.values())
    finalized.extend(non_overlapping_items)
    finalized.sort(
        key=lambda item: (
            item.domain,
            item.resource_kind,
            str(item.path) if item.path is not None else item.identifier,
        )
    )
    return ScanResult(
        items=finalized,
        issues=list(result.issues),
        cancelled=result.cancelled,
        diagnostics=list(result.diagnostics),
    )


def default_project_search_roots(home: Path | None = None) -> list[Path]:
    base = home or Path.home()
    return [base / name for name in DEFAULT_PROJECT_ROOT_NAMES]


def _matches_name(name: str, exact: tuple[str, ...], globs: tuple[str, ...]) -> bool:
    return name in exact or any(fnmatch.fnmatchcase(name, pattern) for pattern in globs)


def _is_artifact_name(name: str) -> bool:
    return _matches_name(name, PROJECT_ARTIFACT_NAMES, PROJECT_ARTIFACT_GLOBS)


def _project_artifact_name(path: Path) -> str:
    return artifact_name(path)


def _has_project_marker(names: set[str]) -> bool:
    return any(
        _matches_name(name, PROJECT_MARKER_NAMES, PROJECT_MARKER_GLOBS)
        for name in names
    )


def _directory_entries(
    directory: Path,
    result: ScanResult,
    task: str,
) -> list[os.DirEntry[str]] | None:
    try:
        directory_stat = lstat_retry(directory)
        directory_facts = FileFacts(path=directory, stat=directory_stat)
        if directory_facts.is_dataless:
            _append_dataless_issue(result.issues, directory, task)
            return None
        if stat.S_ISLNK(directory_stat.st_mode) or not stat.S_ISDIR(
            directory_stat.st_mode
        ):
            result.issues.append(
                ScanIssue(
                    code="unsafe_directory_changed",
                    message="待遍历路径已不再是普通目录，已停止遍历",
                    task=task,
                    path=directory,
                )
            )
            return None
        return list(scandir_entries(directory_facts.path))
    except OSError as exc:
        _append_issue(result.issues, exc, directory, task)
        return None


def _discover_project_roots(
    search_roots: list[Path],
    ctl: Control,
    protection: Predicate,
    result: ScanResult,
    max_depth: int,
    include_unmarked_roots: bool,
    depth_skips: set[Path],
    progress: TaskProgress | None = None,
) -> set[Path]:
    projects: set[Path] = set()

    def visit(directory: Path, depth: int, is_search_root: bool) -> None:
        ctl.checkpoint()
        if progress is not None:
            progress.advance()
        facts = _inspect_path(
            directory,
            result.issues,
            "project-discovery",
            protection,
            missing_is_issue=depth > 0,
        )
        if (
            facts is None
            or not stat.S_ISDIR(facts.stat.st_mode)
        ):
            return
        if facts.is_dataless:
            _append_dataless_issue(
                result.issues, facts.path, "project-discovery"
            )
            return
        if depth > max_depth:
            depth_skips.add(facts.path)
            return

        entries = _directory_entries(facts.path, result, "project-discovery")
        if entries is None:
            return
        names = {entry.name for entry in entries}
        if _has_project_marker(names) or (
            include_unmarked_roots
            and is_search_root
            and any(_is_artifact_name(name) or name in PROJECT_ARTIFACT_SUBDIRECTORIES
                    for name in names)
        ):
            projects.add(facts.path)

        for entry in entries:
            if progress is not None:
                progress.advance()
            if entry.name == ".git" or _project_artifact_name(Path(entry.path)):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError as exc:
                _append_issue(
                    result.issues, exc, entry.path, "project-discovery"
                )
                continue
            visit(Path(entry.path), depth + 1, False)

    for root in search_roots:
        root = normalize_path(root)
        if reason := project_scope_block_reason(root, protection, checkpoint=ctl.checkpoint):
            result.issues.append(ScanIssue(
                code="unsafe_project_search_root", message=reason,
                task="project-discovery", path=root,
            ))
            continue
        visit(root, 0, True)
    return projects


def scan_project_artifacts(
    roots: list[Path],
    ctl: Control | None = None,
    ignore: Predicate | None = None,
    max_depth: int = 6,
    *,
    include_unmarked_roots: bool = False,
    preselect_age_days: int = 7,
    activity_guard: str | None = None,
    now: float | None = None,
    on_progress: Callable[[ProgressSnapshot], None] | None = None,
) -> ScanResult:
    """按项目分组扫描可重建产物，并标记七天以上的默认预选项。"""
    if max_depth < 0:
        raise ValueError("max_depth 不能为负数")
    if preselect_age_days < 0:
        raise ValueError("preselect_age_days 不能为负数")

    ctl = ctl or Control()
    ignore = ignore or IgnoreRules()
    result = ScanResult()
    progress = WeightedProgress(
        (
            ProgressTaskSpec("project-discovery", "发现项目", 1),
            ProgressTaskSpec("project-artifacts", "扫描项目产物", 3),
        ),
        callback=on_progress,
    )
    progress.start()
    discovery_progress = progress.task("project-discovery")
    artifact_progress = progress.task("project-artifacts")
    reference_time = time.time() if now is None else now
    preselect_seconds = preselect_age_days * 24 * 60 * 60
    guards = _scan_guard_context(ignore)
    activity: ActivityIndex | None = None
    activity_issues: set[str] = set()
    depth_skips: set[Path] = set()
    scope = {"kind": "project_search_scope", "max_depth": max_depth, "depth_skipped_directories": 0}
    result.diagnostics.append(scope)
    discovery_progress.start()
    try:
        project_roots = _discover_project_roots(
            roots,
            ctl,
            ignore,
            result,
            max_depth,
            include_unmarked_roots,
            depth_skips,
            discovery_progress,
        )
    except Cancelled:
        scope["depth_skipped_directories"] = len(depth_skips)
        result.cancelled = True
        discovery_progress.cancel()
        progress.cancel()
        return result
    except Exception:
        discovery_progress.fail()
        raise
    else:
        discovery_progress.complete()

    def walk_project(project_root: Path, directory: Path, depth: int) -> None:
        nonlocal activity
        ctl.checkpoint()
        artifact_progress.advance()
        facts = _inspect_path(
            directory,
            result.issues,
            "project-artifacts",
            ignore,
            missing_is_issue=depth > 0,
        )
        if (
            facts is None
            or not stat.S_ISDIR(facts.stat.st_mode)
        ):
            return
        if facts.is_dataless:
            _append_dataless_issue(
                result.issues, facts.path, "project-artifacts"
            )
            return
        if depth > max_depth:
            depth_skips.add(facts.path)
            return

        entries = _directory_entries(facts.path, result, "project-artifacts")
        if entries is None:
            return
        for entry in entries:
            ctl.checkpoint()
            artifact_progress.advance()
            child_path = normalize_path(entry.path)
            if child_path != project_root and child_path in project_roots:
                continue
            child_facts = _inspect_path(
                child_path,
                result.issues,
                "project-artifacts",
                ignore,
                missing_is_issue=True,
            )
            if child_facts is None:
                continue
            if not stat.S_ISDIR(child_facts.stat.st_mode):
                continue
            artifact_name = _project_artifact_name(child_facts.path)
            if artifact_name:
                if artifact_name in ZIG_ARTIFACTS:
                    marker = _inspect_path(
                        child_facts.path.parent / "build.zig", result.issues,
                        "project-artifacts", ignore, missing_is_issue=False,
                    )
                    if marker is None or not stat.S_ISREG(marker.stat.st_mode) or marker.is_probable_cloud_placeholder:
                        continue
                hardlinks: dict[tuple[int, int], tuple[int, int]] = {}
                if child_facts.is_dataless:
                    measurement = _DirectoryMeasurement(
                        cloud_file_count=1,
                        latest_mtime=child_facts.stat.st_mtime,
                    )
                else:
                    measurement = _measure_dir(
                        child_facts.path,
                        ctl,
                        set(),
                        ignore,
                        result.issues,
                        "project-artifacts",
                        artifact_progress,
                        hardlinks=hardlinks,
                    )
                if measurement.size <= 0 and measurement.cloud_file_count == 0:
                    continue
                latest_mtime = max(
                    child_facts.stat.st_mtime, measurement.latest_mtime
                )
                age_seconds = max(0.0, reference_time - latest_mtime)
                age_days = int(age_seconds // (24 * 60 * 60))
                preselected = (
                    age_seconds >= preselect_seconds
                    and measurement.excluded_paths == 0
                    and measurement.cloud_file_count == 0
                )
                if measurement.excluded_paths:
                    selection_note = (
                        f"包含 {measurement.excluded_paths} 个忽略/保护路径，默认不选"
                    )
                elif measurement.cloud_file_count:
                    selection_note = (
                        f"包含 {measurement.cloud_file_count} 个云占位文件（逻辑大小 "
                        f"{human(measurement.cloud_logical_size)}），"
                        "不计入可回收容量且默认不选"
                    )
                elif preselected:
                    selection_note = f"产物及其内容至少 {preselect_age_days} 天未修改"
                    if not activity_guard:
                        selection_note += "，默认预选"
                else:
                    selection_note = f"产物或其内容最近 {preselect_age_days} 天内修改，默认不选"
                item = Item(
                    child_facts.path,
                    measurement.size,
                    f"构建产物({artifact_name})",
                    (
                        "critical"
                        if measurement.cloud_file_count
                        else "safe"
                    ),
                    f"{project_artifact_note(artifact_name)}；{selection_note}；不代表整个项目的活跃度",
                    logical_size=measurement.logical_size,
                    allocated_size=measurement.allocated_size,
                    cloud_file_count=measurement.cloud_file_count,
                    cloud_logical_size=measurement.cloud_logical_size,
                    actionable=(
                        measurement.excluded_paths == 0
                        and measurement.cloud_file_count == 0
                    ),
                    action_block_reason=(
                        "包含忽略或保护路径"
                        if measurement.excluded_paths
                        else "包含云占位文件"
                        if measurement.cloud_file_count
                        else ""
                    ),
                    identity=child_facts.identity,
                    project_root=project_root,
                    artifact_name=artifact_name,
                    _review_stamp=entry_stamp(child_facts.path, child_facts.stat) ^ measurement.descendant_stamp,
                    latest_mtime=latest_mtime,
                    age_days=age_days,
                    preselected=preselected,
                    excluded_paths=measurement.excluded_paths,
                    domain="project",
                )
                assessment = None
                if item.actionable:
                    assessment = assess_project_artifact(
                        child_facts.path, project_root, ignore, checkpoint=ctl.checkpoint,
                    )
                    if assessment.block_reason:
                        item = replace(
                            item, actionable=False, preselected=False,
                            action_block_reason=assessment.block_reason,
                            note=f"{project_artifact_note(artifact_name)}；不代表整个项目的活跃度；{assessment.block_reason}；不可执行，默认不选",
                        )
                    elif assessment.review_reason:
                        item = replace(
                            item, safety="confirm", preselected=False, requires_explicit_selection=True,
                            note=f"{assessment.review_reason}。请逐项核对，默认不选。",
                        )
                    elif assessment.markers:
                        names = "、".join(name for name, _ in assessment.markers)
                        item = replace(item, note=f"{item.note}；已核对工具标记：{names}")
                    if not assessment.complete:
                        result.issues.append(ScanIssue(
                            code="project_content_check_failed", message=assessment.block_reason,
                            task="project-artifacts", path=child_facts.path,
                        ))
                item = _apply_scan_guards(item, guards, result, ctl.checkpoint)
                if activity_guard:
                    if activity is None:
                        activity = ActivityIndex(
                            activity_guard, ignore, home=Path.home(), now=reference_time, checkpoint=ctl.checkpoint,
                        )
                    review = activity.review(project_root)
                    if assessment is not None:
                        review = replace(review, markers=assessment.markers, review_reason=assessment.review_reason)
                    item = guard_artifact(item, review)
                    for source in review.unavailable:
                        if source not in activity_issues:
                            result.issues.append(ScanIssue(
                                code="project_activity_unavailable", task="project-activity",
                                message=f"活动保护无法核实 {source}；相关产物保留原位，请核对索引与工作树。",
                            ))
                            activity_issues.add(source)
                result.items.append(item)
                if hardlinks:
                    result._hardlinks[result.items[-1]] = hardlinks
                continue
            if child_facts.is_dataless:
                continue
            if entry.name == ".git":
                continue
            walk_project(project_root, child_facts.path, depth + 1)

    artifact_progress.start()
    try:
        for project_root in sorted(project_roots, key=str):
            walk_project(project_root, project_root, 0)
    except Cancelled:
        result.cancelled = True
        artifact_progress.cancel()
        progress.cancel()
    except Exception:
        artifact_progress.fail()
        raise
    else:
        artifact_progress.complete()
    scope["depth_skipped_directories"] = len(depth_skips)
    if depth_skips:
        result.issues.append(ScanIssue(
            code="project_depth_limit", task="project-discovery",
            message=f"项目扫描深度上限 {max_depth}，有 {len(depth_skips)} 个目录分支未完整搜索。"
                    "可用 purge --max-depth N 扩大范围。",
        ))
    result.items.sort(key=lambda item: (str(item.project_root), str(item.path)))
    return _deduplicate_hardlinks(result)


def human(n: float) -> str:
    f = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if f < 1024 or unit == "TB":
            return f"{f:.1f}{unit}" if unit != "B" else f"{int(f)}B"
        f /= 1024
