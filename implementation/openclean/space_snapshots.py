"""Analyze 本机计量快照。保存只接收刚完成的分析，读取不创建目录或改写历史。"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import stat
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .analyzer import MAX_COMPARISON_ENTRIES, SpaceAnalysis, directory_identity
from .core.serialization import decode_dataclass, reject_json_constant, strict_json_pairs
from .engine import IgnoreRules
from .filesystem import filesystem_id_retry
from .knowledge_base import KnowledgeBase
from .macos import scan_symlink_anchor, symlink_component
from .models import FileFacts, normalize_path
from .space_changes import Incomparable, Reading, SpaceChanges, compare_readings, name_digest

MAX_SNAPSHOTS = 8
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_HISTORY_BYTES = 16 * 1024 * 1024
FORMAT_VERSION = 1


class SnapshotError(ValueError):
    """用户可修正的历史存取或比较问题。"""


class SnapshotSyncError(SnapshotError):
    """替换已生效，目录同步未确认。"""

    def __init__(self, snapshot: Snapshot, *, interrupted: bool):
        self.snapshot = snapshot
        self.interrupted = interrupted
        reason = "中断" if interrupted else "失败"
        super().__init__(f"快照 {snapshot.snapshot_id} 已写入，但目录同步{reason}。请先用 --list-snapshots 核对。")


def _encode(value) -> bytes:
    return json.dumps(value, default=vars, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True, allow_nan=False).encode("ascii")


def snapshot_rules(knowledge: KnowledgeBase, ignores: list[str], store: SnapshotStore) -> tuple[KnowledgeBase, str]:
    """计量不包含历史文件本身。只对生效的路径规则做摘要，不持久化规则原文。"""
    if store.root.is_relative_to(store.directory):
        raise SnapshotError("不能把快照存储目录本身作为计量范围。")
    if store.directory.is_relative_to(store.root):
        exclusion = KnowledgeBase.from_mapping({
            "schema_version": 1, "ignore": {"paths": [str(store.directory)]},
        })
        knowledge = knowledge.merge(exclusion)
    filters = [sorted({s.strip() for s in ignores if s.strip()})]
    for group in (knowledge.ignored, knowledge.protected):
        filters.extend((sorted(map(str, group.paths)), sorted(group.globs),
                        sorted(regex.pattern for regex in group.regexes)))
    return knowledge, hashlib.sha256(_encode(filters)).hexdigest()


@dataclass(frozen=True)
class Snapshot:
    snapshot_id: str
    observed_ns: int
    scope: str
    filesystem: int
    birth_ns: int
    reading: Reading

    @property
    def observed_at(self) -> str:
        return datetime.fromtimestamp(self.observed_ns / 1e9).astimezone().isoformat(timespec="seconds")

    def summary(self) -> dict:
        return {
            "snapshot_id": self.snapshot_id,
            "observed_at": self.observed_at,
            "entry_count": len(self.reading.rows),
            "allocated_bytes": sum(row.size or 0 for row in self.reading.rows.values()),
            "partial_count": sum(row.coverage in {"mount", "cloud", "partial"}
                                 for row in self.reading.rows.values()),
        }

    @classmethod
    def capture(cls, analysis: SpaceAnalysis, scope: str) -> Snapshot:
        reading = Reading.capture(analysis)
        root = analysis.root
        try:
            if symlink_component(root, anchor=scan_symlink_anchor(root)):
                raise Incomparable("目录路径包含符号链接，无法核实身份。")
            fsid = filesystem_id_retry(root)
            info = root.lstat()
        except OSError:
            raise Incomparable("无法复核目录所在卷和身份。") from None
        if not stat.S_ISDIR(info.st_mode) or directory_identity(info) != reading.root_identity:
            raise Incomparable("扫描期间目录身份变化，请重新扫描。")
        birth = int(getattr(info, "st_birthtime", 0) * 1e9)
        return cls(secrets.token_hex(6), analysis.observed_ns, scope, fsid, birth, reading)

    def compare(self, root: Path, later: Snapshot) -> SpaceChanges:
        if self.scope != later.scope:
            return SpaceChanges("忽略或保护规则不同，无法比较。")
        if self.filesystem != later.filesystem or self.birth_ns != later.birth_ns:
            return SpaceChanges("目录或所在卷已经变化，无法比较。")
        if later.observed_ns < self.observed_ns:
            return SpaceChanges("比较时间顺序相反，请检查快照顺序和系统时间。")
        result = compare_readings(root, self.reading, later.reading,
                                  (later.observed_ns - self.observed_ns) / 1e9)
        local_time = self.observed_at[:16].replace("T", " ")
        result.baseline_label = f"对比快照 {self.snapshot_id} · {local_time}"
        return result


@dataclass(frozen=True)
class Baseline:
    root: Path
    snapshot: Snapshot

    def compare(self, analysis: SpaceAnalysis) -> SpaceChanges:
        if self.root != analysis.root:
            return SpaceChanges("快照与当前目录不同，无法比较。")
        try:
            current = Snapshot.capture(analysis, self.snapshot.scope)
        except Incomparable as exc:
            return SpaceChanges(str(exc))
        return self.snapshot.compare(self.root, current)


def _validate(snapshot: Snapshot) -> None:
    reading = snapshot.reading
    rows = reading.rows
    if (not re.fullmatch(r"[0-9a-f]{12}", snapshot.snapshot_id)
            or not re.fullmatch(r"[0-9a-f]{64}", snapshot.scope)
            or not 0 < snapshot.observed_ns < 2**63 or len(reading.root_identity) != 4
            or any(not 0 <= value < 2**64 for value in reading.root_identity[1:])
            or reading.volume_free is not None and not 0 <= reading.volume_free < 2**64
            or len(rows) + len(reading.omitted) > MAX_COMPARISON_ENTRIES
            or sum(map(len, reading.links.values())) > MAX_COMPARISON_ENTRIES
            or any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in reading.omitted)):
        raise ValueError("无效快照元数据")
    for name, row in rows.items():
        if (not name or name in {".", ".."} or "/" in name or "\0" in name
                or len(name.encode("utf-8")) > 1024 or row.identity is None
                or not 0 <= row.identity.inode < 2**64 or not 0 <= row.identity.owner < 2**32
                or (row.size is None and row.coverage not in {"mount", "cloud", "partial"})
                or (row.size is not None and not 0 <= row.size < 2**64)
                or row.coverage not in {"full", "mount", "cloud", "partial", "untracked"}):
            raise ValueError("无效快照计量")
    for key, names in reading.links.items():
        if (not re.fullmatch(r"-?[0-9]+:[0-9]+", key) or not names
                or tuple(sorted(set(names))) != names or any(name not in rows for name in names)):
            raise ValueError("无效硬链接归属")


def _private(info: os.stat_result, *, directory=False) -> None:
    if info.st_uid != os.getuid():
        raise SnapshotError("快照文件或目录不属于当前用户。")
    if directory:
        if not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700:
            raise SnapshotError("快照目录必须为当前用户的 0700 目录。")
    elif (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
          or info.st_nlink != 1):
        raise SnapshotError("快照须为独立的 0600 普通文件，不接受链接。")


@contextmanager
def _locked_directory(directory: Path, *, create: bool):
    """逐组件固定目录描述符。同一把锁覆盖读取、轮换和原子替换。"""
    fd = -1
    try:
        anchor = scan_symlink_anchor(directory)
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        fd = os.open(anchor, flags)
        for part in directory.relative_to(anchor).parts:
            if create:
                try:
                    os.mkdir(part, mode=0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            try:
                child = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if create:
                    raise
                yield None
                return
            os.close(fd)
            fd = child
        _private(os.fstat(fd), directory=True)
        fcntl.flock(fd, fcntl.LOCK_EX if create else fcntl.LOCK_SH)
        yield fd
    except OSError as exc:
        raise SnapshotError(f"快照目录或文件无法访问（系统错误 {exc.errno}），请检查权限和链接。") from exc
    finally:
        if fd >= 0:
            os.close(fd)


class SnapshotProtection(IgnoreRules):
    """保留原有规则摘要，另用实际目录身份排除存储路径的大小写别名。"""

    def __init__(self, patterns: list[str], knowledge: KnowledgeBase, directory: Path):
        super().__init__(patterns, knowledge_base=knowledge)
        with _locked_directory(directory, create=False) as fd:
            self._history = os.fstat(fd) if fd is not None else None

    def predicates_ignore(self, item: FileFacts) -> bool:
        if self._history is not None and item.stat is not None and os.path.samestat(self._history, item.stat):
            return True
        return super().predicates_ignore(item)


def _replace(fd: int, name: str, raw: bytes) -> None:
    temporary = f".{secrets.token_hex(16)}.tmp"
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, "wb") as stream:
            _private(os.fstat(stream.fileno()))
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, name, src_dir_fd=fd, dst_dir_fd=fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass


class SnapshotStore:
    """一个分析根一个文件，按计量时间保留最近的快照。离线操作只使用路径字面值。"""

    def __init__(self, root: Path):
        xdg = Path(os.environ.get("XDG_STATE_HOME", ""))
        state = xdg if xdg.is_absolute() else Path.home() / ".local/state"
        self.directory = normalize_path(state / "openclean/analyze")
        self.root = normalize_path(root)
        self.key = name_digest(str(self.root))
        self.filename = self.key + ".json"

    def _read(self, fd: int | None) -> list[Snapshot]:
        if fd is None:
            return []
        try:
            info = os.stat(self.filename, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            return []
        _private(info)
        if info.st_size > MAX_HISTORY_BYTES or FileFacts(self.directory / self.filename, info).is_dataless:
            raise SnapshotError("历史文件超限或为云占位，未读取或覆盖。")
        handle = os.open(self.filename, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        with os.fdopen(handle, "rb") as stream:
            opened = os.fstat(stream.fileno())
            _private(opened)
            if not os.path.samestat(info, opened) or info.st_size != opened.st_size:
                raise SnapshotError("读取期间历史文件发生变化，未使用本次结果。")
            raw = stream.read(MAX_HISTORY_BYTES + 1)
            if len(raw) != info.st_size:
                raise SnapshotError("读取期间历史文件大小改变，未使用本次结果。")
        try:
            data = json.loads(raw.decode("utf-8"), object_pairs_hook=strict_json_pairs,
                              parse_constant=reject_json_constant)
            if not isinstance(data, dict) or set(data) != {"version", "root", "records", "checksum"}:
                raise ValueError
            checksum = data.pop("checksum")
            records = data["records"]
            if (type(data["version"]) is not int or data["version"] != FORMAT_VERSION
                    or data["root"] != self.key or not isinstance(records, list)
                    or not 1 <= len(records) <= MAX_SNAPSHOTS
                    or hashlib.sha256(_encode(data)).hexdigest() != checksum):
                raise ValueError
            result = []
            ids = set()
            for record in records:
                snapshot = decode_dataclass(Snapshot, record, require_all=True)
                _validate(snapshot)
                if (snapshot.snapshot_id in ids or len(_encode(record)) > MAX_SNAPSHOT_BYTES
                        or result and result[-1].observed_ns >= snapshot.observed_ns):
                    raise ValueError
                ids.add(snapshot.snapshot_id)
                result.append(snapshot)
            return result
        except (ValueError, TypeError, AttributeError, RecursionError, OverflowError) as exc:
            raise SnapshotError("快照历史损坏、目录不符或格式不支持，未覆盖原文件。") from exc

    def load(self) -> list[Snapshot]:
        with _locked_directory(self.directory, create=False) as fd:
            return self._read(fd)

    @staticmethod
    def resolve(records: list[Snapshot], identifier: str) -> Snapshot:
        if identifier == "latest" and records:
            return records[-1]
        for snapshot in records:
            if snapshot.snapshot_id == identifier:
                return snapshot
        raise SnapshotError("找不到该目录的快照。可用 --list-snapshots 查看，或用 --save-snapshot --yes 保存。")

    def save(self, analysis: SpaceAnalysis, scope: str) -> tuple[Snapshot | None, Snapshot]:
        if analysis.root != self.root or not analysis.complete:
            raise SnapshotError("目录不匹配或扫描不完整，未保存快照。")
        try:
            current = Snapshot.capture(analysis, scope)
            _validate(current)
        except Incomparable as exc:
            raise SnapshotError(str(exc)) from exc
        except ValueError as exc:
            raise SnapshotError("计量中含有无法保存的项目，未更新快照。") from exc
        if len(_encode(current)) > MAX_SNAPSHOT_BYTES:
            raise SnapshotError("快照超过单次容量上限，未写入。请缩小分析范围。")
        with _locked_directory(self.directory, create=True) as fd:
            records = self._read(fd)
            previous = records[-1] if records else None
            if previous and previous.observed_ns >= current.observed_ns:
                raise SnapshotError("已有时间更新的快照，请重新计量或检查系统时间。")
            if any(s.snapshot_id == current.snapshot_id for s in records):
                raise SnapshotError("快照编号冲突，请重新保存。")
            records = [*records, current][-MAX_SNAPSHOTS:]
            while records:
                data = {"version": FORMAT_VERSION, "root": self.key, "records": records}
                raw = _encode({**data, "checksum": hashlib.sha256(_encode(data)).hexdigest()})
                if len(raw) <= MAX_HISTORY_BYTES:
                    replaced = False
                    try:
                        _replace(fd, self.filename, raw)
                        replaced = True
                        os.fsync(fd)
                    except (KeyboardInterrupt, OSError) as exc:
                        if not replaced:
                            # 信号可能在替换已生效、调用尚未返回时到达，仍在锁内核对本次编号。
                            visible = self._read(fd)
                            if not visible or visible[-1].snapshot_id != current.snapshot_id:
                                raise
                        raise SnapshotSyncError(current, interrupted=isinstance(exc, KeyboardInterrupt)) from exc
                    return previous, current
                records.pop(0)
            raise SnapshotError("历史容量不足，未保存快照。")
