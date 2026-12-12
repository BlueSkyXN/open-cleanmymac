"""运行中进程的只读快照，用于避免清理正在使用的工具缓存。"""
from __future__ import annotations

import os
import re
import stat
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PROCESS_TIMEOUT = 5.0
DEFAULT_OPEN_FILE_TIMEOUT = 10.0
_DARWIN_VAR_FOLDERS = ("/var/folders", "/private/var/folders")


class ProcessDetectionError(RuntimeError):
    pass


class OpenFileDetectionError(RuntimeError):
    pass


def _alternate_var_folders_path(path: str) -> str | None:
    """仅在两个 Darwin 系统路径指向同一个目录时换用其别名。"""
    short, long = _DARWIN_VAR_FOLDERS
    folded = path.casefold()
    for prefix, alternate in ((short, long), (long, short)):
        if folded != prefix.casefold() and not folded.startswith(prefix.casefold() + os.sep):
            continue
        try:
            current = os.lstat(path[:len(prefix)])
            other = os.lstat(alternate)
        except OSError:
            return None
        if stat.S_ISDIR(current.st_mode) and os.path.samestat(current, other):
            return alternate + path[len(prefix):]
        return None
    return None


_REVIEW_COMMAND = re.compile(
    r"^(?:(?:\S*/)?(?:ba|z|da)?sh\s+-[a-z]*c\s+['\"]?(?:exec\s+)?)?"
    r"(?:(?:\S*/)?python[\d.]*\s+(?:-[beiosu]+\s+)*(?:-m\s+)?)?"
    r"(?:\S*/)?openclean(?:\.cli|_cli\.py)?\s+(?:scan|clean|purge|analyze|large|inspect|show)(?=\s|$)"
)


@dataclass(frozen=True)
class ProcessSnapshot:
    commands: tuple[str, ...]

    def matching_commands(self, markers: Iterable[str]) -> tuple[str, ...]:
        normalized = tuple(
            marker.strip().casefold() for marker in markers if marker.strip()
        )
        if not normalized:
            return ()
        matches = []
        for command in self.commands:
            folded = command.casefold()
            if not any(marker in folded for marker in normalized):
                continue
            # 上级 shell 和其它审阅进程的目标参数不是运行证据。保留浏览器
            # --user-data-dir、解释器脚本路径和无法可靠解析的启动命令。
            review = _REVIEW_COMMAND.match(folded)
            if (review and not any(marker in review[0] for marker in normalized)
                    and not any(c in folded for c in ";&|\n$`<>()")
                    and "--user-data-dir" not in folded):
                continue
            if folded.split(maxsplit=1)[0] in {"/bin/ls", "/bin/cat", "/usr/bin/grep", "/usr/bin/stat"}:
                continue
            matches.append(command)
        return tuple(matches)

    def any_running(self, markers: Iterable[str]) -> bool:
        return bool(self.matching_commands(markers))


@dataclass(frozen=True)
class OpenFileSnapshot:
    """`lsof` 报告的打开路径快照；不读取文件内容或进程环境。"""

    paths: tuple[str, ...]

    def count_under(self, root: str | os.PathLike[str]) -> int:
        normalized = os.path.abspath(os.fspath(root))
        alternate = _alternate_var_folders_path(normalized)
        return sum(
            self._matches(candidate, normalized)
            or (alternate is not None and self._matches(candidate, alternate))
            for candidate in self.paths
        )

    @staticmethod
    def _matches(candidate: str, normalized: str) -> bool:
        if candidate == normalized or candidate.startswith(
            normalized.rstrip(os.sep) + os.sep
        ):
            return True
        # 大小写不敏感文件系统上 lsof 与候选可能使用不同大小写拼写；
        # 组件折叠相同后，还须逐个差异组件核对是否同一文件系统对象。
        candidate_parts = os.path.abspath(candidate).split(os.sep)
        root_parts = normalized.rstrip(os.sep).split(os.sep)
        if (len(candidate_parts) < len(root_parts)
                or any(a.casefold() != b.casefold()
                       for a, b in zip(candidate_parts, root_parts))):
            return False
        for index, (actual, expected) in enumerate(zip(candidate_parts, root_parts)):
            if actual == expected:
                continue
            try:
                left = os.lstat(os.sep.join(candidate_parts[:index + 1]))
                right = os.lstat(os.sep.join(root_parts[:index + 1]))
            except OSError:
                return False
            if (left.st_dev, left.st_ino) != (right.st_dev, right.st_ino):
                return False
        return True

    def count_sqlite_family(self, database: str | os.PathLike[str]) -> int:
        normalized = os.path.abspath(os.fspath(database))
        family = {
            normalized,
            f"{normalized}-journal",
            f"{normalized}-shm",
            f"{normalized}-wal",
        }
        return sum(candidate in family for candidate in self.paths)


