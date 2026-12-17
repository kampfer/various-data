"""daily_kline 日线更新任务测试：校验后写 meta 不得在关闭的连接上操作。"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import scheduler.tasks.daily_kline.bars as bars
from scheduler.config import build_config
from scheduler.tasks.daily_kline.schema import connect


def _make_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "market.db"
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO stock_master (code, name, exchange, board, list_date, updated_at) "
        "VALUES ('600519.SH', '贵州茅台', 'SH', '主板', '2001-08-27', '2026-01-01T00:00:00')"
    )
    today = date.today()
    conn.executemany(
        "INSERT INTO daily_bars (code, date, open, high, low, close, volume, amount, source) "
        "VALUES (?, ?, 1, 1, 1, 1, 1, 1, 'sina')",
        [
            ("600519.SH", (today - timedelta(days=1)).isoformat()),
            ("600519.SH", today.isoformat()),
        ],
    )
    conn.commit()
    conn.close()
    return db_path


def test_update_bars_writes_validation_meta_on_open_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """回归：set_meta 曾在 conn.close() 之后执行，抛 ProgrammingError。"""
    db_path = _make_db(tmp_path)
    monkeypatch.setattr(bars, "resolve_db_path", lambda: db_path)
    monkeypatch.setattr(
        bars,
        "run_pipeline",
        lambda **kwargs: SimpleNamespace(
            bars_written={}, actions_written={}, failures=[], resumed=0
        ),
    )

    bars._run_update_bars(build_config("dev"))

    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='last_validation_at'"
        ).fetchone()
        assert row is not None and row[0]
    finally:
        conn.close()
