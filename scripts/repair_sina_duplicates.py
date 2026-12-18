"""清理新浪快讯的重复、空正文与空名标签，并创建 sina_id 唯一索引。

默认只预览（dry-run），不修改数据库；加 ``--apply`` 才写入，并在写入前
自动创建带时间戳的备份。执行前请先停止调度进程。

用法：
    uv run --project src/backend python scripts/repair_sina_duplicates.py --db data/various_data_dev.db
    uv run --project src/backend python scripts/repair_sina_duplicates.py --db data/various_data_dev.db --apply
"""

from __future__ import annotations

import argparse
import sqlite3
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parent.parent / "data" / "various_data_dev.db"
UNIQUE_INDEX = "idx_sf_news_sina_id"

MOVE_LINKS_SQL = """
INSERT INTO sf_news_tag (left_id, right_id)
SELECT DISTINCT k.keep_id, nt.right_id
FROM sf_news_tag nt
JOIN sf_news n ON n.id = nt.left_id
JOIN dup_keeper k ON k.sina_id = n.sina_id
WHERE nt.left_id <> k.keep_id
  AND NOT EXISTS (
      SELECT 1 FROM sf_news_tag x
      WHERE x.left_id = k.keep_id AND x.right_id = nt.right_id
  )
"""

DELETE_DUPLICATE_LINKS_SQL = """
DELETE FROM sf_news_tag
WHERE left_id IN (
    SELECT n.id FROM sf_news n
    JOIN dup_keeper k ON k.sina_id = n.sina_id
    WHERE n.id <> k.keep_id
)
"""

DELETE_DUPLICATE_NEWS_SQL = """
DELETE FROM sf_news
WHERE id IN (
    SELECT n.id FROM sf_news n
    JOIN dup_keeper k ON k.sina_id = n.sina_id
    WHERE n.id <> k.keep_id
)
"""

DELETE_EMPTY_CONTENT_LINKS_SQL = """
DELETE FROM sf_news_tag
WHERE left_id IN (SELECT id FROM sf_news WHERE content IS NULL OR TRIM(content) = '')
"""

DELETE_EMPTY_CONTENT_SQL = """
DELETE FROM sf_news WHERE content IS NULL OR TRIM(content) = ''
"""

DELETE_NULL_TAG_LINKS_SQL = """
DELETE FROM sf_news_tag
WHERE right_id IN (SELECT id FROM sf_tag WHERE name IS NULL)
"""

DELETE_NULL_TAGS_SQL = """
DELETE FROM sf_tag WHERE name IS NULL
"""

DELETE_ORPHAN_LINKS_SQL = """
DELETE FROM sf_news_tag
WHERE left_id NOT IN (SELECT id FROM sf_news)
   OR right_id NOT IN (SELECT id FROM sf_tag)
"""

CREATE_UNIQUE_INDEX_SQL = (
    f"CREATE UNIQUE INDEX IF NOT EXISTS {UNIQUE_INDEX} ON sf_news (sina_id)"
)


@dataclass(frozen=True)
class Stats:
    duplicate_groups: int
    duplicate_rows: int
    null_sina_id: int
    links_to_move: int
    links_to_delete: int
    empty_content: int
    null_name_tags: int
    orphan_links: int
    unique_index: bool

    def lines(self) -> list[str]:
        return [
            f"重复 sina_id 组数: {self.duplicate_groups}",
            f"多余快讯行数: {self.duplicate_rows}",
            f"sina_id 为空: {self.null_sina_id}",
            f"待迁移关联: {self.links_to_move}",
            f"待删除重复关联: {self.links_to_delete}",
            f"空正文记录: {self.empty_content}",
            f"空名标签: {self.null_name_tags}",
            f"孤儿关联: {self.orphan_links}",
            f"唯一索引已存在: {'是' if self.unique_index else '否'}",
        ]


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _index_columns(conn: sqlite3.Connection, name: str) -> list[str | None]:
    quoted = _quote_identifier(name)
    return [row[2] for row in conn.execute(f"PRAGMA index_info({quoted})")]


def _unique_sina_index_names(conn: sqlite3.Connection) -> list[str]:
    """返回真正约束单列 sina_id 且非部分索引的唯一索引。"""

    names: list[str] = []
    for row in conn.execute("PRAGMA index_list(sf_news)"):
        if not row[2] or row[4]:
            continue
        if _index_columns(conn, row[1]) == ["sina_id"]:
            names.append(row[1])
    return names


def has_unique_sina_index(conn: sqlite3.Connection) -> bool:
    return bool(_unique_sina_index_names(conn))


