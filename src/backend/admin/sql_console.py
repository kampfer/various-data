"""只读 SQL 查询：语句白名单、只读连接、超时与行数限制。

执行结果一次性返回，不持久化；任何写语句都会被白名单或只读连接拒绝。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from admin.checks.base import readonly_connect

SQL_TIMEOUT_SECONDS = 5.0
SQL_DEFAULT_LIMIT = 200
SQL_MAX_LIMIT = 500

_ALLOWED_KEYWORDS = ("select", "with", "explain")


class SqlValidationError(ValueError):
    """语句不符合只读查询约束。"""


def _first_keyword(sql: str) -> str:
    """跳过前导空白与注释后取出首个关键字。"""

    text = sql.lstrip()
    while True:
        if text.startswith("--"):
            newline = text.find("\n")
            if newline == -1:
                return ""
            text = text[newline + 1 :].lstrip()
            continue
        if text.startswith("/*"):
            end = text.find("*/", 2)
            if end == -1:
                return ""
            text = text[end + 2 :].lstrip()
            continue
        break

    for keyword in _ALLOWED_KEYWORDS:
        if text[: len(keyword)].lower() != keyword:
            continue
        following = text[len(keyword) : len(keyword) + 1]
        if not following or not (following.isalnum() or following == "_"):
            return keyword
    return ""


def validate_sql(sql: str) -> str:
    statement = sql.strip()
    if not statement:
        raise SqlValidationError("SQL 不能为空")
    if not _first_keyword(statement):
        raise SqlValidationError("仅支持 SELECT / WITH / EXPLAIN 只读查询")
    return statement


def _cell(value):
    if isinstance(value, bytes):
        return f"<blob {len(value)} bytes>"
    return value


def _failure(started: float, message: str) -> dict:
    return {
        "columns": [],
        "rows": [],
        "row_count": 0,
        "truncated": False,
        "duration_ms": int((time.monotonic() - started) * 1000),
        "error": message,
    }


def execute_query(db_path: Path, sql: str, limit: int = SQL_DEFAULT_LIMIT) -> dict:
    limit = max(1, min(int(limit), SQL_MAX_LIMIT))
    started = time.monotonic()
    conn = None
    try:
        conn = readonly_connect(db_path)
        deadline = started + SQL_TIMEOUT_SECONDS
        conn.set_progress_handler(
            lambda: 1 if time.monotonic() > deadline else 0, 10_000
        )
        cursor = conn.execute(sql)
        fetched = cursor.fetchmany(limit + 1)
        truncated = len(fetched) > limit
        rows = [[_cell(value) for value in row] for row in fetched[:limit]]
        columns = [item[0] for item in cursor.description] if cursor.description else []
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "error": None,
        }
    except Exception as exc:
        message = str(exc)
        if isinstance(exc, sqlite3.OperationalError) and "interrupted" in message:
            message = f"查询超过 {SQL_TIMEOUT_SECONDS:g} 秒，已中断"
        return _failure(started, message)
    finally:
        if conn is not None:
            conn.close()
