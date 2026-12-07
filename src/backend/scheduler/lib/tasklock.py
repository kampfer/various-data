"""任务互斥锁：基于操作系统文件锁，进程异常退出时由内核自动释放。"""

from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl


class TaskLockBusy(RuntimeError):
    """锁已被其他进程持有。"""

    def __init__(self, path: Path):
        super().__init__(f"锁已被占用: {path}")
        self.path = path


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """以非阻塞方式获取排他文件锁；被占用时抛 TaskLockBusy。"""

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        try:
            if sys.platform == "win32":
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise TaskLockBusy(path) from exc
        try:
            yield
        finally:
            if sys.platform == "win32":
                try:
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
