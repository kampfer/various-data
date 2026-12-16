"""日线 /api/kline/health 端点契约测试。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.kline import create_kline_router
from scheduler.tasks.daily_kline.schema import connect


def _make_client(db_path: Path) -> TestClient:
    app = FastAPI()
    app.include_router(create_kline_router(db_path))
    return TestClient(app)


def _build_db(tmp_path: Path) -> Path:
    """建一个含 1 只标的、2 根日线的最小 market.db。"""
    db_path = tmp_path / "market.db"
    conn = connect(db_path)
    conn.execute(
        "INSERT INTO stock_master (code, name, exchange, board, updated_at) "
        "VALUES ('600519.SH', '贵州茅台', 'SH', '主板', '2026-01-01T00:00:00')"
    )
    conn.executemany(
        "INSERT INTO daily_bars "
        "(code, date, open, high, low, close, volume, amount, source) "
        "VALUES (?, ?, 1, 1, 1, 1, 1, 1, 'eastmoney')",
        [("600519.SH", "2026-01-02"), ("600519.SH", "2026-01-05")],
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


def test_health_reads_bar_stats_from_meta(tmp_path: Path) -> None:
    """采集收尾写入的统计缓存优先，不再实时扫 daily_bars。"""
    db_path = _build_db(tmp_path)
    _set_meta(
        db_path,
        {
            "last_bars_refresh": "2026-12-12T03:45:49+00:00",
            "last_corporate_actions_refresh": "2026-12-12T03:45:49+00:00",
            "daily_bars_count": "18461481",
            "latest_bar_date": "2026-12-15",
            "data_quality_warnings": "示例告警",
        },
    )

    payload = _make_client(db_path).get("/api/kline/health").json()

    assert payload["ok"] is True
    assert payload["bar_count"] == 18461481
    assert payload["latest_bar_date"] == "2026-12-15"
    assert payload["data_version"] == "2026-12-12T03:45:49+00:00"
    assert payload["corporate_actions_version"] == "2026-12-12T03:45:49+00:00"
    assert payload["stock_count"] == 1
    assert payload["warnings"] == "示例告警"


def test_health_falls_back_to_live_stats_without_meta(tmp_path: Path) -> None:
    """旧库缺少统计缓存时回退实时统计，结果仍须准确。"""
    db_path = _build_db(tmp_path)

    payload = _make_client(db_path).get("/api/kline/health").json()

    assert payload["bar_count"] == 2
    assert payload["latest_bar_date"] == "2026-01-05"
    assert payload["stock_count"] == 1


def test_health_empty_bars_reports_none_latest(tmp_path: Path) -> None:
    """空库无统计缓存时 latest_bar_date 为 null，bar_count 为 0。"""
    db_path = tmp_path / "market.db"
    connect(db_path).close()

    payload = _make_client(db_path).get("/api/kline/health").json()

    assert payload["bar_count"] == 0
    assert payload["latest_bar_date"] is None
    assert payload["stock_count"] == 0


def test_health_reports_error_when_market_db_invalid(tmp_path: Path) -> None:
    """market.db 无法加载时接口返回明确错误，而不是 404/500。"""
    db_path = tmp_path / "market.db"
    db_path.write_text("not a sqlite database", encoding="utf-8")

    response = _make_client(db_path).get("/api/kline/health")

    assert response.status_code == 503
    assert "market.db 加载失败" in response.json()["detail"]


def test_health_reports_error_when_tables_missing(tmp_path: Path) -> None:
    db_path = tmp_path / "market.db"
    sqlite3.connect(db_path).close()

    response = _make_client(db_path).get("/api/kline/health")

    assert response.status_code == 503
    assert "缺少数据表" in response.json()["detail"]
