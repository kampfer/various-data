"""sinaFinancialNews 库（data/various_data.db）同步计划。

sf_news / sf_news_tag 纯追加（INSERT OR IGNORE），按水位增量；
sf_tag / app_state / omo_* 小表全量。version 现算拼接：append 表取水位，
full 小表取 count + 内容摘要——app_state 等 upsert 改值不改计数，
纯水位拼接会漏掉这类变更。
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from sync.registry import (
    MODE_APPEND,
    MODE_FULL,
    TablePlan,
    create_snapshot,
    open_readonly,
    run_delta,
    table_digest,
    table_stats,
)

# 该库建表为 CREATE TABLE IF NOT EXISTS，无迁移机制；结构漂移由
# manifest 的 columns（PRAGMA 现算）暴露，此常量仅作粗粒度信号。
SINA_FINANCIAL_NEWS_SCHEMA_VERSION = "1"


class SinaFinancialNewsSyncPlan:
    name = "sinaFinancialNews"
    schema_version = SINA_FINANCIAL_NEWS_SCHEMA_VERSION

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.tables = (
            TablePlan("sf_news", MODE_APPEND, ("id",), watermark_col="id"),
            TablePlan(
                "sf_news_tag",
                MODE_APPEND,
                ("left_id", "right_id"),
                watermark_col="rowid",
            ),
            TablePlan("sf_tag", MODE_FULL, ("id",)),
            TablePlan("app_state", MODE_FULL, ("name",)),
            TablePlan("omo_repo", MODE_FULL, ("time", "period")),
            TablePlan("omo_rrp", MODE_FULL, ("time", "period")),
            TablePlan("omo_mlf", MODE_FULL, ("time", "period")),
            TablePlan("omo_tmlf", MODE_FULL, ("time", "period")),
            TablePlan("omo_nb", MODE_FULL, ("time", "period")),
            TablePlan("omo_cb", MODE_FULL, ("time", "name")),
        )

    # ---------------------------------------------------------------- manifest

    def _version(self, conn: sqlite3.Connection) -> str:
        parts = []
        for plan in self.tables:
            if plan.mode == MODE_APPEND:
                value = conn.execute(
                    f"SELECT MAX({plan.watermark_col}) FROM {plan.name}"
                ).fetchone()[0]
            else:
                count = conn.execute(
                    f"SELECT COUNT(*) FROM {plan.name}"
                ).fetchone()[0]
                value = f"{count}:{table_digest(conn, plan)}"
            parts.append(f"{plan.name}:{value}")
        return "|".join(parts)

    def manifest(self) -> dict:
        conn = open_readonly(self.db_path)
        try:
            return {
                "db": self.name,
                "schema_version": self.schema_version,
                "version": self._version(conn),
                "warnings": "",
                "tables": {
                    plan.name: table_stats(conn, plan) for plan in self.tables
                },
            }
        finally:
            conn.close()

    # ------------------------------------------------------------------- delta

    def delta(self, watermarks: dict[str, str]) -> dict:
        return run_delta(self.db_path, self.tables, watermarks, self._version)

    # ---------------------------------------------------------------- snapshot

    def snapshot(self) -> Path:
        return create_snapshot(self.db_path)
