"""日线 K 线数据查询 API。

只读查询 market.db，提供原始日线、股票清单、股票详情、公司行为
和数据健康检查。路由以 /api/kline 为前缀。

消费端自行计算复权——API 只返回原始价和公司行为。
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

from scheduler.tasks.daily_kline.store import (
    load_corporate_actions,
    load_daily_bars,
)

logger = logging.getLogger(__name__)

_VALID_MARKETS = frozenset({"SH", "SZ", "BJ"})


def create_kline_router(market_db_path: Path) -> APIRouter:
    """创建日线数据查询路由。"""
    router = APIRouter(prefix="/api/kline", tags=["kline"])

    def unavailable_router(message: str) -> APIRouter:
        def _unavailable():
            raise HTTPException(status_code=503, detail=message)

        for path in ("/bars", "/stocks", "/stocks/{code:path}", "/actions", "/health"):
            router.add_api_route(path, _unavailable, methods=["GET"])
        return router

    if not market_db_path.exists():
        logger.warning("market.db 不存在，日线 API 不可用: %s", market_db_path)
        return unavailable_router("market.db 不存在，请先运行数据采集")

    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(str(market_db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        tables = {
            str(row[0])
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        required_tables = {"stock_master", "daily_bars", "meta"}
        missing_tables = sorted(required_tables - tables)
        if missing_tables:
            raise RuntimeError(f"缺少数据表: {', '.join(missing_tables)}")
    except (sqlite3.Error, OSError, RuntimeError) as exc:
        if conn is not None:
            conn.close()
        logger.warning("market.db 加载失败，日线 API 不可用: %s: %s", market_db_path, exc)
        return unavailable_router(f"market.db 加载失败: {exc}")

    # ── /api/kline/bars ──────────────────────────────────────

    @router.get("/bars")
    def get_bars(
        ticker: str = Query(..., description="股票代码，如 600519.SH"),
        start: str = Query(..., description="开始日期 YYYY-MM-DD"),
        end: str = Query(..., description="结束日期 YYYY-MM-DD"),
    ):
        try:
            start_d = date.fromisoformat(start)
            end_d = date.fromisoformat(end)
        except ValueError:
            raise HTTPException(status_code=422, detail="日期格式必须为 YYYY-MM-DD")
        if start_d > end_d:
            raise HTTPException(status_code=422, detail="start 不能晚于 end")

        bars = load_daily_bars(conn, ticker, start_d, end_d)

        return {
            "ticker": ticker,
            "start": start,
            "end": end,
            "count": len(bars),
            "bars": [
                {
                    "date": b.date.isoformat(),
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                    "amount": b.amount,
                }
                for b in bars
            ],
        }

    # ── /api/kline/stocks ────────────────────────────────────

    @router.get("/stocks")
    def get_stocks(
        market: str | None = Query(None, description="SH / SZ / BJ，不传返回全市场"),
        snapshot: str | None = Query(None, description="历史时点 YYYY-MM-DD"),
    ):
        snapshot_d: date | None = None
        if snapshot is not None:
            try:
                snapshot_d = date.fromisoformat(snapshot)
            except ValueError:
                raise HTTPException(status_code=422, detail="snapshot 格式必须为 YYYY-MM-DD")

        if market is not None and market.upper() not in _VALID_MARKETS:
            raise HTTPException(
                status_code=422,
                detail=f"market 必须是 {sorted(_VALID_MARKETS)} 之一，当前为 {market!r}",
            )

        conditions: list[str] = []
        params: list[str] = []

        if snapshot_d is not None:
            conditions.append("(list_date IS NULL OR list_date <= ?)")
            conditions.append("(delist_date IS NULL OR delist_date > ?)")
            params.extend([snapshot, snapshot])

        if market is not None:
            conditions.append("exchange = ?")
            params.append(market.upper())

        where = (" WHERE " + " AND ".join(conditions)) if conditions else ""
        rows = conn.execute(
            f"SELECT code, name, exchange, board, list_date, delist_date "
            f"FROM stock_master{where} ORDER BY code",
            params,
        ).fetchall()

        return {
            "market": market or "all",
            "snapshot": snapshot,
            "count": len(rows),
            "stocks": [
                {
                    "Code": r["code"],
                    "Name": r["name"],
                    "Exchange": r["exchange"],
                    "Board": r["board"],
                    "ListDate": r["list_date"],
                    "DelistDate": r["delist_date"],
                }
                for r in rows
            ],
        }

    # ── /api/kline/stocks/{code} ──────────────────────────────

    @router.get("/stocks/{code:path}")
    def get_stock_info(
        code: str,
        snapshot: str | None = Query(None, description="历史时点 YYYY-MM-DD"),
    ):
        snapshot_d: date | None = None
        if snapshot is not None:
            try:
                snapshot_d = date.fromisoformat(snapshot)
            except ValueError:
                raise HTTPException(status_code=422, detail="snapshot 格式必须为 YYYY-MM-DD")

        row = conn.execute(
            "SELECT code, name, exchange, board, list_date, delist_date "
            "FROM stock_master WHERE code=?",
            (code,),
        ).fetchone()

        if row is None:
            return {}

        if snapshot_d is not None:
            list_date = (
                date.fromisoformat(row["list_date"]) if row["list_date"] else None
            )
            delist_date = (
                date.fromisoformat(row["delist_date"]) if row["delist_date"] else None
            )
            if list_date is not None and snapshot_d < list_date:
                return {}
            if delist_date is not None and snapshot_d > delist_date:
                return {}

        return {
            "Code": row["code"],
            "Name": row["name"],
            "Exchange": row["exchange"],
            "Board": row["board"],
            "ListDate": row["list_date"],
            "DelistDate": row["delist_date"],
        }

    # ── /api/kline/actions ───────────────────────────────────

    @router.get("/actions")
    def get_actions(
        ticker: str = Query(..., description="股票代码，如 600519.SH"),
        start: str = Query(..., description="开始日期 YYYY-MM-DD"),
        end: str = Query(..., description="结束日期 YYYY-MM-DD"),
    ):
        try:
            start_d = date.fromisoformat(start)
            end_d = date.fromisoformat(end)
        except ValueError:
            raise HTTPException(status_code=422, detail="日期格式必须为 YYYY-MM-DD")
        if start_d > end_d:
            raise HTTPException(status_code=422, detail="start 不能晚于 end")

        actions = load_corporate_actions(conn, ticker, start_d, end_d)

        return {
            "ticker": ticker,
            "start": start,
            "end": end,
            "count": len(actions),
            "actions": [
                {
                    "ex_date": a.ex_date.isoformat(),
                    "cash_per_share": a.cash_per_share,
                    "share_per_share": a.share_per_share,
                    "rights_per_share": a.rights_per_share,
                    "rights_price": a.rights_price,
                    "kind": a.kind.value,
                }
                for a in actions
            ],
        }

    # ── /api/kline/health ────────────────────────────────────

    # 旧库尚无 meta 统计缓存时的实时统计结果（进程内缓存，避免重复全表扫描）
    _bar_stats: dict[str, tuple[int, str | None]] = {}

    @router.get("/health")
    def health():
        """数据新鲜度：供 data_version 依赖。

        ``bar_count`` / ``latest_bar_date`` 优先取采集收尾写入的 meta 缓存，
        避免对千万级 ``daily_bars`` 做 ``COUNT(*)`` / ``MAX(date)`` 全表扫描
        拖慢健康检查。旧库缺少缓存时回退实时统计，并把结果缓存到进程内。
        """
        try:
            meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
            stocks = conn.execute("SELECT COUNT(*) FROM stock_master").fetchone()[0]

            raw_count = meta.get("daily_bars_count")
            raw_latest = meta.get("latest_bar_date")
            if raw_count is None or raw_latest is None:
                cached = _bar_stats.get("value")
                if cached is None:
                    row = conn.execute(
                        "SELECT COUNT(*), MAX(date) FROM daily_bars"
                    ).fetchone()
                    cached = (row[0], row[1])
                    _bar_stats["value"] = cached
                if raw_count is None:
                    raw_count = str(cached[0])
                if raw_latest is None:
                    raw_latest = cached[1] or ""

            bars_count = int(raw_count)
            latest_bar_date = raw_latest or None
        except (sqlite3.Error, OSError) as exc:
            raise HTTPException(
                status_code=503, detail=f"market.db 查询失败: {exc}"
            ) from exc

        return {
            "ok": True,
            "data_version": meta.get("last_bars_refresh", ""),
            "corporate_actions_version": meta.get("last_corporate_actions_refresh", ""),
            "schema_version": meta.get("schema_version", ""),
            "latest_bar_date": latest_bar_date,
            "stock_count": stocks,
            "bar_count": bars_count,
            "warnings": meta.get("data_quality_warnings", ""),
        }

    return router