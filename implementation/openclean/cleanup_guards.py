"""扫描与执行共用的应用归属和 updater 范围判定。"""
from __future__ import annotations

import stat
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from . import homebrew
from .application_ownership import (
    APPLICATION_PATH_RULES,
    DARWIN_CACHE_PROCESS_MARKERS,
    ApplicationResolver,
)
from .caskroom import CaskScanCache, CaskVersionState, assess_cask_path, caskroom_roots
from .codex_artifacts import CodexArtifactContext, PROCESS_MARKERS as CODEX_PROCESS_MARKERS, transient_relation
from .filesystem import lstat_retry, scandir_entries
from .macos import filesystem_name_matches, filesystem_relative_parts, scan_symlink_anchor, trash_move_volume_block_reason
from .models import FileFacts, ProjectActivity, normalize_path
from .project_activity import ActivityIndex
from .predicates import Predicate, ProtectionGate
from .processes import (OpenFileDetectionError, OpenFileSnapshot, ProcessDetectionError,
                        ProcessSnapshot, capture_open_file_snapshot)
from .scanpoints import DOMAINS
from .updater import UPDATER_RULES, UpdaterAssessment, assess_updater_candidate


class GuardInspectionError(OSError):
    pass


@dataclass(frozen=True)
class UpdaterScope:
    root: Path
    # None 表示已知 updater 根当前没有暂存对象，不表示该范围无需实时检查。
    assessment: UpdaterAssessment | None


@dataclass(frozen=True)
class CleanupGuards:
    process_markers: tuple[str, ...] = ()
    updater_scopes: tuple[UpdaterScope, ...] = ()
    block_reason: str = ""
    note: str = ""
    process_error: str = ""
    resource_in_use: bool = False
    inspection_error: str = ""

    @property
    def updater(self) -> UpdaterAssessment | None:
        return next((scope.assessment for scope in self.updater_scopes
                     if scope.assessment is not None), None)