@dataclass(frozen=True)
class DeletedOpenFile:
    """一个已 unlink、但仍被至少一个进程持有的文件事实。"""

    device: int
    inode: int
    logical_size: int
    handle_count: int
    commands: tuple[str, ...]
    paths: tuple[str, ...] = field(default=(), repr=False)


@dataclass(frozen=True)
class DeletedOpenFileSnapshot:
    """按 device/inode 去重后的 deleted-open 文件快照。"""

    files: tuple[DeletedOpenFile, ...]


@dataclass
class _DeletedOpenAggregate:
    logical_size: int = 0
    handle_count: int = 0
    commands: set[str] = field(default_factory=set)
    paths: set[str] = field(default_factory=set)


def _lsof_integer(value: str) -> int | None:
    try:
        return int(value, 0)
    except ValueError:
        try:
            return int(value, 10)
        except ValueError:
            return None


def parse_deleted_open_files(output: str) -> DeletedOpenFileSnapshot:
    """解析 ``lsof +L1`` 字段输出，路径仅供内存中的保护规则判定。"""

    aggregates: dict[tuple[int, int], _DeletedOpenAggregate] = {}
    command = ""
    in_file_record = False
    device: int | None = None
    inode: int | None = None
    logical_size: int | None = None
    paths: set[str] = set()

    def invalid_output(reason: str) -> OpenFileDetectionError:
        return OpenFileDetectionError(
            f"无法解析 lsof +L1 字段输出：{reason}"
        )

    def flush_file() -> None:
        if not in_file_record:
            return
        if device is None or inode is None or logical_size is None:
            raise invalid_output("文件记录缺少 device、inode 或 size")
        key = (device, inode)
        aggregate = aggregates.get(key)
        if aggregate is None:
            aggregate = aggregates[key] = _DeletedOpenAggregate()
        aggregate.logical_size = max(aggregate.logical_size, logical_size)
        aggregate.handle_count += 1
        if command:
            aggregate.commands.add(command)
        aggregate.paths.update(paths)

    for raw_line in output.splitlines():
        if not raw_line:
            continue
        field, value = raw_line[0], raw_line[1:]
        if field == "p":
            flush_file()
            in_file_record = False
            device = inode = None
            logical_size = None
            paths.clear()
            command = ""
        elif field == "c":
            command = " ".join(value.split())[:128]
        elif field == "f":
            flush_file()
            in_file_record = True
            device = inode = None
            logical_size = None
            paths.clear()
        elif field == "D":
            if not in_file_record:
                raise invalid_output("device 字段不在文件记录内")
            device = _lsof_integer(value)
            if device is None or device < 0:
                raise invalid_output("device 字段无效")
        elif field == "i":
            if not in_file_record:
                raise invalid_output("inode 字段不在文件记录内")
            inode = _lsof_integer(value)
            if inode is None or inode < 0:
                raise invalid_output("inode 字段无效")
        elif field == "s":
            if not in_file_record:
                raise invalid_output("size 字段不在文件记录内")
            logical_size = _lsof_integer(value)
            if logical_size is None or logical_size < 0:
                raise invalid_output("size 字段无效")
        elif field == "n":
            if not in_file_record:
                raise invalid_output("name 字段不在文件记录内")
            candidate = value.removesuffix(" (deleted)")
            if os.path.isabs(candidate):
                paths.add(candidate)
    flush_file()

    return DeletedOpenFileSnapshot(
        tuple(
            DeletedOpenFile(
                device=device_id,
                inode=inode_id,
                logical_size=aggregate.logical_size,
                handle_count=aggregate.handle_count,
                commands=tuple(sorted(aggregate.commands)),
                paths=tuple(sorted(aggregate.paths)),
            )
            for (device_id, inode_id), aggregate in sorted(aggregates.items())
        )
    )


