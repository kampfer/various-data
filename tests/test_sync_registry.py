"""同步注册表基础设施测试：只读连接与 pragma 设置。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from sync.registry import MODE_FULL, MODE_WINDOW, open_readonly


def _make_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "t.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t (v) VALUES ('a')")
    conn.commit()
    conn.close()
    return db_path


def test_open_readonly_sets_pragmas_and_row_factory(tmp_path: Path) -> None:
    conn = open_readonly(_make_db(tmp_path))
    try:
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 30000
        row = conn.execute("SELECT id, v FROM t").fetchone()
        assert isinstance(row, sqlite3.Row)
        assert row["v"] == "a"
    finally:
        conn.close()


def test_open_readonly_rejects_writes(tmp_path: Path) -> None:
    conn = open_readonly(_make_db(tmp_path))
    try:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute("INSERT INTO t (v) VALUES ('b')")
    finally:
        conn.close()


def test_open_readonly_missing_file_raises_and_creates_nothing(tmp_path: Path) -> None:
    missing = tmp_path / "missing.db"
    with pytest.raises(FileNotFoundError):
        open_readonly(missing)
    assert not missing.exists()


# ------------------------------------------------------------ build_registry


def test_build_registry_registers_market_and_sina_financial_news_only() -> None:
    from scheduler.config import build_config
    from sync.registry import build_registry

    config = build_config("dev")
    registry = build_registry(config)

    assert set(registry) == {"market", "sinaFinancialNews"}
    assert registry["market"].db_path == config.market_db_path
    assert registry["sinaFinancialNews"].db_path == config.db_path
    assert "scheduler" not in registry


def test_build_registry_accepts_market_path_override(tmp_path: Path) -> None:
    from scheduler.config import build_config
    from sync.registry import build_registry

    config = build_config("dev")
    override = tmp_path / "elsewhere" / "market.db"
    registry = build_registry(config, market_db_path=override)

    assert registry["market"].db_path == override
    assert registry["sinaFinancialNews"].db_path == config.db_path


def test_market_table_plans_declare_strategies() -> None:
    from scheduler.tasks.daily_kline.pipeline import INCREMENTAL_OVERLAP_DAYS
    from sync.market import MarketSyncPlan

    plan = MarketSyncPlan(Path("data/market.db"))
    by_name = {t.name: t for t in plan.tables}

    bars = by_name["daily_bars"]
    assert bars.mode == MODE_WINDOW
    assert bars.pk == ("code", "date")
    assert bars.watermark_col == "date"
    assert bars.overlap_days == INCREMENTAL_OVERLAP_DAYS
    assert by_name["stock_master"].mode == MODE_FULL
    assert by_name["corporate_actions"].mode == MODE_FULL
