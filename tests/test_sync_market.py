"""market 同步计划测试：manifest / delta 三策略 / 新股补全 / 快照 / 一致性。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from scheduler.tasks.daily_kline.schema import connect
from sync.market import MarketSyncPlan

_META = {
    "last_bars_refresh": "2026-12-12T03:45:49+00:00",
    "last_corporate_actions_refresh": "2026-12-12T03:45:49+00:00",
    "daily_bars_count": "18461481",
    "latest_bar_date": "2026-12-15",
    "data_quality_warnings": "示例告警",
}


def _make_db(tmp_path: Path) -> Path:
    """1 只标的、4 根日线、1 条公司行为的最小 market.db。"""
    db_path = tmp_path / "market.db"
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO stock_master (code, name, exchange, board, list_date, updated_at) "
        "VALUES ('600519.SH', '贵州茅台', 'SH', '主板', '2001-08-27', '2026-01-01T00:00:00')"
    )
    conn.executemany(
        "INSERT INTO daily_bars (code, date, open, high, low, close, volume, amount, source) "
        "VALUES (?, ?, 1, 1, 1, 1, 1, 1, 'eastmoney')",
        [
            ("600519.SH", "2026-01-02"),
            ("600519.SH", "2026-01-05"),
            ("600519.SH", "2026-01-09"),
            ("600519.SH", "2026-01-10"),
        ],
    )
    conn.execute(
        "INSERT INTO corporate_actions (code, ex_date, kind, source, fetched_at) "
        "VALUES ('600519.SH', '2025-06-30', 'dividend', 'eastmoney', '2026-01-01T00:00:00')"
    )
    conn.commit()
    conn.close()
    return db_path


def _set_meta(db_path: Path, items: dict[str, str]) -> None:
    conn = sqlite3.connect(db_path)
    conn.executemany(
        "INSERT INTO meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        list(items.items()),
    )
    conn.commit()
    conn.close()


def _insert_bar(db_path: Path, code: str, date: str) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO daily_bars (code, date, open, high, low, close, volume, amount, source) "
        "VALUES (?, ?, 1, 1, 1, 1, 1, 1, 'eastmoney')",
        (code, date),
    )
    conn.commit()
    conn.close()


# ------------------------------------------------------------------ manifest


def test_manifest_prefers_meta_stats(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    _set_meta(db_path, _META)

    payload = MarketSyncPlan(db_path).manifest()

    assert payload["version"] == _META["last_bars_refresh"]
    assert payload["corporate_actions_version"] == _META["last_corporate_actions_refresh"]
    assert payload["bar_count"] == 18461481
    assert payload["latest_bar_date"] == "2026-12-15"
    assert payload["stock_count"] == 1
    assert payload["warnings"] == "示例告警"
    bars = payload["tables"]["daily_bars"]
    assert bars["count"] == 18461481
    assert bars["watermark"] == "2026-12-15"
    assert bars["pk"] == ["code", "date"]
    assert bars["mode"] == "window"


def test_manifest_columns_describe_structure(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    payload = MarketSyncPlan(db_path).manifest()

    columns = payload["tables"]["daily_bars"]["columns"]
    by_name = {c["name"]: c for c in columns}
    assert {"code", "date", "open", "close"} <= set(by_name)
    assert by_name["code"]["pk"] == 1
    assert by_name["date"]["pk"] == 2
    assert by_name["open"]["pk"] == 0
    assert by_name["close"]["type"] == "REAL"


def test_manifest_columns_follow_schema_change(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    plan = MarketSyncPlan(db_path)
    before = {c["name"] for c in plan.manifest()["tables"]["daily_bars"]["columns"]}

    conn = sqlite3.connect(db_path)
    conn.execute("ALTER TABLE daily_bars ADD COLUMN extra TEXT")
    conn.commit()
    conn.close()

    after = {c["name"] for c in plan.manifest()["tables"]["daily_bars"]["columns"]}
    assert "extra" not in before
    assert "extra" in after


def test_manifest_falls_back_to_live_stats_without_meta(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    payload = MarketSyncPlan(db_path).manifest()

    assert payload["bar_count"] == 4
    assert payload["latest_bar_date"] == "2026-01-10"
    assert payload["stock_count"] == 1
    assert payload["version"]  # meta 缺失时回退水位拼接，仍非空


def test_manifest_version_stable_without_change(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    _set_meta(db_path, _META)
    plan = MarketSyncPlan(db_path)

    assert plan.manifest()["version"] == plan.manifest()["version"]


def test_manifest_version_changes_after_refresh(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    _set_meta(db_path, _META)
    plan = MarketSyncPlan(db_path)
    before = plan.manifest()["version"]

    _insert_bar(db_path, "600519.SH", "2026-01-11")
    _set_meta(db_path, {"last_bars_refresh": "2026-12-13T03:45:49+00:00"})

    assert plan.manifest()["version"] != before


def test_manifest_missing_db_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        MarketSyncPlan(tmp_path / "missing.db").manifest()


# ---------------------------------------------------------------- delta full


def test_delta_full_tables_ignore_watermarks(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    plan = MarketSyncPlan(db_path)

    payload = plan.delta(
        {"daily_bars": "2026-01-10", "stock_master": "任意值", "corporate_actions": "x"}
    )

    stocks = payload["tables"]["stock_master"]
    assert stocks["mode"] == "full"
    assert len(stocks["rows"]) == 1
    assert stocks["rows"][0]["code"] == "600519.SH"
    actions = payload["tables"]["corporate_actions"]
    assert actions["mode"] == "full"
    assert len(actions["rows"]) == 1
    assert actions["rows"][0]["ex_date"] == "2025-06-30"
    assert payload["version"]


# -------------------------------------------------------------- delta window


def test_delta_window_applies_server_overlap(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    plan = MarketSyncPlan(db_path)

    payload = plan.delta({"daily_bars": "2026-01-10"})

    bars = payload["tables"]["daily_bars"]
    assert bars["mode"] == "window"
    dates = {row["date"] for row in bars["rows"]}
    # cutoff = 2026-01-10 − 5 天 = 2026-01-05
    assert dates == {"2026-01-05", "2026-01-09", "2026-01-10"}


def test_delta_window_without_watermark_returns_all(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    payload = MarketSyncPlan(db_path).delta({})

    assert len(payload["tables"]["daily_bars"]["rows"]) == 4


# ------------------------------------------------------------- 新股全史补全


def test_delta_new_ticker_backfills_full_history(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO stock_master (code, name, exchange, board, list_date, updated_at) "
        "VALUES ('301999.SZ', '新股', 'SZ', '创业板', '2026-01-12', '2026-01-12T00:00:00')"
    )
    conn.commit()
    conn.close()
    # 新股全史含一根早于 cutoff 的 bar（数据修正等场景），补全钩子必须带回
    _insert_bar(db_path, "301999.SZ", "2025-12-01")
    _insert_bar(db_path, "301999.SZ", "2026-01-12")

    payload = MarketSyncPlan(db_path).delta({"daily_bars": "2026-01-10"})

    rows = payload["tables"]["daily_bars"]["rows"]
    new_rows = [row for row in rows if row["code"] == "301999.SZ"]
    assert {row["date"] for row in new_rows} == {"2025-12-01", "2026-01-12"}
    # 按 PK 去重：窗口与补全重叠的 bar 只出现一次
    keys = [(row["code"], row["date"]) for row in rows]
    assert len(keys) == len(set(keys))


def test_delta_old_ticker_history_not_backfilled(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    payload = MarketSyncPlan(db_path).delta({"daily_bars": "2026-01-10"})

    dates = {row["date"] for row in payload["tables"]["daily_bars"]["rows"]}
    assert "2026-01-02" not in dates  # 老标的早于 cutoff 的 bar 不返回


# ------------------------------------------------------------------ snapshot


def test_snapshot_is_consistent_sqlite_copy(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    plan = MarketSyncPlan(db_path)

    snapshot = plan.snapshot()
    try:
        assert snapshot.exists()
        conn = sqlite3.connect(snapshot)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 4
            assert conn.execute("SELECT COUNT(*) FROM stock_master").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        snapshot.unlink(missing_ok=True)


def test_snapshot_missing_db_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        MarketSyncPlan(tmp_path / "missing.db").snapshot()


# ------------------------------------------------------------- 一致性切片


def test_delta_consistent_cut_ignores_concurrent_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = _make_db(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.close()
    plan = MarketSyncPlan(db_path)

    original = plan._backfill_rows

    def backfill_then_commit(conn, table, watermark):
        rows = original(conn, table, watermark)
        # delta 读事务进行中，另一连接提交新 bar（落在窗口内）
        _insert_bar(db_path, "600519.SH", "2026-01-11")
        return rows

    monkeypatch.setattr(plan, "_backfill_rows", backfill_then_commit)

    payload = plan.delta({"daily_bars": "2026-01-10"})

    dates = {row["date"] for row in payload["tables"]["daily_bars"]["rows"]}
    assert "2026-01-11" not in dates  # 计算期间的提交不可见

    # 恢复原钩子，下一次 delta 能看到新提交
    monkeypatch.setattr(plan, "_backfill_rows", original)
    after = plan.delta({"daily_bars": "2026-01-10"})
    assert "2026-01-11" in {row["date"] for row in after["tables"]["daily_bars"]["rows"]}
