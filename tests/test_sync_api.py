"""同步路由 /api/sync 契约测试：发现 / 握手 / 增量 / 快照 / 并发。"""

from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.sync import create_sync_router
from sync.sina_financial_news import SinaFinancialNewsSyncPlan
from sync.market import MarketSyncPlan
from test_sync_sina_financial_news import _make_db as make_sina_db
from test_sync_market import _make_db as make_market_db


def _make_client(market_db: Path, sina_db: Path) -> TestClient:
    registry = {
        "market": MarketSyncPlan(market_db),
        "sinaFinancialNews": SinaFinancialNewsSyncPlan(sina_db),
    }
    app = FastAPI()
    app.include_router(create_sync_router(registry))
    return TestClient(app)


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    return _make_client(make_market_db(tmp_path), make_sina_db(tmp_path))


# ----------------------------------------------------------------------- dbs


def test_dbs_lists_registered_libraries(client: TestClient) -> None:
    payload = client.get("/api/sync/dbs").json()

    names = {item["name"] for item in payload["dbs"]}
    assert names == {"market", "sinaFinancialNews"}
    for item in payload["dbs"]:
        assert item["schema_version"]


def test_dbs_does_not_expose_scheduler(client: TestClient) -> None:
    payload = client.get("/api/sync/dbs").json()

    assert all(item["name"] != "scheduler" for item in payload["dbs"])
    assert client.get("/api/sync/scheduler/manifest").status_code == 404


# ------------------------------------------------------------------ manifest


def test_manifest_returns_handshake_fields(client: TestClient) -> None:
    payload = client.get("/api/sync/market/manifest").json()

    assert {"schema_version", "version", "warnings", "tables"} <= set(payload)
    bars = payload["tables"]["daily_bars"]
    assert {"count", "watermark", "pk", "columns"} <= set(bars)


def test_manifest_unregistered_db_returns_404(client: TestClient) -> None:
    response = client.get("/api/sync/nope/manifest")

    assert response.status_code == 404
    assert "未注册" in response.json()["detail"]


def test_manifest_missing_db_returns_503(tmp_path: Path) -> None:
    client = _make_client(tmp_path / "missing.db", make_sina_db(tmp_path))

    response = client.get("/api/sync/market/manifest")

    assert response.status_code == 503
    assert "market" in response.json()["detail"]


# --------------------------------------------------------------------- delta


def test_delta_returns_consistent_slice(client: TestClient) -> None:
    response = client.get("/api/sync/market/delta", params={"daily_bars": "2026-01-10"})

    assert response.status_code == 200
    payload = response.json()
    assert payload["version"]
    dates = {row["date"] for row in payload["tables"]["daily_bars"]["rows"]}
    assert dates == {"2026-01-05", "2026-01-09", "2026-01-10"}


def test_delta_unknown_table_returns_422(client: TestClient) -> None:
    response = client.get("/api/sync/market/delta", params={"not_a_table": "1"})

    assert response.status_code == 422
    assert "未注册的表名" in response.json()["detail"]


def test_delta_invalid_watermark_returns_422(client: TestClient) -> None:
    bad_date = client.get("/api/sync/market/delta", params={"daily_bars": "not-a-date"})
    assert bad_date.status_code == 422

    bad_int = client.get("/api/sync/sinaFinancialNews/delta", params={"sf_news": "abc"})
    assert bad_int.status_code == 422


def test_delta_unregistered_db_returns_404(client: TestClient) -> None:
    assert client.get("/api/sync/scheduler/delta").status_code == 404


def test_delta_missing_db_returns_503(tmp_path: Path) -> None:
    client = _make_client(tmp_path / "missing.db", make_sina_db(tmp_path))

    response = client.get("/api/sync/market/delta", params={"daily_bars": "2026-01-10"})

    assert response.status_code == 503


# ------------------------------------------------------------------ snapshot


def test_snapshot_streams_valid_sqlite_and_cleans_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    market_db = make_market_db(tmp_path)
    plan = MarketSyncPlan(market_db)
    captured: list[Path] = []
    original = plan.snapshot

    def tracked() -> Path:
        path = original()
        captured.append(path)
        return path

    monkeypatch.setattr(plan, "snapshot", tracked)
    app = FastAPI()
    app.include_router(create_sync_router({"market": plan}))
    client = TestClient(app)

    response = client.get("/api/sync/market/snapshot")

    assert response.status_code == 200
    saved = tmp_path / "download.db"
    saved.write_bytes(response.content)
    conn = sqlite3.connect(saved)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 4
    finally:
        conn.close()
    assert captured and not captured[0].exists()  # BackgroundTask 已清理


def test_snapshot_missing_db_returns_503(tmp_path: Path) -> None:
    client = _make_client(tmp_path / "missing.db", make_sina_db(tmp_path))

    response = client.get("/api/sync/market/snapshot")

    assert response.status_code == 503


def test_snapshot_unregistered_db_returns_404(client: TestClient) -> None:
    assert client.get("/api/sync/scheduler/snapshot").status_code == 404


# ------------------------------------------------------------------ 并发安全


def test_concurrent_requests_do_not_reset_connections(client: TestClient) -> None:
    def one_turn(i: int) -> int:
        if i % 3 == 0:
            return client.get("/api/sync/market/manifest").status_code
        if i % 3 == 1:
            return client.get(
                "/api/sync/sinaFinancialNews/delta", params={"sf_news": "1"}
            ).status_code
        return client.get("/api/sync/sinaFinancialNews/snapshot").status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        statuses = list(pool.map(one_turn, range(18)))

    assert statuses == [200] * 18
