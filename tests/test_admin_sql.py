"""只读 SQL 查询接口测试。"""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path

from fastapi.testclient import TestClient

import admin.sql_console as sql_console
from admin.api import AdminContext, create_app
from scheduler.config import build_config, now
from scheduler.lib import db as bizdb
from scheduler.registry import build_registry
from scheduler.store import Store


class FakeRunner:
    def wake(self) -> None:
        pass


def make_client(tmp_path: Path, db_path: Path | None = None) -> TestClient:
    config = build_config("dev")
    if db_path is not None:
        config = dataclasses.replace(config, db_path=db_path)
    context = AdminContext(
        config=config,
        store=Store(tmp_path / "ledger.db"),
        registry=build_registry(config),
        runner=FakeRunner(),
        started_at=now(),
        log_path=tmp_path / "scheduler.log",
        static_dir=tmp_path / "static",
    )
    return TestClient(create_app(context))


def make_biz_db(path: Path):
    conn = bizdb.connect_business_db(path)
    bizdb.ensure_schema(conn)
    return conn


def test_select_query(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    make_biz_db(biz_path).close()

    client = make_client(tmp_path, biz_path)
    response = client.post("/api/sql", json={"sql": "SELECT 1 AS one, 'x' AS name"})

    assert response.status_code == 200
    body = response.json()
    assert body["columns"] == ["one", "name"]
    assert body["rows"] == [[1, "x"]]
    assert body["row_count"] == 1
    assert body["truncated"] is False
    assert body["error"] is None


def test_limit_and_truncation(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    conn.execute("CREATE TABLE sample (value INTEGER)")
    conn.executemany("INSERT INTO sample (value) VALUES (?)", [(1,), (2,), (3,)])
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    body = client.post(
        "/api/sql", json={"sql": "SELECT value FROM sample ORDER BY value", "limit": 2}
    ).json()

    assert body["rows"] == [[1], [2]]
    assert body["row_count"] == 2
    assert body["truncated"] is True
    assert body["error"] is None


def test_blob_is_serializable(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    make_biz_db(biz_path).close()

    client = make_client(tmp_path, biz_path)
    body = client.post("/api/sql", json={"sql": "SELECT x'00ff' AS payload"}).json()

    assert body["rows"] == [["<blob 2 bytes>"]]


def test_rejects_non_select_statements(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    make_biz_db(biz_path).close()
    client = make_client(tmp_path, biz_path)

    statements = [
        "DELETE FROM sf_news",
        "UPDATE sf_news SET significance = 1",
        "INSERT INTO sf_news (sina_id) VALUES (1)",
        "PRAGMA table_info(sf_news)",
        "ATTACH DATABASE 'x.db' AS x",
        "CREATE TABLE demo (id INTEGER)",
        "/* comment */ UPDATE sf_news SET significance = 1",
    ]
    for sql in statements:
        response = client.post("/api/sql", json={"sql": sql})
        assert response.status_code == 400, sql
        assert "只读" in response.json()["detail"]


def test_multiple_statements_rejected(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    make_biz_db(biz_path).close()

    client = make_client(tmp_path, biz_path)
    body = client.post("/api/sql", json={"sql": "SELECT 1; SELECT 2"}).json()

    assert body["error"] is not None
    assert "one statement" in body["error"]


def test_unknown_table_returns_error(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    make_biz_db(biz_path).close()

    client = make_client(tmp_path, biz_path)
    response = client.post("/api/sql", json={"sql": "SELECT * FROM not_exists"})

    assert response.status_code == 200
    body = response.json()
    assert body["rows"] == [] and body["columns"] == []
    assert "no such table" in body["error"]


def test_missing_db_returns_error(tmp_path: Path) -> None:
    client = make_client(tmp_path, tmp_path / "missing.db")
    response = client.post("/api/sql", json={"sql": "SELECT 1"})

    assert response.status_code == 200
    assert "业务库不存在" in response.json()["error"]


def test_timeout_interrupts_query(tmp_path: Path, monkeypatch) -> None:
    biz_path = tmp_path / "biz.db"
    make_biz_db(biz_path).close()
    monkeypatch.setattr(sql_console, "SQL_TIMEOUT_SECONDS", 0.2)

    client = make_client(tmp_path, biz_path)
    sql = (
        "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x + 1 FROM c)"
        " SELECT count(*) FROM c"
    )
    body = client.post("/api/sql", json={"sql": sql}).json()

    assert body["error"] is not None
    assert "中断" in body["error"]


def test_limit_out_of_range_rejected(tmp_path: Path) -> None:
    client = make_client(tmp_path, tmp_path / "biz.db")
    assert client.post("/api/sql", json={"sql": "SELECT 1", "limit": 501}).status_code == 422


def test_query_does_not_modify_business_db(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    conn.commit()
    rows_before = conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0]
    conn.close()
    mtime_before = os.stat(biz_path).st_mtime_ns

    client = make_client(tmp_path, biz_path)
    assert client.post("/api/sql", json={"sql": "SELECT COUNT(*) AS n FROM sf_news"}).status_code == 200

    assert os.stat(biz_path).st_mtime_ns == mtime_before
    conn = bizdb.connect_business_db(biz_path)
    assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == rows_before
    conn.close()


def test_concurrent_query_returns_409(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    make_biz_db(biz_path).close()

    client = make_client(tmp_path, biz_path)
    lock = client.app.state.sql_lock
    lock.acquire()
    try:
        response = client.post("/api/sql", json={"sql": "SELECT 1"})
        assert response.status_code == 409
    finally:
        lock.release()
