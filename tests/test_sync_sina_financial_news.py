"""sinaFinancialNews 同步计划测试：manifest / append+full 增量 / 快照。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from scheduler.lib.db import connect_business_db, ensure_schema, set_app_state
from sync.sina_financial_news import SinaFinancialNewsSyncPlan


def _make_db(tmp_path: Path) -> Path:
    db_path = tmp_path / "various_data.db"
    conn = connect_business_db(db_path)
    ensure_schema(conn)
    conn.execute(
        "INSERT INTO sf_tag (id, name, is_sina_tag, sina_id) VALUES (1, '央行', 1, 's1')"
    )
    conn.executemany(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance) "
        "VALUES (?, ?, 1700000000, ?, ?, 0)",
        [(1, 101, "快讯一", "u1"), (2, 102, "快讯二", "u2")],
    )
    conn.execute("INSERT INTO sf_news_tag (left_id, right_id) VALUES (1, 1)")
    conn.execute("INSERT INTO app_state (name, value) VALUES ('cursor', '100')")
    conn.execute(
        "INSERT INTO omo_repo (time, period, amount, rate) "
        "VALUES ('2026-01-01', '7D', '100', '1.5')"
    )
    conn.commit()
    conn.close()
    return db_path


def _insert_news(db_path: Path, news_id: int, sina_id: int) -> None:
    conn = sqlite3.connect(db_path)
    conn.execute(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance) "
        "VALUES (?, ?, 1700000000, '新快讯', 'u', 0)",
        (news_id, sina_id),
    )
    conn.commit()
    conn.close()


# ------------------------------------------------------------------ manifest


def test_manifest_reports_all_tables_and_watermarks(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    payload = SinaFinancialNewsSyncPlan(db_path).manifest()

    assert payload["db"] == "sinaFinancialNews"
    assert payload["schema_version"]
    assert payload["version"]
    assert payload["warnings"] == ""
    expected = {
        "sf_news", "sf_news_tag", "sf_tag", "app_state",
        "omo_repo", "omo_rrp", "omo_mlf", "omo_tmlf", "omo_nb", "omo_cb",
    }
    assert set(payload["tables"]) == expected
    assert payload["tables"]["sf_news"]["watermark"] == 2
    assert payload["tables"]["sf_news"]["count"] == 2
    assert payload["tables"]["sf_news_tag"]["watermark"] == 1  # max(rowid)
    for stats in payload["tables"].values():
        assert {"count", "watermark", "pk", "mode", "columns"} <= set(stats)
        assert stats["columns"]


def test_manifest_version_changes_on_append(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    plan = SinaFinancialNewsSyncPlan(db_path)
    before = plan.manifest()["version"]

    _insert_news(db_path, 3, 103)

    assert plan.manifest()["version"] != before


def test_manifest_version_changes_on_upsert_value(tmp_path: Path) -> None:
    """app_state 改值不改计数/主键，version 仍必须变化（内容摘要）。"""
    db_path = _make_db(tmp_path)
    plan = SinaFinancialNewsSyncPlan(db_path)
    before = plan.manifest()["version"]

    conn = sqlite3.connect(db_path)
    set_app_state(conn, "cursor", "200")
    conn.commit()
    conn.close()

    assert plan.manifest()["tables"]["app_state"]["count"] == 1
    assert plan.manifest()["version"] != before


def test_manifest_version_stable_without_change(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    plan = SinaFinancialNewsSyncPlan(db_path)

    assert plan.manifest()["version"] == plan.manifest()["version"]


def test_manifest_missing_db_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        SinaFinancialNewsSyncPlan(tmp_path / "missing.db").manifest()


# --------------------------------------------------------------------- delta


def test_delta_append_returns_only_new_rows(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    _insert_news(db_path, 3, 103)
    conn = sqlite3.connect(db_path)
    conn.execute("INSERT INTO sf_news_tag (left_id, right_id) VALUES (2, 1)")
    conn.commit()
    conn.close()

    payload = SinaFinancialNewsSyncPlan(db_path).delta({"sf_news": "2", "sf_news_tag": "1"})

    news = payload["tables"]["sf_news"]
    assert news["mode"] == "append"
    assert [row["id"] for row in news["rows"]] == [3]
    links = payload["tables"]["sf_news_tag"]
    assert links["mode"] == "append"
    assert len(links["rows"]) == 1
    assert links["rows"][0]["left_id"] == 2
    assert links["rows"][0]["rowid"] == 2  # 客户端据此推进 rowid 水位


def test_delta_full_small_tables_ignore_watermarks(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    payload = SinaFinancialNewsSyncPlan(db_path).delta(
        {"sf_tag": "999", "app_state": "x", "omo_repo": "任意"}
    )

    assert [row["id"] for row in payload["tables"]["sf_tag"]["rows"]] == [1]
    assert payload["tables"]["app_state"]["rows"] == [
        {"name": "cursor", "value": "100"}
    ]
    assert len(payload["tables"]["omo_repo"]["rows"]) == 1
    assert payload["tables"]["omo_rrp"]["rows"] == []
    assert payload["version"]


def test_delta_without_watermarks_returns_everything(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    payload = SinaFinancialNewsSyncPlan(db_path).delta({})

    assert len(payload["tables"]["sf_news"]["rows"]) == 2
    assert len(payload["tables"]["sf_news_tag"]["rows"]) == 1


def test_delta_version_matches_manifest_when_unchanged(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)
    plan = SinaFinancialNewsSyncPlan(db_path)

    assert plan.delta({})["version"] == plan.manifest()["version"]


# ------------------------------------------------------------------ snapshot


def test_snapshot_is_consistent_sqlite_copy(tmp_path: Path) -> None:
    db_path = _make_db(tmp_path)

    snapshot = SinaFinancialNewsSyncPlan(db_path).snapshot()
    try:
        conn = sqlite3.connect(snapshot)
        try:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 2
            assert conn.execute("SELECT COUNT(*) FROM omo_repo").fetchone()[0] == 1
        finally:
            conn.close()
    finally:
        snapshot.unlink(missing_ok=True)


def test_snapshot_missing_db_raises(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        SinaFinancialNewsSyncPlan(tmp_path / "missing.db").snapshot()