def ensure_unique_sina_index(conn: sqlite3.Connection) -> None:
    """移除占用同名的无效索引；已有其他有效唯一索引时不重复创建。"""

    named = next(
        (
            row
            for row in conn.execute("PRAGMA index_list(sf_news)")
            if row[1] == UNIQUE_INDEX
        ),
        None,
    )
    named_is_valid = (
        named is not None
        and bool(named[2])
        and not named[4]
        and _index_columns(conn, UNIQUE_INDEX) == ["sina_id"]
    )
    if named is not None and not named_is_valid:
        conn.execute(f"DROP INDEX {_quote_identifier(UNIQUE_INDEX)}")

    if _unique_sina_index_names(conn):
        return
    conn.execute(CREATE_UNIQUE_INDEX_SQL)


def needs_repair(stats: Stats) -> bool:
    return (
        stats.duplicate_groups > 0
        or stats.empty_content > 0
        or stats.null_name_tags > 0
        or stats.orphan_links > 0
        or not stats.unique_index
    )


def _load_duplicates(conn: sqlite3.Connection):
    """读取重复组涉及的所有快讯行与关联，数据量只有几千行。"""

    rows = conn.execute(
        """
        SELECT n.sina_id, n.id,
               COALESCE(length(n.content), 0) AS content_len,
               CASE WHEN n.content IS NOT NULL AND TRIM(n.content) <> '' THEN 1 ELSE 0 END
                   AS has_content
        FROM sf_news n
        JOIN (
            SELECT sina_id FROM sf_news
            WHERE sina_id IS NOT NULL
            GROUP BY sina_id HAVING COUNT(*) > 1
        ) d ON d.sina_id = n.sina_id
        """
    ).fetchall()
    links = conn.execute(
        """
        SELECT n.sina_id, nt.left_id, nt.right_id
        FROM sf_news_tag nt
        JOIN sf_news n ON n.id = nt.left_id
        JOIN (
            SELECT sina_id FROM sf_news
            WHERE sina_id IS NOT NULL
            GROUP BY sina_id HAVING COUNT(*) > 1
        ) d ON d.sina_id = n.sina_id
        """
    ).fetchall()
    return rows, links


def _keeper_map(rows, links) -> dict[int, int]:
    """按「有效正文 → 正文最长 → 关联最多 → id 最小」选保留行。"""

    link_counts = Counter(row["left_id"] for row in links)
    keepers: dict[int, int] = {}
    scores: dict[int, tuple[int, int, int, int]] = {}
    for row in rows:
        sina_id, news_id = row["sina_id"], row["id"]
        score = (
            row["has_content"],
            row["content_len"],
            link_counts.get(news_id, 0),
            -news_id,
        )
        if sina_id not in scores or score > scores[sina_id]:
            scores[sina_id] = score
            keepers[sina_id] = news_id
    return keepers


def _link_counts(keepers: dict[int, int], links) -> tuple[int, int]:
    pairs = {(row["left_id"], row["right_id"]) for row in links}
    move_pairs: set[tuple[int, int]] = set()
    delete = 0
    for row in links:
        keeper = keepers[row["sina_id"]]
        if row["left_id"] == keeper:
            continue
        delete += 1
        target = (keeper, row["right_id"])
        if target not in pairs:
            move_pairs.add(target)
    return len(move_pairs), delete


def collect_stats(conn: sqlite3.Connection) -> Stats:
    groups = conn.execute(
        "SELECT COUNT(*) FROM ("
        "SELECT sina_id FROM sf_news WHERE sina_id IS NOT NULL"
        " GROUP BY sina_id HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    rows = conn.execute(
        "SELECT COALESCE(SUM(n) - COUNT(*), 0) FROM ("
        "SELECT COUNT(*) AS n FROM sf_news WHERE sina_id IS NOT NULL"
        " GROUP BY sina_id HAVING COUNT(*) > 1)"
    ).fetchone()[0]
    dup_rows, links = _load_duplicates(conn)
    keepers = _keeper_map(dup_rows, links)
    links_to_move, links_to_delete = _link_counts(keepers, links)
    empty = conn.execute(
        "SELECT COUNT(*) FROM sf_news WHERE content IS NULL OR TRIM(content) = ''"
    ).fetchone()[0]
    null_sina = conn.execute(
        "SELECT COUNT(*) FROM sf_news WHERE sina_id IS NULL"
    ).fetchone()[0]
    null_tags = conn.execute("SELECT COUNT(*) FROM sf_tag WHERE name IS NULL").fetchone()[0]
    orphans = conn.execute(
        "SELECT COUNT(*) FROM sf_news_tag"
        " WHERE left_id NOT IN (SELECT id FROM sf_news)"
        "    OR right_id NOT IN (SELECT id FROM sf_tag)"
    ).fetchone()[0]
    return Stats(
        duplicate_groups=int(groups),
        duplicate_rows=int(rows),
        null_sina_id=int(null_sina),
        links_to_move=links_to_move,
        links_to_delete=links_to_delete,
        empty_content=int(empty),
        null_name_tags=int(null_tags),
        orphan_links=int(orphans),
        unique_index=has_unique_sina_index(conn),
    )


