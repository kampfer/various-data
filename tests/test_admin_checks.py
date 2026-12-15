"""数据检查接口与新浪快讯检查项的契约测试。"""

from __future__ import annotations

import dataclasses
import os
from datetime import datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient

from admin.api import AdminContext, create_app
from admin.checks import SinaNewsChecker
from scheduler.config import TZ, build_config, now
from scheduler.lib import db as bizdb
from scheduler.registry import build_registry
from scheduler.store import Store

MS_PER_HOUR = 3_600_000
MS_PER_DAY = 86_400_000
ALL_CODES = {"S1", "S2", "S3", "S4", "V1", "V3", "V5", "V8", "C2", "C3"}


class FakeRunner:
    def wake(self) -> None:
        pass


def make_client(
    tmp_path: Path, db_path: Path | None = None, checkers: list | None = None
) -> TestClient:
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
        checkers=[SinaNewsChecker()] if checkers is None else checkers,
    )
    return TestClient(create_app(context))


def make_biz_db(path: Path):
    conn = bizdb.connect_business_db(path)
    bizdb.ensure_schema(conn)
    return conn


LEGACY_SCHEMA = """
CREATE TABLE sf_news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sina_id INTEGER NOT NULL,
    create_time INTEGER NOT NULL,
    content VARCHAR NOT NULL,
    url VARCHAR NOT NULL,
    significance INTEGER NOT NULL
);
CREATE TABLE sf_tag (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name VARCHAR,
    is_sina_tag BOOLEAN NOT NULL,
    sina_id VARCHAR NOT NULL
);
CREATE TABLE sf_news_tag (
    left_id INTEGER NOT NULL,
    right_id INTEGER NOT NULL
);
"""


def make_legacy_biz_db(path: Path):
    """构造没有唯一约束的历史库，用于验证 S1。"""

    conn = bizdb.connect_business_db(path)
    conn.executescript(LEGACY_SCHEMA)
    return conn


def now_ms() -> int:
    return int(now().timestamp() * 1000)


def day_ms(day, hour: int = 10, minute: int = 0) -> int:
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=TZ).timestamp() * 1000)


def add_news(
    conn,
    sina_id: int,
    create_time: int,
    content: str = "测试正文",
    url: str | None = None,
    significance: int = 0,
) -> None:
    bizdb.insert_news(
        conn,
        sina_id=sina_id,
        create_time=create_time,
        content=content,
        url=f"https://example.com/{sina_id}" if url is None else url,
        significance=significance,
    )


def failed_codes(report: dict) -> set[str]:
    return {item["code"] for item in report["items"] if not item["passed"]}


def items_of(report: dict, code: str) -> list[dict]:
    return [item for item in report["items"] if item["code"] == code]