class CleanupGuardContext:
    """一次扫描/预检共享有界归属查询和按需进程快照；实时复核使用新实例。"""

    def __init__(
        self,
        protection: Predicate,
        capture_processes: Callable[[], ProcessSnapshot],
        *,
        home: Path | None = None,
        application_resolver: ApplicationResolver | None = None,
        cask_scan_cache: CaskScanCache | None = None,
        capture_open_files: Callable[[], OpenFileSnapshot] | None = None,
    ) -> None:
        self.home = normalize_path(home or Path.home())
        self.protection = protection
        self.resolver = application_resolver or ApplicationResolver(home=self.home)
        self.capture_processes = capture_processes
        self.cask_scan_cache = cask_scan_cache
        self._process_lock = threading.Lock()
        self._process_checked = False
        self._snapshot: ProcessSnapshot | None = None
        self._process_error = ""
        self._static_roots = tuple(self._build_registered_roots())
        self.capture_open_files = capture_open_files or capture_open_file_snapshot
        self._codex_context: CodexArtifactContext | None = None
        self._codex_lock = threading.Lock()
        self._volume_move_reasons: dict[int, str] = {}
        self._volume_lock = threading.Lock()
        self._project_indexes: dict[str, ActivityIndex] = {}

    def project_activity(self, mode: str, project: Path) -> ProjectActivity:
        if mode not in self._project_indexes:
            self._project_indexes[mode] = ActivityIndex(
                mode, self.protection, home=self.home, now=time.time(),
            )
        return self._project_indexes[mode].review(project)

    def move_block_reason(self, path: Path, device: int) -> str:
        with self._volume_lock:
            if device not in self._volume_move_reasons:
                try:
                    self._volume_move_reasons[device] = trash_move_volume_block_reason(path)
                except OSError as exc:
                    return f"无法核实卷的废纸篓移动能力：{exc.strerror}"
            return self._volume_move_reasons[device]

    def _probe(self, path: Path) -> FileFacts | None:
        anchor = scan_symlink_anchor(path, home=self.home)
        current = anchor
        parts = ("", *path.relative_to(anchor).parts)
        for index, part in enumerate(parts):
            if part:
                current /= part
            if isinstance(self.protection, ProtectionGate) and self.protection.knowledge_base_ignores(current):
                raise GuardInspectionError("应用保护范围命中忽略或保护规则")
            try:
                facts = FileFacts(current, lstat_retry(current))
            except FileNotFoundError:
                return None
            if (stat.S_ISLNK(facts.stat.st_mode) or facts.is_probable_cloud_placeholder
                    or self.protection.should_ignore(facts)):
                raise GuardInspectionError("应用保护范围包含链接、云占位或忽略/保护路径")
            if index < len(parts) - 1 and not stat.S_ISDIR(facts.stat.st_mode):
                return None
        return facts

    def _overlaps(self, path: Path, root: Path) -> bool:
        # 按路径组件比较，避免逐候选反复解析；父容器仍实时探测已知子项。
        parts, root_parts = path.parts, root.parts
        if parts[:len(root_parts)] == root_parts:
            return True
        return root_parts[:len(parts)] == parts and self._probe(root) is not None

    def _homebrew_scope(self, path: Path, root: Path) -> tuple[Path, tuple[Path, ...]] | None:
        relative = filesystem_relative_parts(path, root, probe=self._probe)
        if relative is not None:
            start = len(root.parts)
            descendants = tuple(Path(*path.parts[:end]) for end in range(start + 1, len(path.parts) + 1))
            return path, descendants
        if (filesystem_relative_parts(root, path, probe=self._probe) is not None
                and self._probe(root) is not None):
            return root, ()
        return None

    def _caskroom_state(
        self, path: Path, checkpoint: Callable[[], None],
    ) -> CaskVersionState | None:
        for root in caskroom_roots():
            relative = filesystem_relative_parts(path, root, probe=self._probe)
            if relative is None:
                if (filesystem_relative_parts(root, path, probe=self._probe) is None
                        or self._probe(root) is None):
                    continue
                relative = ()
            if not relative:
                return CaskVersionState(
                    "", "", "", "version_unknown",
                    "选择范围包含 Caskroom 安装根，不支持整体清理；请精确选择已核实的旧版本",
                )
            token = relative[0]
            if len(relative) == 1:
                # token 根本身聚合全部版本与安装证据，清理等于卸载 cask。
                return CaskVersionState(
                    token, "", "", "version_unknown",
                    "Caskroom token 根包含全部版本和安装证据，不支持整体清理",
                )
            directory_version = relative[1]
            if directory_version.startswith("."):
                # `.metadata` 等安装证据目录不是清理对象。
                return CaskVersionState(
                    token, "", directory_version, "version_unknown",
                    "Caskroom 安装证据目录不是清理对象",
                )
            return assess_cask_path(
                root / token / directory_version, self.protection, checkpoint=checkpoint,
                scan_cache=self.cask_scan_cache,
            )
        return None

    def _build_registered_roots(self) -> Iterator[tuple[Path, tuple[str, ...]]]:
        for rule in APPLICATION_PATH_RULES:
            yield self.home / rule.relative_path, rule.process_markers
        for points in DOMAINS.values():
            for point in points:
                if point.scanner or not point.running_process_markers:
                    continue
                for raw in point.paths:
                    root = self.home / raw[2:] if raw.startswith("~/") else normalize_path(raw)
                    yield root, point.running_process_markers

    def _registered_roots(self, darwin_cache_root: Path | None) -> Iterator[tuple[Path, tuple[str, ...]]]:
        # 只复用静态路径；_overlaps / _probe 仍读取当前文件状态。
        yield from self._static_roots
        if darwin_cache_root is not None:
            for name, markers in DARWIN_CACHE_PROCESS_MARKERS.items():
                yield darwin_cache_root / name, markers

    def _dynamic_roots(self, path: Path, darwin_cache_root: Path | None) -> Iterator[Path]:
        cache_roots = [self.home / "Library/Caches"]
        if darwin_cache_root is not None:
            cache_roots.append(darwin_cache_root)
        for root in dict.fromkeys(cache_roots):
            if path != root and path.is_relative_to(root):
                yield root / path.relative_to(root).parts[0]
            elif root.is_relative_to(path):
                facts = self._probe(root)
                if facts is None or not stat.S_ISDIR(facts.stat.st_mode):
                    continue
                # 仅枚举公开 cache 根的一级名称，不遍历 HOME 或缓存内容。
                yield from sorted(Path(entry.path) for entry in scandir_entries(root))

    def _processes(self) -> tuple[ProcessSnapshot | None, str]:
        with self._process_lock:
            if not self._process_checked:
                try:
                    self._snapshot = self.capture_processes()
                except ProcessDetectionError as exc:
                    self._process_error = str(exc) or "无法获取进程快照"
                self._process_checked = True
            return self._snapshot, self._process_error

    def assess(
        self,
        path: Path,
        *,
        process_markers: tuple[str, ...] = (),
        darwin_cache_root: Path | None = None,
        checkpoint: Callable[[], None] = lambda: None,
        codex_scope: bool = False,
    ) -> CleanupGuards:
        path = normalize_path(path)
        markers = list(process_markers)
        notes: list[str] = []
        scopes: list[UpdaterScope] = []
        reason = ""
        brew_scope = False
        inspection_error = ""
        try:
            if self._probe(path) is None:
                raise GuardInspectionError("应用保护范围已不存在，需重新扫描")
            relation = transient_relation(path, self.home, self._probe)
            if relation:
                if relation == "container" or not codex_scope:
                    return CleanupGuards(block_reason="Codex 临时范围须通过 clean ai 精确选择已验证的子目录")
                snapshot, error = self._processes()
                with self._codex_lock:
                    if self._codex_context is None:
                        try:
                            handles = self.capture_open_files()
                        except OpenFileDetectionError:
                            handles = None
                        self._codex_context = CodexArtifactContext(
                            self.home, self.protection, process_snapshot=snapshot, open_files=handles,
                        )
                    _, block, note = self._codex_context.assess(path, relation)
                return CleanupGuards(
                    process_markers=CODEX_PROCESS_MARKERS, block_reason=block, note=note,
                    process_error=error,
                    resource_in_use=snapshot is not None and snapshot.any_running(CODEX_PROCESS_MARKERS),
                )
            for root in homebrew.lock_roots():
                if self._homebrew_scope(path, root) is not None:
                    reason = "选择范围包含 Homebrew 锁目录，不支持清理"
            for root in homebrew.cache_roots(self.home, probe=self._probe):
                scope = self._homebrew_scope(path, root)
                if scope is None:
                    continue
                brew_scope = True
                markers.extend(homebrew.HOMEBREW_PROCESS_MARKERS)
                target, descendants = scope
                if any(filesystem_name_matches(
                    child, homebrew.HOMEBREW_ACTIVITY_PATTERNS, probe=self._probe,
                ) for child in descendants):
                    reason = reason or "选择范围位于 Homebrew 在途下载或锁内部，不支持清理"
                reason = reason or homebrew.cache_block_reason(target, self.protection, checkpoint)
            # 兼容旧候选的两项标记；环境变化不能丢失已建立的 Homebrew 归属。
            if {"brew", "brew.rb"}.issubset(process_markers):
                brew_scope = True
                reason = reason or homebrew.cache_block_reason(path, self.protection, checkpoint)
            roots = tuple(self._registered_roots(darwin_cache_root))
            for root, owned_markers in roots:
                if self._overlaps(path, root):
                    markers.extend(owned_markers)
            for root in self._dynamic_roots(path, darwin_cache_root):
                if any(root.is_relative_to(known) for known, _ in roots):
                    continue
                if self._probe(root) is None:
                    continue
                resolution = self.resolver.resolve(root, darwin_cache_root=darwin_cache_root)
                markers.extend(resolution.process_markers)
                if resolution.note:
                    notes.append(resolution.note)
            for rule in UPDATER_RULES:
                root = self.home / rule.relative_root
                if not self._overlaps(path, root):
                    continue
                updater = assess_updater_candidate(root, home=self.home, path_probe=self._probe)
                scopes.append(UpdaterScope(root, updater))
                if updater is None:
                    continue
                notes.append(updater.note)
                if path != root:
                    reason = "选择范围覆盖 updater 暂存区，需重新扫描并精确审阅 updater 根目录"
                elif updater.blocks_cleanup:
                    reason = updater.block_reason
            cask_state = self._caskroom_state(path, checkpoint)
            if cask_state is not None:
                brew_scope = True
                markers.extend(homebrew.HOMEBREW_PROCESS_MARKERS)
                scopes.append(UpdaterScope(path, UpdaterAssessment(
                    cask_state.status,
                    "homebrew.cask",
                    staged_version=cask_state.directory_version,
                    installed_version=cask_state.receipt_version,
                )))
                notes.append(cask_state.note)
                if cask_state.status != "older_version_residue":
                    reason = reason or cask_state.block_reason or cask_state.note
                elif cask_state.blocks_cleanup:
                    reason = reason or cask_state.block_reason
                else:
                    # 任意入口（含 Analyze）选中 Caskroom 内对象时都必须复核句柄。
                    try:
                        handles = (self.cask_scan_cache.open_files(checkpoint)
                                   if self.cask_scan_cache is not None else
                                   capture_open_file_snapshot())
                    except OpenFileDetectionError as exc:
                        reason = reason or f"无法复核 Caskroom 打开句柄：{exc}"
                    else:
                        if handles.count_under(path):
                            reason = reason or "Caskroom 内目标存在打开句柄，拒绝清理"
        except OSError as exc:
            reason = f"无法完成应用保护范围复核：{exc}"
            inspection_error = reason
        markers = tuple(dict.fromkeys(markers))
        process_error = ""
        running = False
        if markers:
            snapshot, process_error = self._processes()
            other_markers = tuple(m for m in markers if m not in homebrew.HOMEBREW_PROCESS_MARKERS)
            running = snapshot is not None and (
                snapshot.any_running(other_markers) or (brew_scope and homebrew.running(snapshot))
            )
            if snapshot is None:
                reason = reason or "无法确认相关应用是否正在运行"
            elif running:
                reason = reason or "相关应用正在运行"
        return CleanupGuards(markers, tuple(scopes), reason,
                             "；".join(dict.fromkeys(notes)), process_error, running, inspection_error)
