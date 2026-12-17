"""market 库（data/market.db）同步计划。

daily_bars 按日期窗口增量（重叠天数引用采集流水线常量）并补全新股全史；
stock_master / corporate_actions 每次全量。version 取流水线收尾写入的
meta `last_bars_refresh`，meta 缺失时回退各表水位拼接。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from scheduler.tasks.daily_kline.pipeline import INCREMENTAL_OVERLAP_DAYS
from scheduler.tasks.daily_kline.schema import SCHEMA_VERSION
from sync.registry import (
    MODE_FULL,
    MODE_WINDOW,
    TablePlan,
    create_snapshot,
    open_readonly,
    run_delta,
    table_stats,
)


def read_meta(conn: sqlite3.Connection) -> dict[str, str]:
    return {row["key"]: row["value"] for row in conn.execute("SELECT key, value FROM meta")}


def _fallback_version(conn: sqlite3.Connection, tables: tuple[TablePlan, ...]) -> str:
    """meta 缺失的过渡态：用各表水位拼接，保证数据变更仍能改变 version。"""

    parts = []
    for plan in tables:
        if plan.watermark_col:
            value = conn.execute(
                f"SELECT MAX({plan.watermark_col}) FROM {plan.name}"
            ).fetchone()[0]
        else:
            value = conn.execute(f"SELECT COUNT(*) FROM {plan.name}").fetchone()[0]
        parts.append(f"{plan.name}:{value}")
    return "|".join(parts)


class MarketSyncPlan:
    name = "market"
    schema_version = SCHEMA_VERSION

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.tables = (
            TablePlan(
                "daily_bars",
                MODE_WINDOW,
                ("code", "date"),
                watermark_col="date",
                overlap_days=INCREMENTAL_OVERLAP_DAYS,
            ),
            TablePlan("stock_master", MODE_FULL, ("code",)),
            TablePlan("corporate_actions", MODE_FULL, ("code", "ex_date")),
        )

    # ---------------------------------------------------------------- manifest

    def manifest(self) -> dict:
        conn = open_readonly(self.db_path)
        try:
            meta = read_meta(conn)
            tables: dict[str, dict] = {}
            for plan in self.tables:
                count = None
                watermark = None
                if plan.name == "daily_bars":
                    # 千万级大表优先读流水线收尾写入的 meta，缺失才现算
                    if meta.get("daily_bars_count"):
                        count = int(meta["daily_bars_count"])
                    if meta.get("latest_bar_date"):
                        watermark = meta["latest_bar_date"]
                tables[plan.name] = table_stats(
                    conn, plan, count=count, watermark=watermark
                )
            bars = tables["daily_bars"]
            return {
                "db": self.name,
                "schema_version": meta.get("schema_version") or self.schema_version,
                "version": meta.get("last_bars_refresh")
                or _fallback_version(conn, self.tables),
                "corporate_actions_version": meta.get(
                    "last_corporate_actions_refresh", ""
                ),
                "latest_bar_date": bars["watermark"] or None,
                "stock_count": tables["stock_master"]["count"],
                "bar_count": bars["count"],
                "warnings": meta.get("data_quality_warnings", ""),
                "tables": tables,
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------- delta

    def _version(self, conn: sqlite3.Connection) -> str:
        meta = read_meta(conn)
        return meta.get("last_bars_refresh") or _fallback_version(conn, self.tables)

    def backfill_codes(self, conn: sqlite3.Connection, watermark: str) -> list[str]:
        """水位之后新上市的标的：其全部历史 bar 不在窗口内，需补全。"""

        return [
            row["code"]
            for row in conn.execute(
                "SELECT code FROM stock_master WHERE list_date > ?", (watermark,)
            )
        ]

    def _backfill_rows(
        self, conn: sqlite3.Connection, plan: TablePlan, watermark: str
    ) -> list[dict]:
        if plan.name != "daily_bars":
            return []
        rows: list[dict] = []
        for code in self.backfill_codes(conn, watermark):
            rows.extend(
                dict(row)
                for row in conn.execute(
                    "SELECT * FROM daily_bars WHERE code = ?", (code,)
                )
            )
        return rows

    def delta(self, watermarks: dict[str, str]) -> dict:
        return run_delta(
            self.db_path, self.tables, watermarks, self._version, self._backfill_rows
        )

    # ---------------------------------------------------------------- snapshot

    def snapshot(self) -> Path:
        return create_snapshot(self.db_path)
