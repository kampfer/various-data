"""历史数据读写：stock_master / daily_bars / corporate_actions 的 upsert 与查询。"""

from __future__ import annotations

import logging
import math
import sqlite3
from collections.abc import Iterable, Sequence
from datetime import date, datetime, timezone
from dataclasses import replace

from scheduler.lib.daily_kline_types import (
    CorporateAction,
    CorporateActionKind,
    DailyBarRow,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# stock_master
# ---------------------------------------------------------------------------


def upsert_stock_master(
    conn: sqlite3.Connection,
    rows: Iterable[dict],
    source: str,
    updated_at: str,
) -> int:
    """写入/更新标的在册信息，返回写入行数。"""
    payload = [
        (
            row["code"],
            row.get("name", ""),
            row.get("exchange", ""),
            row.get("board", ""),
            row.get("list_date"),
            row.get("delist_date"),
            row.get("source", source),
            updated_at,
        )
        for row in rows
    ]
    conn.executemany(
        """
        INSERT INTO stock_master
            (code, name, exchange, board, list_date, delist_date, source, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(code) DO UPDATE SET
            name=excluded.name,
            exchange=excluded.exchange,
            board=excluded.board,
            list_date=excluded.list_date,
            delist_date=excluded.delist_date,
            source=excluded.source,
            updated_at=excluded.updated_at
        """,
        payload,
    )
    conn.commit()
    return len(payload)


def load_stock_master(conn: sqlite3.Connection) -> list[dict]:
    """按代码升序读取全部标的在册信息（含退市）。"""
    rows = conn.execute(
        """
        SELECT code, name, exchange, board, list_date, delist_date, source, updated_at
        FROM stock_master ORDER BY code ASC
        """
    ).fetchall()
    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# daily_bars
# ---------------------------------------------------------------------------


def _repair_ohlc(code: str, rows: list[DailyBarRow]) -> list[DailyBarRow]:
    """扩宽越界的开/收价到高低价区间，逐例告警。"""
    repaired: list[DailyBarRow] = []
    for row in rows:
        values = (row.open, row.high, row.low, row.close)
        if not all(v is not None and math.isfinite(v) and v > 0 for v in values):
            repaired.append(row)
            continue
        lo = min(row.low, row.open, row.close)
        hi = max(row.high, row.open, row.close)
        if lo == row.low and hi == row.high:
            repaired.append(row)
            continue
        logger.warning(
            "%s %s OHLC 越界: low %.4f→%.4f, high %.4f→%.4f",
            code, row.date, row.low, lo, row.high, hi,
        )
        repaired.append(replace(row, low=lo, high=hi))
    return repaired


def upsert_daily_bars(
    conn: sqlite3.Connection,
    code: str,
    rows: Sequence[DailyBarRow],
    source: str,
) -> int:
    """写入/更新单只标的的日线（含 OHLC 修复），返回写入行数。"""
    rows = _repair_ohlc(code, list(rows))
    # 基本校验：单行 OHLC 非法（None/非有限/<=0）或 Low>High 时跳过该行并告警，
    # 不阻断整只标的写入；重复日期视为程序错误仍抛异常。
    seen: set[date] = set()
    valid_rows: list[DailyBarRow] = []
    for row in rows:
        if row.date in seen:
            raise ValueError(f"{code} 存在重复 bar 日期: {row.date}")
        seen.add(row.date)
        bad_field = None
        bad_value = None
        for name, value in (("open", row.open), ("high", row.high),
                            ("low", row.low), ("close", row.close)):
            if value is None or not math.isfinite(value) or value <= 0:
                bad_field = name
                bad_value = value
                break
        if bad_field is not None:
            logger.warning(
                "%s %s 的 %s 非法（%r），跳过该行不写入",
                code, row.date, bad_field, bad_value,
            )
            continue
        if row.low > row.high:
            logger.warning("%s %s 的 Low > High，跳过该行不写入", code, row.date)
            continue
        valid_rows.append(row)

    payload = [
        (
            row.code, row.date.isoformat(),
            row.open, row.high, row.low, row.close,
            row.volume, row.amount, source,
        )
        for row in valid_rows
    ]
    conn.executemany(
        """
        INSERT INTO daily_bars (code, date, open, high, low, close, volume, amount, source)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(code, date) DO UPDATE SET
            open=excluded.open, high=excluded.high, low=excluded.low,
            close=excluded.close, volume=excluded.volume,
            amount=excluded.amount, source=excluded.source
        """,
        payload,
    )
    conn.commit()
    return len(payload)


def max_daily_bar_date(conn: sqlite3.Connection, code: str) -> date | None:
    """返回该标的已落库的最大 bar 日期；无数据返回 None。"""
    value = conn.execute(
        "SELECT MAX(date) FROM daily_bars WHERE code=?", (code,)
    ).fetchone()[0]
    return date.fromisoformat(value) if value else None


def load_daily_bars(
    conn: sqlite3.Connection,
    code: str,
    start: date,
    end: date,
) -> list[DailyBarRow]:
    """按日期升序读取 [start, end] 的原始日线。"""
    rows = conn.execute(
        """
        SELECT code, date, open, high, low, close, volume, amount
        FROM daily_bars
        WHERE code=? AND date>=? AND date<=?
        ORDER BY date ASC
        """,
        (code, start.isoformat(), end.isoformat()),
    ).fetchall()
    return [
        DailyBarRow(
            code=row["code"],
            date=date.fromisoformat(row["date"]),
            open=row["open"], high=row["high"],
            low=row["low"], close=row["close"],
            volume=row["volume"], amount=row["amount"],
        )
        for row in rows
    ]


# ---------------------------------------------------------------------------
# corporate_actions
# ---------------------------------------------------------------------------


def upsert_corporate_actions(
    conn: sqlite3.Connection,
    code: str,
    actions: Sequence[CorporateAction],
    source: str,
    fetched_at: str,
) -> int:
    """写入/更新公司行为，返回写入行数。"""
    payload = [
        (
            code,
            action.ex_date.isoformat(),
            action.cash_per_share,
            action.share_per_share,
            action.rights_per_share,
            action.rights_price,
            action.kind.value,
            source,
            fetched_at,
        )
        for action in actions
    ]
    conn.executemany(
        """
        INSERT INTO corporate_actions
            (code, ex_date, cash_per_share, share_per_share,
             rights_per_share, rights_price, kind, source, fetched_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(code, ex_date) DO UPDATE SET
            cash_per_share=excluded.cash_per_share,
            share_per_share=excluded.share_per_share,
            rights_per_share=excluded.rights_per_share,
            rights_price=excluded.rights_price,
            kind=excluded.kind,
            source=excluded.source,
            fetched_at=excluded.fetched_at
        """,
        payload,
    )
    conn.commit()
    return len(payload)


def load_corporate_actions(
    conn: sqlite3.Connection,
    code: str,
    start: date,
    end: date,
) -> list[CorporateAction]:
    """按 ex_date 升序读取 [start, end] 的公司行为。"""
    rows = conn.execute(
        """
        SELECT ex_date, cash_per_share, share_per_share,
               rights_per_share, rights_price, kind
        FROM corporate_actions
        WHERE code=? AND ex_date>=? AND ex_date<=?
        ORDER BY ex_date ASC
        """,
        (code, start.isoformat(), end.isoformat()),
    ).fetchall()

    actions: list[CorporateAction] = []
    for row in rows:
        try:
            kind = CorporateActionKind(row["kind"])
        except ValueError:
            kind = CorporateActionKind.MIXED
        actions.append(
            CorporateAction(
                ticker=code,
                ex_date=date.fromisoformat(row["ex_date"]),
                cash_per_share=row["cash_per_share"],
                share_per_share=row["share_per_share"],
                rights_per_share=row["rights_per_share"],
                rights_price=row["rights_price"],
                kind=kind,
            )
        )
    return actions


# ---------------------------------------------------------------------------
# pipeline_progress
# ---------------------------------------------------------------------------


def load_pipeline_progress(conn: sqlite3.Connection) -> dict[str, date]:
    """读取所有断点记录：代码 -> 已覆盖到的日期。"""
    rows = conn.execute(
        "SELECT code, covered_through FROM pipeline_progress"
    ).fetchall()
    return {
        row["code"]: date.fromisoformat(row["covered_through"]) for row in rows
    }


def mark_pipeline_progress(
    conn: sqlite3.Connection,
    code: str,
    covered_through: date,
    updated_at: str,
) -> None:
    """记录某只标的已覆盖到的日期。"""
    conn.execute(
        """
        INSERT INTO pipeline_progress (code, covered_through, updated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(code) DO UPDATE SET
            covered_through=excluded.covered_through,
            updated_at=excluded.updated_at
        """,
        (code, covered_through.isoformat(), updated_at),
    )
    conn.commit()


def clear_pipeline_progress(conn: sqlite3.Connection) -> int:
    """清除全部断点记录。"""
    cursor = conn.execute("DELETE FROM pipeline_progress")
    conn.commit()
    return cursor.rowcount


# ---------------------------------------------------------------------------
# meta
# ---------------------------------------------------------------------------


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )
    conn.commit()


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()