"""可选的项目活动保护。只用正面证据增加限制，不给项目贴上“闲置”标签。"""
from __future__ import annotations

import json
import os
import sqlite3
import stat
import time
import unicodedata
from bisect import bisect_left
from collections.abc import Callable
from contextlib import closing
from dataclasses import replace
from pathlib import Path

from .core.serialization import strict_json_pairs
from .filesystem import entry_stamp, scandir_entries
from .macos import scan_symlink_anchor
from .models import FileIdentity, Item, ProjectActivity, normalize_path
from .path_inspection import InspectionError, PathInspection
from .predicates import Predicate
from .scanpoints import project_artifact_note

ACTIVITY_MODES = {"codex": ("codex",), "claude": ("claude",), "both": ("codex", "claude")}
RECENT_DAYS = 30
MAX_THREADS = 50_000
MAX_REGISTRATIONS = 128
MAX_METADATA = 64 * 1024
MAX_DIRECTORY_BYTES = 8 * 1024 * 1024
RECOVERY_NOTE = "项目产物移入同卷废纸篓，立即释放的文件数据为 0 B。清空后的净增量未知。清空前可核对回执取回原件，重新生成不等于还原。"
ISSUE_NOTES = {
    "pending_journal": "索引有未合并日志，请稍后重试，不要删除日志",
    "missing": "未找到支持的活动索引",
    "custom_root": "不支持自定义配置根",
    "unsupported_format": "活动索引格式不受支持",
    "unverified_metadata": "活动索引不可读、超限或已变化",
    "unverified_worktree": "工作树路径或身份无法核实",
}


class _SourceError(InspectionError):
    """只传播固定原因码，避免把索引内容和原始路径带到回执。"""


def _regular(path: Path, inspection: PathInspection):
    info = inspection.checked_path(path).stat
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid():
        raise InspectionError("活动索引不是当前用户的独立普通文件")
    return info


def _cwd(value: object) -> Path:
    if not isinstance(value, str) or not value.startswith("/") or "\0" in value or len(value) > 4096:
        raise ValueError("活动目录格式无效")
    path = Path(value)
    if path.anchor != "/" or ".." in path.parts:
        raise ValueError("活动目录含不确定的路径组件")
    return path


def _codex(home: Path, inspection: PathInspection, now: float) -> tuple[FileIdentity, set[Path]]:
    root = home / ".codex"
    if os.environ.get("CODEX_HOME") and Path(os.environ["CODEX_HOME"]) != root:
        raise _SourceError("custom_root")
    db = root / "state_5.sqlite"

    def snapshot() -> os.stat_result:
        info = _regular(db, inspection)
        # immutable 不合并 WAL。忽略未落盘更新可能漏掉刚开始的工作。
        for suffix in ("-wal", "-journal"):
            try:
                pending = _regular(Path(str(db) + suffix), inspection)
            except FileNotFoundError:
                continue
            if pending.st_size:
                raise _SourceError("pending_journal")
        return info

    before = snapshot()
    paths: set[Path] = set()
    remaining = MAX_DIRECTORY_BYTES
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=0.2)) as conn:
        conn.execute("PRAGMA trusted_schema=OFF")
        conn.execute("PRAGMA query_only=ON")
        conn.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 8 * 1024 * 1024)
        conn.set_progress_handler(lambda: int(time.monotonic() >= inspection.deadline), 1000)
        # 不允许以视图或其它表替代受支持的字段，更不查询标题、首条消息和会话文件。
        table = conn.execute("PRAGMA main.table_list('threads')").fetchone()
        if not table or table[:3] != ("main", "threads", "table"):
            raise _SourceError("unsupported_format")
        columns = {row[1] for row in conn.execute("PRAGMA main.table_xinfo(threads)") if row[6] == 0}
        updated = [name for name in ("updated_at", "updated_at_ms", "recency_at_ms") if name in columns]
        if not updated or "cwd" not in columns:
            raise _SourceError("unsupported_format")

        def authorize(action, table, column, database, source):
            if action == sqlite3.SQLITE_SELECT and source is None:
                return sqlite3.SQLITE_OK
            if (action == sqlite3.SQLITE_READ and table == "threads" and database == "main"
                    and column in ("cwd", *updated) and source is None):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        conn.set_authorizer(authorize)
        rows = conn.execute(f"SELECT cwd, {', '.join(updated)} FROM main.threads LIMIT ?", (MAX_THREADS + 1,))
        for count, (cwd, *timestamps) in enumerate(rows, 1):
            inspection.tick()
            path = _cwd(cwd)
            remaining -= len(os.fsencode(path))
            if count > MAX_THREADS or remaining < 0:
                raise InspectionError("活动索引超出预算")
            seconds = []
            for name, value in zip(updated, timestamps):
                if value is None:
                    continue
                if type(value) is not int or value < 0:
                    raise ValueError("活动时间无效")
                seconds.append(value / 1000 if name.endswith("_ms") else value)
            if not seconds or max(seconds) <= 0:
                raise ValueError("缺少活动时间")
            if max(seconds) >= now - RECENT_DAYS * 86400:
                paths.add(path)
    if entry_stamp(db, before) != entry_stamp(db, snapshot()):
        raise InspectionError("活动索引已变化")
    return FileIdentity.from_stat(before), paths


