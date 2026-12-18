"""唯一约束、冲突写入与修复脚本测试。"""

from __future__ import annotations

import importlib.util
import runpy
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from scheduler.lib import db as bizdb

REPO_ROOT = Path(__file__).resolve().parents[1]


def load_repair_module():
    spec = importlib.util.spec_from_file_location(
        "repair_sina_duplicates", REPO_ROOT / "scripts" / "repair_sina_duplicates.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_deploy_package_includes_repair_script() -> None:
    build = runpy.run_path(str(REPO_ROOT / "deploy" / "build_zip.py"))
    assert "scripts/repair_sina_duplicates.py" in build["INCLUDE_PATHS"]


LEGACY_SCHEMA = """
CREATE TABLE sf_news (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sina_id INTEGER,
    create_time INTEGER NOT NULL,
    content VARCHAR,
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


def make_legacy_db(path: Path):
    conn = bizdb.connect_business_db(path)
    conn.executescript(LEGACY_SCHEMA)
    return conn


def test_new_schema_rejects_duplicate_sina_id(tmp_path: Path) -> None:
    conn = bizdb.connect_business_db(tmp_path / "biz.db")
    bizdb.ensure_schema(conn)

    first = bizdb.insert_news(conn, 1, 1, "正文", "https://example.com/1")
    second = bizdb.insert_news(conn, 1, 2, "另一个正文", "https://example.com/2")
    conn.commit()

    assert first is not None
    assert second is None
    assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    conn.close()


def test_two_connections_do_not_duplicate(tmp_path: Path) -> None:
    path = tmp_path / "biz.db"
    writer = bizdb.connect_business_db(path)
    bizdb.ensure_schema(writer)
    assert bizdb.insert_news(writer, 7, 1, "正文", "u") is not None
    writer.commit()

    other = bizdb.connect_business_db(path)
    assert bizdb.insert_news(other, 7, 1, "正文", "u") is None
    other.commit()
    assert other.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    writer.close()
    other.close()


def test_repair_script_dedupes_and_creates_index(tmp_path: Path) -> None:
    repair = load_repair_module()
    path = tmp_path / "legacy.db"
    conn = make_legacy_db(path)

    conn.executemany(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (?, ?, ?, ?, ?, 0)",
        [
            (1, 10, 1000, "短", "u1"),
            (2, 10, 1000, "更长的正文", "u1"),
            (3, 11, 2000, "", "u3"),
        ],
    )
    conn.executemany(
        "INSERT INTO sf_tag (id, name, is_sina_tag, sina_id) VALUES (?, ?, 1, '1')",
        [(1, "宏观"), (2, None)],
    )
    conn.executemany(
        "INSERT INTO sf_news_tag (left_id, right_id) VALUES (?, ?)",
        [(2, 1), (3, 1), (3, 2)],
    )
    conn.commit()

    stats = repair.collect_stats(conn)
    assert stats.duplicate_groups == 1
    assert stats.duplicate_rows == 1
    assert stats.empty_content == 1
    assert stats.null_name_tags == 1

    affected = repair.apply_repair(conn)
    assert affected["duplicate_news"] == 1
    assert affected["empty_content"] == 1
    assert affected["null_tags"] == 1

    rows = conn.execute("SELECT id, content FROM sf_news ORDER BY id").fetchall()
    assert [(row["id"], row["content"]) for row in rows] == [(2, "更长的正文")]
    tags = conn.execute("SELECT name FROM sf_tag").fetchall()
    assert [row["name"] for row in tags] == ["宏观"]
    links = conn.execute("SELECT left_id, right_id FROM sf_news_tag").fetchall()
    assert [(row["left_id"], row["right_id"]) for row in links] == [(2, 1)]
    index = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ?",
        (repair.UNIQUE_INDEX,),
    ).fetchone()
    assert index is not None

    after = repair.collect_stats(conn)
    assert after.duplicate_groups == 0
    assert after.empty_content == 0
    assert after.null_name_tags == 0
    assert after.unique_index is True

    second = repair.apply_repair(conn)
    assert all(count == 0 for count in second.values())
    conn.close()


def test_repair_stats_reports_link_counts(tmp_path: Path) -> None:
    repair = load_repair_module()
    conn = make_legacy_db(tmp_path / "legacy.db")
    conn.executemany(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (?, 20, 1000, ?, 'u', 0)",
        [(10, "短"), (11, "更长的正文")],
    )
    conn.executemany(
        "INSERT INTO sf_tag (id, name, is_sina_tag, sina_id) VALUES (?, ?, 1, '1')",
        [(1, "宏观"), (2, "策略"), (3, "行业")],
    )
    conn.executemany(
        "INSERT INTO sf_news_tag (left_id, right_id) VALUES (?, ?)",
        [(10, 1), (10, 2), (11, 3)],
    )
    conn.commit()

    stats = repair.collect_stats(conn)
    assert stats.duplicate_groups == 1
    assert stats.duplicate_rows == 1
    assert stats.links_to_move == 2
    assert stats.links_to_delete == 2
    conn.close()


def test_make_backup_creates_snapshot(tmp_path: Path) -> None:
    repair = load_repair_module()
    path = tmp_path / "legacy.db"
    conn = make_legacy_db(path)
    conn.execute(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (1, 5, 1, '正文', 'u', 0)"
    )
    conn.commit()
    conn.close()

    backup = repair.make_backup(path)
    assert backup.exists()
    assert backup.stat().st_size > 0

    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM sf_news")
    conn.commit()
    conn.close()

    snapshot = sqlite3.connect(backup)
    assert snapshot.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    snapshot.close()


def test_apply_creates_backup_before_writing(tmp_path: Path) -> None:
    path = tmp_path / "legacy.db"
    conn = make_legacy_db(path)
    conn.executemany(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (?, 10, 1000, ?, 'u', 0)",
        [(1, "短"), (2, "更长的正文")],
    )
    conn.commit()
    conn.close()

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "repair_sina_duplicates.py"),
            "--db",
            str(path),
            "--apply",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr

    backups = list(tmp_path.glob("legacy.backup-*.db"))
    assert len(backups) == 1
    snapshot = sqlite3.connect(backups[0])
    assert snapshot.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 2
    snapshot.close()

    repaired = sqlite3.connect(path)
    assert repaired.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    repaired.close()


def test_repair_script_apply_twice_is_idempotent(tmp_path: Path) -> None:
    repair = load_repair_module()
    path = tmp_path / "legacy.db"
    conn = make_legacy_db(path)
    conn.execute(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (1, 5, 1, '正文', 'u', 0)"
    )
    conn.commit()

    repair.apply_repair(conn)
    total_before = conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0]
    repair.apply_repair(conn)
    assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == total_before
    conn.close()


def test_repair_prefers_valid_content_and_deduplicates_move_targets(tmp_path: Path) -> None:
    repair = load_repair_module()
    conn = make_legacy_db(tmp_path / "legacy.db")
    conn.executemany(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (?, 30, 1000, ?, 'u', 0)",
        [(1, None), (2, "   "), (3, "有效正文")],
    )
    conn.execute(
        "INSERT INTO sf_tag (id, name, is_sina_tag, sina_id)"
        " VALUES (1, '宏观', 1, '1')"
    )
    conn.executemany(
        "INSERT INTO sf_news_tag (left_id, right_id) VALUES (?, 1)",
        [(1,), (2,)],
    )
    conn.commit()

    stats = repair.collect_stats(conn)
    assert stats.duplicate_groups == 1
    assert stats.empty_content == 2
    assert stats.links_to_move == 1
    assert stats.links_to_delete == 2

    affected = repair.apply_repair(conn)
    assert affected["moved_links"] == 1
    assert affected["duplicate_links"] == 2
    assert affected["duplicate_news"] == 2
    rows = conn.execute("SELECT id FROM sf_news ORDER BY id").fetchall()
    assert [row["id"] for row in rows] == [3]
    links = conn.execute("SELECT left_id, right_id FROM sf_news_tag").fetchall()
    assert [(row["left_id"], row["right_id"]) for row in links] == [(3, 1)]
    conn.close()


@pytest.mark.parametrize(
    "index_sql",
    [
        "CREATE INDEX idx_sf_news_sina_id ON sf_news(sina_id)",
        "CREATE UNIQUE INDEX idx_sf_news_sina_id ON sf_news(sina_id, id)",
        "CREATE UNIQUE INDEX idx_sf_news_sina_id ON sf_news(sina_id)"
        " WHERE sina_id IS NOT NULL",
    ],
)
def test_repair_replaces_invalid_named_index(tmp_path: Path, index_sql: str) -> None:
    repair = load_repair_module()
    conn = make_legacy_db(tmp_path / "legacy.db")
    conn.execute(index_sql)
    conn.execute(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (1, 40, 1, '正文', 'u', 0)"
    )
    conn.commit()

    before = repair.collect_stats(conn)
    assert before.unique_index is False
    assert repair.needs_repair(before) is True

    repair.apply_repair(conn)
    indexes = conn.execute("PRAGMA index_list(sf_news)").fetchall()
    named = next(row for row in indexes if row[1] == repair.UNIQUE_INDEX)
    assert named[2] == 1
    assert named[4] == 0
    columns = [
        row[2]
        for row in conn.execute(
            f"PRAGMA index_info('{repair.UNIQUE_INDEX}')"
        ).fetchall()
    ]
    assert columns == ["sina_id"]
    after = repair.collect_stats(conn)
    assert after.unique_index is True
    assert repair.needs_repair(after) is False
    conn.close()


def test_existing_table_unique_constraint_counts_as_index(tmp_path: Path) -> None:
    repair = load_repair_module()
    conn = bizdb.connect_business_db(tmp_path / "biz.db")
    bizdb.ensure_schema(conn)

    stats = repair.collect_stats(conn)
    assert stats.unique_index is True
    assert repair.needs_repair(stats) is False
    conn.close()


def test_orphan_links_alone_trigger_apply(tmp_path: Path) -> None:
    repair = load_repair_module()
    path = tmp_path / "legacy.db"
    conn = make_legacy_db(path)
    conn.execute(f"CREATE UNIQUE INDEX {repair.UNIQUE_INDEX} ON sf_news(sina_id)")
    conn.execute("INSERT INTO sf_news_tag (left_id, right_id) VALUES (999, 999)")
    conn.commit()
    conn.close()

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "repair_sina_duplicates.py"),
            "--db",
            str(path),
            "--apply",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr

    repaired = sqlite3.connect(path)
    assert repaired.execute("SELECT COUNT(*) FROM sf_news_tag").fetchone()[0] == 0
    repaired.close()
    assert len(list(tmp_path.glob("legacy.backup-*.db"))) == 1


def test_null_sina_id_blocks_apply_and_cli(tmp_path: Path) -> None:
    repair = load_repair_module()
    path = tmp_path / "legacy.db"
    conn = make_legacy_db(path)
    conn.execute(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance)"
        " VALUES (1, NULL, 1, '正文', 'u', 0)"
    )
    conn.commit()

    stats = repair.collect_stats(conn)
    assert stats.null_sina_id == 1
    assert stats.duplicate_groups == 0
    with pytest.raises(ValueError, match="sina_id 为空"):
        repair.apply_repair(conn)
    assert conn.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    conn.close()

    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "repair_sina_duplicates.py"),
            "--db",
            str(path),
            "--apply",
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    assert list(tmp_path.glob("legacy.backup-*.db")) == []

    unchanged = sqlite3.connect(path)
    assert unchanged.execute("SELECT COUNT(*) FROM sf_news").fetchone()[0] == 1
    unchanged.close()
