"""市场数据库结构：建表、迁移、连接。

库文件默认位于 ``data/history/market.db``，包含：
  - stock_master：标的在册信息
  - daily_bars：原始不复权日线（主键 code + date）
  - corporate_actions：每股口径公司行为（主键 code + ex_date）
  - pipeline_progress：断点续跑标记
  - meta：数据版本/刷新时间/质量告警
  - validation_log：数据校验记录
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

SCHEMA_VERSION = "4"

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS stock_master (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL DEFAULT '',
    exchange    TEXT NOT NULL DEFAULT '',
    board       TEXT NOT NULL DEFAULT '',
    list_date   TEXT,
    delist_date TEXT,
    source      TEXT NOT NULL DEFAULT '',
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_bars (
    code   TEXT NOT NULL,
    date   TEXT NOT NULL,
    open   REAL NOT NULL,
    high   REAL NOT NULL,
    low    REAL NOT NULL,
    close  REAL NOT NULL,
    volume REAL,
    amount REAL,
    source TEXT NOT NULL,
    PRIMARY KEY (code, date)
);

CREATE INDEX IF NOT EXISTS idx_daily_bars_code_date ON daily_bars (code, date);

CREATE TABLE IF NOT EXISTS corporate_actions (
    code             TEXT NOT NULL,
    ex_date          TEXT NOT NULL,
    cash_per_share   REAL NOT NULL DEFAULT 0,
    share_per_share  REAL NOT NULL DEFAULT 0,
    rights_per_share REAL NOT NULL DEFAULT 0,
    rights_price     REAL NOT NULL DEFAULT 0,
    kind             TEXT NOT NULL,
    source           TEXT NOT NULL,
    fetched_at       TEXT NOT NULL,
    PRIMARY KEY (code, ex_date)
);

CREATE INDEX IF NOT EXISTS idx_ca_code_date ON corporate_actions (code, ex_date);

CREATE TABLE IF NOT EXISTS pipeline_progress (
    code            TEXT PRIMARY KEY,
    covered_through TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);


"""


def resolve_db_path(db: str | Path | None = None) -> Path:
    """确定 market.db 路径。

    优先级：显式 db > 项目根 data/history/market.db。
    """
    if db is not None:
        return Path(db)
    # schema.py -> daily_kline -> tasks -> scheduler -> backend -> src -> repo_root
    repo_root = Path(__file__).resolve().parents[5]
    return repo_root / "data" / "history" / "market.db"


def _migrate_bars_to_daily_bars(conn: sqlite3.Connection) -> None:
    """把旧 bars 表无损迁移为 daily_bars。"""
    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    if "bars" not in tables:
        return

    if "daily_bars" in tables:
        legacy_rows = conn.execute("SELECT COUNT(*) FROM bars").fetchone()[0]
        if legacy_rows:
            raise ValueError(
                "数据库同时存在 bars 与 daily_bars，且 bars 非空；"
                "请人工确认后迁移"
            )
        conn.execute("DROP TABLE bars")
        conn.execute("DROP INDEX IF EXISTS idx_bars_code_date")
        conn.commit()
        return

    conn.execute("ALTER TABLE bars RENAME TO daily_bars")
    conn.execute("DROP INDEX IF EXISTS idx_bars_code_date")
    conn.commit()


def _migrate_pipeline_progress(conn: sqlite3.Connection) -> None:
    """旧版断点表按 run_id 记录，改为按 code 记录后直接重建。"""
    columns = {
        row[1]
        for row in conn.execute("PRAGMA table_info(pipeline_progress)").fetchall()
    }
    if columns and "covered_through" not in columns:
        conn.execute("DROP TABLE pipeline_progress")
        conn.commit()


def ensure_schema(conn: sqlite3.Connection) -> None:
    """幂等建表、迁移旧表并写入 schema 版本。"""
    _migrate_bars_to_daily_bars(conn)
    _migrate_pipeline_progress(conn)
    conn.executescript(SCHEMA_SQL)
    conn.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (SCHEMA_VERSION,),
    )
    conn.commit()


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    """打开（必要时创建）数据库并确保结构存在。"""
    path = resolve_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    ensure_schema(conn)
    return conn