def _claude(home: Path, inspection: PathInspection) -> tuple[FileIdentity, set[Path]]:
    root = home / ".claude"
    if os.environ.get("CLAUDE_CONFIG_DIR") and Path(os.environ["CLAUDE_CONFIG_DIR"]) != root:
        raise _SourceError("custom_root")
    registry = root / "sessions"
    before = inspection.checked_path(registry).stat
    if not stat.S_ISDIR(before.st_mode) or before.st_uid != os.getuid():
        raise InspectionError("会话登记目录无效")
    paths: set[Path] = set()
    for count, entry in enumerate(scandir_entries(registry), 1):
        inspection.tick()
        if count > MAX_REGISTRATIONS:
            raise InspectionError("会话登记目录超出预算")
        path = Path(entry.path)
        if path.suffix != ".json":
            continue
        if not path.stem.isascii() or not path.stem.isdecimal():
            raise _SourceError("unsupported_format")
        info = _regular(path, inspection)
        value = json.loads(inspection.read_metadata(path, MAX_METADATA), object_pairs_hook=strict_json_pairs)
        if not isinstance(value, dict) or entry_stamp(path, info) != entry_stamp(path, _regular(path, inspection)):
            raise InspectionError("会话登记无效或已变化")
        paths.add(_cwd(value.get("cwd")))
    if entry_stamp(registry, before) != entry_stamp(registry, inspection.checked_path(registry).stat):
        raise InspectionError("会话登记目录已变化")
    return FileIdentity.from_stat(before), paths


def _worktree(project: Path, inspection: PathInspection) -> tuple[Path, FileIdentity]:
    anchor = scan_symlink_anchor(project)
    original = inspection.checked_path(project)
    for directory in (project, *project.parents):
        if not directory.is_relative_to(anchor):
            break
        current = inspection.checked_path(directory)
        if current.stat.st_dev != original.stat.st_dev:
            break
        try:
            marker = inspection.probe(directory / ".git")
        except FileNotFoundError:
            continue
        if not (stat.S_ISDIR(marker.stat.st_mode) or stat.S_ISREG(marker.stat.st_mode)):
            raise InspectionError("工作树标记不可信")
        return directory, current.identity
    return project, original.identity


def _fold(path: Path) -> str:
    return unicodedata.normalize("NFD", str(path)).casefold()


def _belongs(cwd: Path, root: Path, identity: FileIdentity, inspection: PathInspection) -> bool:
    # 记录中的路径不是新的扫描根。只核实候选范围内的路径，不探测其它项目或离线卷。
    depth = len(root.parts)
    prefix = Path(*cwd.parts[:depth])
    if inspection.checked_path(prefix).identity != identity:
        return False
    if cwd == prefix:
        return True
    directory = inspection.checked_path(cwd)
    if not stat.S_ISDIR(directory.stat.st_mode) or directory.stat.st_dev != identity.device:
        raise InspectionError("活动目录不可确认")
    for parent in (cwd, *cwd.parents):
        if parent == prefix:
            break
        try:
            marker = inspection.probe(parent / ".git")
        except FileNotFoundError:
            continue
        if not (stat.S_ISREG(marker.stat.st_mode) or stat.S_ISDIR(marker.stat.st_mode)):
            raise InspectionError("活动工作树标记不可信")
        return False  # 同一个仓库的内部 linked worktree 仍是独立工作树。
    return True


