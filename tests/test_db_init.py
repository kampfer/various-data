"""启动统一数据库初始化测试：缺失建库、已存在零操作。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

import scheduler.config as config_module
from scheduler.config import build_config
from scheduler.db_init import ensure_databases


def _config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(config_module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(config_module, "LOCAL_CONFIG_PATH", tmp_path / "missing.yaml")
    return build_config("dev")


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    finally:
        conn.close()


def test_all_missing_creates_three_databases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(tmp_path, monkeypatch)

    results = ensure_databases(config)

    assert [(r.label, r.created) for r in results] == [
        ("业务库", True),
        ("调度账本", True),
        ("行情库", True),
    ]
    assert {"sf_news", "sf_tag", "sf_news_tag", "app_state", "omo_repo"} <= _tables(config.db_path)
    assert {"job_run", "job_state"} <= _tables(config.ledger_path)
    market_tables = _tables(config.market_db_path)
    assert {"stock_master", "daily_bars", "corporate_actions", "meta"} <= market_tables
    conn = sqlite3.connect(config.market_db_path)
    try:
        row = conn.execute(
            "SELECT value FROM meta WHERE key='schema_version'"
        ).fetchone()
        assert row is not None and row[0] == "4"
        assert conn.execute("SELECT COUNT(*) FROM daily_bars").fetchone()[0] == 0
    finally:
        conn.close()


def test_existing_databases_untouched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(tmp_path, monkeypatch)
    ensure_databases(config)
    conn = sqlite3.connect(config.db_path)
    conn.execute(
        "INSERT INTO sf_news (id, sina_id, create_time, content, url, significance) "
        "VALUES (1, 101, 1700000000, 'x', 'u', 0)"
    )
    conn.commit()
    conn.close()
    before = {
        path: (path.read_bytes(), path.stat().st_mtime_ns)
        for path in (config.db_path, config.ledger_path, config.market_db_path)
    }

    results = ensure_databases(config)

    assert all(r.created is False for r in results)
    for path, (content, mtime) in before.items():
        assert path.read_bytes() == content
        assert path.stat().st_mtime_ns == mtime


def test_partial_missing_only_creates_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = _config(tmp_path, monkeypatch)
    ensure_databases(config)
    config.market_db_path.unlink()

    results = ensure_databases(config)

    assert [(r.label, r.created) for r in results] == [
        ("业务库", False),
        ("调度账本", False),
        ("行情库", True),
    ]
