"""新浪快讯写入去重与补跑测试。"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from scheduler.lib import db as bizdb
from scheduler.lib.tasklock import exclusive_lock
from scheduler.tasks import sina_news


def make_conn(path: Path):
    conn = bizdb.connect_business_db(path)
    bizdb.ensure_schema(conn)
    return conn


def feed(sina_id: int = 10, create_time: str = "2026-01-01 00:00:00") -> dict:
    return {
        "id": str(sina_id),
        "create_time": create_time,
        "rich_text": "正文",
        "docurl": f"https://example.com/{sina_id}",
        "tag": [{"name": "宏观", "id": "1"}],
    }


def make_feed(ids: list[int]) -> dict:
    return {"min_id": min(ids), "list": [feed(i) for i in ids]}


def patch_fetch(monkeypatch, latest_ids: list[int], pages: dict[int, list[int]], fail_on_id=None):
    requested: list[int | None] = []

    def fake_fetch(params):
        rid = params.get("id")
        requested.append(rid)
        if fail_on_id is not None and rid == fail_on_id:
            raise sina_news.SinaFeedError("模拟请求失败")
        if rid is None:
            return make_feed(latest_ids)
        return make_feed(pages[rid])

    monkeypatch.setattr(sina_news, "_fetch", fake_fetch)
    monkeypatch.setattr(sina_news.time, "sleep", lambda _seconds: None)
    return requested


def seed(conn, sina_id: int, create_time: int = 0) -> None:
    bizdb.insert_news(
        conn,
        sina_id=sina_id,
        create_time=create_time,
        content="旧数据",
        url="https://example.com/old",
    )
    conn.commit()


def stored_ids(conn) -> set[int]:
    rows = conn.execute("SELECT sina_id FROM sf_news").fetchall()
    return {int(row["sina_id"]) for row in rows}


def backfill_state(conn) -> tuple[str | None, str | None]:
    return (
        bizdb.get_app_state(conn, sina_news.BACKFILL_CURSOR),
        bizdb.get_app_state(conn, sina_news.BACKFILL_TARGET),
    )


def test_insert_feeds_dedupes_within_batch(tmp_path: Path) -> None:
    conn = make_conn(tmp_path / "biz.db")

    assert sina_news._insert_feeds(conn, [feed(), feed()]) == 1
    conn.commit()

    assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sf_tag").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sf_news_tag").fetchone()[0] == 1
    conn.close()


def test_insert_feeds_skips_tags_when_insert_ignored(tmp_path: Path, monkeypatch) -> None:
    conn = make_conn(tmp_path / "biz.db")
    assert sina_news._insert_feeds(conn, [feed()]) == 1
    conn.commit()

    # 模拟并发：另一个写入方已提交，本进程查库时尚未看到。
    monkeypatch.setattr(sina_news.db, "get_existing_sina_ids", lambda conn, ids: set())
    assert sina_news._insert_feeds(conn, [feed()]) == 0
    conn.commit()

    assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM sf_news_tag").fetchone()[0] == 1
    conn.close()


def test_run_without_gap_only_writes_latest_page(tmp_path: Path, monkeypatch) -> None:
    conn = make_conn(tmp_path / "biz.db")
    seed(conn, 50)

    requested = patch_fetch(monkeypatch, latest_ids=[60, 55, 50], pages={})
    sina_news.run(SimpleNamespace(db_path=tmp_path / "biz.db"))

    assert requested == [None]
    assert stored_ids(conn) == {50, 55, 60}
    assert backfill_state(conn) == (None, None)
    conn.close()


def test_run_backfills_gap_and_clears_state(tmp_path: Path, monkeypatch) -> None:
    conn = make_conn(tmp_path / "biz.db")
    seed(conn, 10)

    requested = patch_fetch(
        monkeypatch,
        latest_ids=[40, 35, 30],
        pages={30: [25, 20, 15], 15: [10, 5]},
    )
    sina_news.run(SimpleNamespace(db_path=tmp_path / "biz.db"))

    assert requested == [None, 30, 15]
    assert stored_ids(conn) == {5, 10, 15, 20, 25, 30, 35, 40}
    assert backfill_state(conn) == (None, None)
    conn.close()


def test_run_stops_at_page_limit_and_resumes(tmp_path: Path, monkeypatch) -> None:
    conn = make_conn(tmp_path / "biz.db")
    seed(conn, 1)
    path = tmp_path / "biz.db"

    pages = {
        100: [95, 90],
        90: [85, 80],
        80: [75, 70],
        70: [5, 1],
    }
    requested = patch_fetch(monkeypatch, latest_ids=[110, 105, 100], pages=pages)
    monkeypatch.setattr(sina_news, "MAX_BACKFILL_PAGES", 2)

    sina_news.run(SimpleNamespace(db_path=path))

    # 单次只补了 2 页，游标停在 80
    assert requested == [None, 100, 90]
    assert backfill_state(conn) == ("80", "1")
    assert stored_ids(conn) == {1, 80, 85, 90, 95, 100, 105, 110}

    # 下一次运行继续从游标推进；此时允许补更多页
    monkeypatch.setattr(sina_news, "MAX_BACKFILL_PAGES", 10)
    sina_news.run(SimpleNamespace(db_path=path))

    assert backfill_state(conn) == (None, None)
    assert stored_ids(conn) == {1, 5, 70, 75, 80, 85, 90, 95, 100, 105, 110}
    conn.close()


def test_run_keeps_progress_when_backfill_request_fails(tmp_path: Path, monkeypatch) -> None:
    conn = make_conn(tmp_path / "biz.db")
    seed(conn, 1)
    path = tmp_path / "biz.db"

    patch_fetch(
        monkeypatch,
        latest_ids=[300, 200],
        pages={200: [150, 100], 100: [50, 1]},
        fail_on_id=100,
    )

    with pytest.raises(sina_news.SinaFeedError):
        sina_news.run(SimpleNamespace(db_path=path))

    # 失败前成功的页已提交，游标停在 100
    assert stored_ids(conn) == {1, 100, 150, 200, 300}
    assert backfill_state(conn) == ("100", "1")

    # 恢复后从游标继续
    patch_fetch(
        monkeypatch,
        latest_ids=[300, 200],
        pages={100: [50, 1]},
    )
    sina_news.run(SimpleNamespace(db_path=path))

    assert stored_ids(conn) == {1, 50, 100, 150, 200, 300}
    assert backfill_state(conn) == (None, None)
    conn.close()


def test_run_clears_state_when_feed_reaches_beginning(
    tmp_path: Path, monkeypatch
) -> None:
    """接口不再返回更旧数据时应正常结束，而不是每轮失败告警。"""

    conn = make_conn(tmp_path / "biz.db")
    seed(conn, 1)
    path = tmp_path / "biz.db"

    # 第二次请求返回的 min_id 与游标相同，模拟已到接口可回溯的最旧位置
    requested = patch_fetch(
        monkeypatch,
        latest_ids=[300, 200],
        pages={200: [100, 50], 50: [50, 1]},
    )

    sina_news.run(SimpleNamespace(db_path=path))

    assert requested == [None, 200, 50]
    assert stored_ids(conn) == {1, 50, 100, 200, 300}
    assert backfill_state(conn) == (None, None)
    conn.close()


def test_run_skips_when_another_instance_holds_lock(tmp_path: Path, monkeypatch) -> None:
    conn = make_conn(tmp_path / "biz.db")
    seed(conn, 1)
    path = tmp_path / "biz.db"
    requested = patch_fetch(monkeypatch, latest_ids=[60, 55, 1], pages={})

    # 模拟另一个进程（定时任务或手动 run-once）正在执行
    with exclusive_lock(path.parent / sina_news.LOCK_FILE_NAME):
        sina_news.run(SimpleNamespace(db_path=path))

    assert requested == []
    assert stored_ids(conn) == {1}

    # 锁释放后可以正常执行
    sina_news.run(SimpleNamespace(db_path=path))
    assert requested == [None]
    assert stored_ids(conn) == {1, 55, 60}
    conn.close()


def test_run_moves_cursor_back_when_new_gap_appears(tmp_path: Path, monkeypatch) -> None:
    conn = make_conn(tmp_path / "biz.db")
    seed(conn, 1)
    path = tmp_path / "biz.db"
    monkeypatch.setattr(sina_news, "MAX_BACKFILL_PAGES", 1)

    patch_fetch(monkeypatch, latest_ids=[300, 200], pages={200: [150, 100]})
    sina_news.run(SimpleNamespace(db_path=path))
    assert backfill_state(conn) == ("100", "1")

    # 补跑期间新增超过一页（最新页 min_id=600 与库内 300 之间出现新缺口）
    requested = patch_fetch(monkeypatch, latest_ids=[800, 700, 600], pages={600: [550, 500]})
    sina_news.run(SimpleNamespace(db_path=path))

    assert requested == [None, 600]
    assert backfill_state(conn) == ("500", "1")
    conn.close()


def test_run_detects_gap_inside_db(tmp_path: Path, monkeypatch) -> None:
    """水位已被旧逻辑推到最新、最新页与水位衔接时，仍应通过库内时间断层找回缺口。"""

    conn = make_conn(tmp_path / "biz.db")
    path = tmp_path / "biz.db"
    fmt = "%Y-%m-%d %H:%M:%S"
    old_dt = (datetime.now() - timedelta(days=5)).replace(microsecond=0)
    new_dt = old_dt + timedelta(hours=10)
    seed(conn, 100, int(old_dt.timestamp() * 1000))
    seed(conn, 300, int(new_dt.timestamp() * 1000))

    requested: list[int | None] = []

    def fake_fetch(params):
        rid = params.get("id")
        requested.append(rid)
        if rid is None:
            return {
                "min_id": 300,
                "list": [feed(400, new_dt.strftime(fmt)), feed(300, new_dt.strftime(fmt))],
            }
        if rid == 300:
            return {
                "min_id": 50,
                "list": [feed(90, new_dt.strftime(fmt)), feed(50, new_dt.strftime(fmt))],
            }
        raise AssertionError(f"未预期的请求 id: {rid}")

    monkeypatch.setattr(sina_news, "_fetch", fake_fetch)
    monkeypatch.setattr(sina_news.time, "sleep", lambda _s: None)

    sina_news.run(SimpleNamespace(db_path=path))

    assert requested == [None, 300]
    assert stored_ids(conn) == {50, 90, 100, 300, 400}
    assert backfill_state(conn) == (None, None)
    conn.close()


def test_run_ignores_gap_below_exhausted_floor(tmp_path: Path, monkeypatch) -> None:
    """断层下界低于接口可回溯位置时不应重复触发补跑。"""

    conn = make_conn(tmp_path / "biz.db")
    path = tmp_path / "biz.db"
    fmt = "%Y-%m-%d %H:%M:%S"
    old_dt = (datetime.now() - timedelta(days=5)).replace(microsecond=0)
    new_dt = old_dt + timedelta(hours=10)
    seed(conn, 100, int(old_dt.timestamp() * 1000))
    seed(conn, 300, int(new_dt.timestamp() * 1000))
    bizdb.set_app_state(conn, sina_news.BACKFILL_FLOOR, "200")
    conn.commit()

    requested: list[int | None] = []

    def fake_fetch(params):
        requested.append(params.get("id"))
        return {
            "min_id": 300,
            "list": [feed(400, new_dt.strftime(fmt)), feed(300, new_dt.strftime(fmt))],
        }

    monkeypatch.setattr(sina_news, "_fetch", fake_fetch)
    monkeypatch.setattr(sina_news.time, "sleep", lambda _s: None)

    sina_news.run(SimpleNamespace(db_path=path))

    assert requested == [None]
    assert backfill_state(conn) == (None, None)
    assert bizdb.get_app_state(conn, sina_news.BACKFILL_FLOOR) == "200"
    conn.close()
