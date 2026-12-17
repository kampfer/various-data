"""启动时数据库完整性检查。

在调度器开始补账、注册任务之前，对业务库与调度账本执行
``PRAGMA quick_check``；发现损坏时记录明确错误并中止启动，避免拖到定时
任务执行时才暴露 ``database disk image is malformed``。

行情库 ``data/market.db`` 体积可达数 GB，逐页扫描会显著拖慢每次启动，
因此不纳入启动同步检查。
"""

from __future__ import annotations

import logging
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from scheduler.config import Config

logger = logging.getLogger("scheduler")

CheckStatus = Literal["ok", "missing", "failed"]

MAX_ERROR_LINES = 5


@dataclass(frozen=True)
class DatabaseCheckResult:
    """单个数据库的检查结果。"""

    label: str
    path: Path
    status: CheckStatus
    detail: str
    duration_ms: int

    @property
    def ok(self) -> bool:
        # 文件尚未创建时由后续任务按需建库，不视为异常。
        return self.status != "failed"


def _format_error_rows(rows: list[tuple]) -> str:
    messages = [str(row[0]) for row in rows if row and row[0] is not None]
    if not messages:
        return "no result"
    if len(messages) > MAX_ERROR_LINES:
        extra = len(messages) - MAX_ERROR_LINES
        return "; ".join(messages[:MAX_ERROR_LINES]) + f"; ... (共 {len(messages)} 条)"
    return "; ".join(messages)


def check_database(path: Path, label: str = "") -> DatabaseCheckResult:
    """检查单个 SQLite 数据库；不存在的文件视为跳过。"""

    started = time.perf_counter()
    if not path.exists():
        return DatabaseCheckResult(
            label=label,
            path=path,
            status="missing",
            detail="文件不存在，跳过",
            duration_ms=int((time.perf_counter() - started) * 1000),
        )

    logger.info("启动自检: %s %s 开始 quick_check", label, path)
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(path), timeout=5)
        conn.execute("PRAGMA busy_timeout = 5000")
        rows = conn.execute("PRAGMA quick_check").fetchall()
        detail = _format_error_rows(rows)
        status: CheckStatus = "ok" if detail == "ok" else "failed"
    except (sqlite3.Error, OSError) as exc:
        status = "failed"
        detail = f"{type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            conn.close()

    return DatabaseCheckResult(
        label=label,
        path=path,
        status=status,
        detail=detail,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )


def database_targets(config: Config) -> list[tuple[str, Path]]:
    """返回本次启动需要检查的数据库：业务库与调度账本。"""

    return [
        ("业务库", config.db_path),
        ("调度账本", config.ledger_path),
    ]


def check_databases(config: Config) -> list[DatabaseCheckResult]:
    """逐个检查本次启动使用的所有 SQLite 数据库。"""

    return [
        check_database(path, label)
        for label, path in database_targets(config)
    ]