class ActivityIndex:
    """在一次扫描或一次批量预检内复用；每次执行复核都重新构建。"""

    def __init__(self, mode: str, protection: Predicate, *, home: Path, now: float,
                 checkpoint: Callable[[], None] = lambda: None):
        self.mode = mode
        self.protection = protection
        self.checkpoint = checkpoint
        self.paths: dict[str, list[tuple[str, Path]]] = {}
        self.issues: dict[str, str] = {}
        self.indexes: list[FileIdentity] = []
        self.reviews: dict[Path, ProjectActivity] = {}
        for source in ACTIVITY_MODES[mode]:
            inspection = PathInspection(protection, checkpoint=checkpoint)
            try:
                identity, paths = (_codex(home, inspection, now) if source == "codex"
                                   else _claude(home, inspection))
                self.indexes.append(identity)
                self.paths[source] = sorted((_fold(path).rstrip("/") + "/", path) for path in paths)
            except _SourceError as exc:
                self.issues[source] = str(exc)
            except FileNotFoundError:
                self.issues[source] = "missing"
            except (OSError, ValueError, RecursionError, sqlite3.Error):
                self.issues[source] = "unverified_metadata"

    @property
    def unavailable(self) -> list[str]:
        return list(self.issues)

    def review(self, project: Path) -> ProjectActivity:
        project = normalize_path(project)
        if project in self.reviews:
            return self.reviews[project]
        inspection = PathInspection(self.protection, checkpoint=self.checkpoint)
        identity = None
        matches, issues = [], dict(self.issues)
        try:
            root, identity = _worktree(project, inspection)
            prefix = _fold(root).rstrip("/") + "/"
            for source, paths in self.paths.items():
                start = bisect_left(paths, (prefix,))
                for index in range(start, len(paths)):
                    key, cwd = paths[index]
                    if not key.startswith(prefix):
                        break
                    inspection.tick()
                    try:
                        belongs = _belongs(cwd, root, identity, inspection)
                    except (OSError, ValueError):
                        issues["worktree"] = "unverified_worktree"
                        continue
                    if belongs:
                        matches.append(source)
                        break
        except (OSError, ValueError):
            issues["worktree"] = "unverified_worktree"
        review = ProjectActivity(self.mode, identity, tuple(self.indexes), tuple(matches), tuple(issues.items()))
        self.reviews[project] = review
        return review


def guard_artifact(item: Item, review: ProjectActivity) -> Item:
    reasons = []
    if "codex" in review.matches:
        reasons.append(f"近 {RECENT_DAYS} 天内有 Codex 工作树活动记录")
    if "claude" in review.matches:
        reasons.append("存在 Claude Code 工作树会话登记（不代表进程仍在运行）")
    reasons.extend(f"{source}：{ISSUE_NOTES[reason]}" for source, reason in review.issues)
    block = "；".join(filter(None, (item.action_block_reason, *reasons)))
    limited = item.actionable and not block
    message = "；".join(reasons) or "未发现匹配记录，不代表闲置"
    message += "，需逐项确认" if limited else "，保留原位"
    return replace(
        item, _project_activity=review, preselected=False,
        actionable=limited, action_block_reason=block,
        safety="confirm" if limited and item.safety == "safe" else item.safety,
        requires_explicit_selection=item.requires_explicit_selection or limited,
        note=f"{item.note}；{message}",
    )


def project_plan(item: Item) -> dict[str, object]:
    review = item._project_activity
    return {
        "activity_guard": review.mode if review else None,
        "activity": review.status if review else "not_checked",
        "matched_sources": list(review.matches) if review else [],
        "unavailable_sources": list(review.unavailable) if review else [],
        "unavailable_reasons": dict(review.issues) if review else {},
        "decision": "blocked" if not item.actionable else (
            "individual_review" if item.requires_explicit_selection else "eligible"
        ),
        "action_if_authorized": "move_to_same_volume_trash" if item.actionable else None,
        "estimated_immediate_release_bytes": 0,
        "estimated_after_empty_bytes": None,
        "original_recovery": "restore_from_trash_before_emptying" if item.actionable else "keep_in_place",
        "rebuild_guidance": project_artifact_note(item.artifact_name),
    }