def capture_process_snapshot(
    *,
    timeout: float = DEFAULT_PROCESS_TIMEOUT,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> ProcessSnapshot:
    """通过 macOS `ps` 获取命令行，不读取进程内存或环境变量。"""
    run = runner or subprocess.run
    command = ["/bin/ps", "-axo", "pid=,command="]
    try:
        completed = run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise ProcessDetectionError(
            f"进程检测在 {timeout:g} 秒内未完成"
        ) from exc
    except OSError as exc:
        raise ProcessDetectionError(f"无法启动进程检测：{exc}") from exc
    if completed.returncode != 0:
        message = " ".join((completed.stderr or "").strip().split())
        raise ProcessDetectionError(
            message or f"ps 退出码 {completed.returncode}"
        )
    commands = []
    own_pid = str(os.getpid())
    for line in completed.stdout.splitlines():
        parts = line.split(maxsplit=1)
        if not parts:
            continue
        if len(parts) == 2 and parts[0].isdecimal():
            if parts[0] != own_pid:
                commands.append(parts[1].strip())
        else:
            # 无法分离 PID 时保留整行，避免漏掉正在运行的工具。
            commands.append(line.strip())
    return ProcessSnapshot(tuple(commands))


def capture_open_file_snapshot(
    *,
    timeout: float = DEFAULT_OPEN_FILE_TIMEOUT,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> OpenFileSnapshot:
    """通过 macOS `lsof -F n` 获取打开路径，不读取文件正文。"""

    run = runner or subprocess.run
    command = ["/usr/sbin/lsof", "-nP", "-Fn"]
    try:
        completed = run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise OpenFileDetectionError(
            f"打开句柄检测在 {timeout:g} 秒内未完成"
        ) from exc
    except OSError as exc:
        raise OpenFileDetectionError(f"无法启动打开句柄检测：{exc}") from exc
    if completed.returncode != 0:
        message = " ".join((completed.stderr or "").strip().split())
        raise OpenFileDetectionError(
            message or f"lsof 退出码 {completed.returncode}"
        )
    paths = tuple(
        line[1:]
        for line in completed.stdout.splitlines()
        if line.startswith("n") and Path(line[1:]).is_absolute()
    )
    return OpenFileSnapshot(paths)


def capture_deleted_open_file_snapshot(
    *,
    timeout: float = DEFAULT_OPEN_FILE_TIMEOUT,
    runner: Callable[..., subprocess.CompletedProcess[str]] | None = None,
) -> DeletedOpenFileSnapshot:
    """读取 deleted-open 文件；路径仅暂存于快照供保护过滤。"""

    run = runner or subprocess.run
    command = [
        "/usr/sbin/lsof",
        "-nP",
        "-w",
        "+L1",
        "-FpcfDisn",
    ]
    try:
        completed = run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        raise OpenFileDetectionError(
            f"deleted-open 检测在 {timeout:g} 秒内未完成"
        ) from exc
    except OSError as exc:
        raise OpenFileDetectionError(
            f"无法启动 deleted-open 检测：{exc}"
        ) from exc
    if completed.returncode != 0 and not (
        completed.returncode == 1
        and not completed.stdout.strip()
        and not (completed.stderr or "").strip()
    ):
        raise OpenFileDetectionError(
            f"lsof +L1 检测失败，退出码 {completed.returncode}"
        )
    snapshot = parse_deleted_open_files(completed.stdout)
    if completed.stdout.strip() and not snapshot.files:
        raise OpenFileDetectionError("无法解析 lsof +L1 字段输出")
    return snapshot