def make_backup(path: Path) -> Path:
    """用 SQLite 备份 API 创建一致性快照，返回备份文件路径。"""

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.stem}.backup-{stamp}{path.suffix}")
    source = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    destination = sqlite3.connect(target)
    try:
        source.backup(destination)
    finally:
        destination.close()
        source.close()
    return target


def apply_repair(conn: sqlite3.Connection) -> dict[str, int]:
    """执行清洗并创建唯一索引，返回各步骤影响行数。"""

    affected: dict[str, int] = {}
    conn.execute("BEGIN IMMEDIATE")
    try:
        null_sina = conn.execute(
            "SELECT COUNT(*) FROM sf_news WHERE sina_id IS NULL"
        ).fetchone()[0]
        if null_sina:
            raise ValueError(
                f"存在 {null_sina} 条 sina_id 为空的快讯，"
                "无法自动选择保留行或创建唯一索引；请先人工补齐或删除。"
            )

        dup_rows, links = _load_duplicates(conn)
        keepers = _keeper_map(dup_rows, links)
        conn.execute(
            "CREATE TEMP TABLE dup_keeper"
            " (sina_id INTEGER PRIMARY KEY, keep_id INTEGER NOT NULL)"
        )
        conn.executemany(
            "INSERT INTO dup_keeper (sina_id, keep_id) VALUES (?, ?)", keepers.items()
        )
        affected["moved_links"] = conn.execute(MOVE_LINKS_SQL).rowcount
        affected["duplicate_links"] = conn.execute(DELETE_DUPLICATE_LINKS_SQL).rowcount
        affected["duplicate_news"] = conn.execute(DELETE_DUPLICATE_NEWS_SQL).rowcount
        conn.execute("DROP TABLE dup_keeper")

        affected["empty_content_links"] = conn.execute(DELETE_EMPTY_CONTENT_LINKS_SQL).rowcount
        affected["empty_content"] = conn.execute(DELETE_EMPTY_CONTENT_SQL).rowcount
        affected["null_tag_links"] = conn.execute(DELETE_NULL_TAG_LINKS_SQL).rowcount
        affected["null_tags"] = conn.execute(DELETE_NULL_TAGS_SQL).rowcount
        affected["orphan_links"] = conn.execute(DELETE_ORPHAN_LINKS_SQL).rowcount

        ensure_unique_sina_index(conn)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    return affected


def main() -> int:
    parser = argparse.ArgumentParser(description="清理新浪快讯重复与空数据并创建唯一索引")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="业务库路径")
    parser.add_argument("--apply", action="store_true", help="真正写入（默认只预览）")
    args = parser.parse_args()

    path = Path(args.db).expanduser()
    if not path.exists():
        print(f"业务库不存在: {path}")
        return 1

    if not args.apply:
        conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            stats = collect_stats(conn)
        finally:
            conn.close()
        print(f"[dry-run] {path}")
        for line in stats.lines():
            print(f"  {line}")
        if stats.null_sina_id:
            print("注意：sina_id 为空的记录需人工处理，否则 --apply 会中止。")
        print("未修改数据库。确认后加 --apply（会自动备份）；执行前请停止调度进程。")
        return 0

    reader = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
    reader.row_factory = sqlite3.Row
    try:
        before = collect_stats(reader)
    finally:
        reader.close()

    print(f"[apply] {path}")
    for line in before.lines():
        print(f"  执行前 {line}")
    if before.null_sina_id:
        print(
            f"存在 {before.null_sina_id} 条 sina_id 为空的快讯，"
            "无法自动去重或创建唯一索引。"
        )
        print("请先人工补齐或删除这些记录，再重新执行 --apply；本次未写入。")
        return 1
    if not needs_repair(before):
        print("没有需要处理的数据。")
        return 0

    backup = make_backup(path)
    print(f"[1/2] 已备份: {backup} ({backup.stat().st_size / 1024 / 1024:.1f} MB)")

    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 10000")
    try:
        try:
            affected = apply_repair(conn)
        except ValueError as exc:
            print(f"修复已中止: {exc}")
            return 1
        after = collect_stats(conn)
    finally:
        conn.close()

    print("[2/2] 清洗完成")
    for name, count in affected.items():
        print(f"  {name}: {count}")
    for line in after.lines():
        print(f"  执行后 {line}")
    if after.null_sina_id or needs_repair(after):
        print("执行后仍有未清理项，或 sina_id 唯一索引未生效，请检查上述统计。")
        return 1
    print("完成。请重跑数据检查验证 S1/S2/S4。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