def test_list_checkers(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    response = client.get("/api/checks")
    assert response.status_code == 200
    items = response.json()
    assert [item["id"] for item in items] == ["sina_news"]
    assert items[0]["name"] and items[0]["description"]


def test_run_success_report_shape(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    add_news(conn, 1, now_ms())
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    response = client.post("/api/checks/sina_news/run")

    assert response.status_code == 200
    report = response.json()
    assert report["status"] == "success"
    assert report["checker"] == "sina_news"
    assert set(report["summary"]) == {"error", "warning", "info"}
    assert report["scope"]["rows"] == 1
    assert report["scope"]["latest_sina_id"] == 1
    assert report["error"] is None
    assert len(report["items"]) == 14
    assert {item["code"] for item in report["items"]} == ALL_CODES
    for item in report["items"]:
        assert item["title"] and item["description"] and item["metric"]
        assert isinstance(item["passed"], bool)


def test_unknown_checker_returns_404(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    response = client.post("/api/checks/not_exists/run")
    assert response.status_code == 404


def test_missing_business_db_returns_failed_report(tmp_path: Path) -> None:
    client = make_client(tmp_path, tmp_path / "missing.db")
    response = client.post("/api/checks/sina_news/run")

    assert response.status_code == 200
    report = response.json()
    assert report["status"] == "failed"
    assert "业务库不存在" in report["error"]
    assert report["items"] == []


def test_structure_findings(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_legacy_biz_db(biz_path)
    add_news(conn, 10, now_ms())
    add_news(conn, 10, now_ms() - 1000)  # S1 重复 sina_id
    add_news(conn, 11, now_ms(), content="")  # S2 空正文
    add_news(conn, 12, now_ms(), url="")  # 空链接不检查
    conn.commit()
    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("INSERT INTO sf_news_tag (left_id, right_id) VALUES (999999, 999999)")  # S3
    bizdb.insert_tag(conn, name="宏观", is_sina_tag=True, sina_id="1")
    bizdb.insert_tag(conn, name="宏观", is_sina_tag=True, sina_id="2")  # S4
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    report = client.post("/api/checks/sina_news/run").json()

    assert report["status"] == "success"
    found = failed_codes(report)
    assert {"S1", "S2", "S3", "S4"} <= found
    levels = {
        (item["code"], item["level"]) for item in report["items"] if not item["passed"]
    }
    assert ("S1", "error") in levels
    assert ("S2", "error") in levels
    assert ("S3", "error") in levels
    assert ("S4", "warning") in levels


def test_empty_url_is_not_checked(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    add_news(conn, 30, now_ms(), url="")
    add_news(conn, 31, now_ms(), url="   ")
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    report = client.post("/api/checks/sina_news/run").json()

    assert report["status"] == "success"
    assert all(item["passed"] for item in items_of(report, "S2"))
    assert not any(item["code"] == "V4" for item in report["items"])


def test_null_tag_names_are_not_s4(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_legacy_biz_db(biz_path)
    add_news(conn, 40, now_ms())
    bizdb.insert_tag(conn, name=None, is_sina_tag=True, sina_id="1")
    bizdb.insert_tag(conn, name=None, is_sina_tag=True, sina_id="2")
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    report = client.post("/api/checks/sina_news/run").json()

    assert "S4" not in failed_codes(report)
    assert all(item["passed"] for item in items_of(report, "S4"))


def test_semantic_findings(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    base = now_ms()
    add_news(conn, 20, base - 2 * MS_PER_DAY)
    add_news(conn, 21, base - MS_PER_DAY)
    add_news(conn, 22, base - 4 * MS_PER_DAY)  # V3 时间倒挂 3 天
    add_news(conn, 23, base + MS_PER_DAY)  # V1 未来时间
    add_news(conn, 24, 0)  # V1 非法时间
    add_news(conn, 26, base - MS_PER_HOUR, url="https://dup.example.com/x")
    add_news(conn, 27, base - MS_PER_HOUR, url="https://dup.example.com/x")  # V5
    add_news(conn, 28, base - MS_PER_HOUR, significance=-1)  # V8
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    report = client.post("/api/checks/sina_news/run").json()

    found = failed_codes(report)
    assert {"V1", "V3", "V5", "V8"} <= found
    assert "V4" not in {item["code"] for item in report["items"]}
    regress = [
        item
        for item in report["items"]
        if item["metric"] == "max_regress_hours" and not item["passed"]
    ]
    assert regress and regress[0]["value"] > 24


def test_completeness_fresh_and_continuous(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    current_hour = now_ms() // MS_PER_HOUR
    for index in range(168):
        add_news(conn, 1000 + index, (current_hour - 1 - index) * MS_PER_HOUR + 60_000)
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    report = client.post("/api/checks/sina_news/run").json()

    assert report["status"] == "success"
    assert all(item["passed"] for item in items_of(report, "C2"))
    assert "V3" not in failed_codes(report)


def test_empty_table_reports_all_items_passed(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    report = client.post("/api/checks/sina_news/run").json()

    assert report["status"] == "success"
    assert len(report["items"]) == 14
    assert failed_codes(report) == set()
    assert all(
        "无入库记录" in item["detail"]
        for code in ("C2", "C3")
        for item in items_of(report, code)
    )


def test_daily_volume_anomalies(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    today = now().astimezone(TZ).date()
    sina_id = 5000
    for offset in range(41, 0, -1):
        day = today - timedelta(days=offset)
        if day == today - timedelta(days=4):
            count = 0  # 偏低：整日无入库
        elif day == today - timedelta(days=5):
            count = 100  # 偏高：约为基线 10 条的 10 倍
        else:
            count = 10
        for index in range(count):
            add_news(conn, sina_id, day_ms(day, 10, index % 60))
            sina_id += 1
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    report = client.post("/api/checks/sina_news/run").json()

    low = next(item for item in items_of(report, "C3") if item["metric"] == "low_days")
    high = next(item for item in items_of(report, "C3") if item["metric"] == "high_days")
    assert not low["passed"] and low["value"] == 1
    assert not high["passed"] and high["value"] == 1
    assert low["threshold"] == 2
    assert high["threshold"] == 30


def test_check_does_not_modify_business_db(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    add_news(conn, 1, now_ms())
    conn.commit()
    rows_before = conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0]
    conn.close()
    mtime_before = os.stat(biz_path).st_mtime_ns

    client = make_client(tmp_path, biz_path)
    assert client.post("/api/checks/sina_news/run").status_code == 200

    assert os.stat(biz_path).st_mtime_ns == mtime_before
    conn = bizdb.connect_business_db(biz_path)
    assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == rows_before
    conn.close()


def test_concurrent_run_returns_409(tmp_path: Path) -> None:
    biz_path = tmp_path / "biz.db"
    conn = make_biz_db(biz_path)
    conn.commit()
    conn.close()

    client = make_client(tmp_path, biz_path)
    lock = client.app.state.check_locks["sina_news"]
    lock.acquire()
    try:
        response = client.post("/api/checks/sina_news/run")
        assert response.status_code == 409
    finally:
        lock.release()
