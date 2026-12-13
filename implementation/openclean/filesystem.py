"""文件系统只读辅助函数。"""
from __future__ import annotations

import errno
import hashlib
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")


def retry_eintr(operation: Callable[[], T]) -> T:
    """仅在系统调用被信号中断时重试，其它错误保持原样。"""
    while True:
        try:
            return operation()
        except OSError as exc:
            if exc.errno != errno.EINTR:
                raise


def lstat_retry(path: Path) -> os.stat_result:
    return retry_eintr(path.lstat)


def entry_stamp(path: Path, info: os.stat_result) -> int:
    """只用本次遍历已有的元数据。各项按路径区分，可异或合并，不依赖枚举顺序。"""
    metadata = (
        info.st_dev, info.st_ino, info.st_uid, info.st_mode, info.st_size,
        getattr(info, "st_blocks", None), getattr(info, "st_mtime_ns", info.st_mtime),
        getattr(info, "st_ctime_ns", None),
    )
    digest = hashlib.blake2b(os.fsencode(path), digest_size=16)
    digest.update(repr(metadata).encode("ascii"))
    return int.from_bytes(digest.digest(), "big")


def filesystem_id_retry(path: Path) -> int:
    """返回路径所在文件系统 ID，并处理信号中断。"""
    return retry_eintr(lambda: os.statvfs(path)).f_fsid


def scandir_entries(path: str | os.PathLike[str]) -> Iterator[os.DirEntry[str]]:
    """迭代目录项，并对打开目录或读取下一项时的 EINTR 做透明重试。"""
    iterator = retry_eintr(lambda: os.scandir(path))
    with iterator:
        while True:
            try:
                yield retry_eintr(lambda: next(iterator))
            except StopIteration:
                return
