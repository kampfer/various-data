"""新浪快讯写入去重测试。"""

from __future__ import annotations

from pathlib import Path

from scheduler.lib import db as bizdb
from scheduler.tasks import sina_news


def make_conn(path: Path):
    conn = bizdb.connect_business_db(path)
    bizdb.ensure_schema(conn)
    return conn


def feed(sina_id: int = 10) -> dict:
    return {
        "id": str(sina_id),
        "create_time": "2026-01-01 00:00:00",
        "rich_text": "正文",
        "docurl": f"https://example.com/{sina_id}",
        "tag": [{"name": "宏观", "id": "1"}],
    }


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
