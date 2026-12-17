"""启动时数据库完整性检查测试。"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

import scheduler.main as main_module
from scheduler.config import build_config
from scheduler.db_check import DatabaseCheckResult, check_database, check_databases


def _make_valid_db(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO t (value) VALUES ('hello')")
    conn.commit()
    conn.close()


def _corrupt_db(path: Path) -> None:
    """覆盖 SQLite 文件头与数据页，制造损坏的数据库文件。"""

    data = bytearray(path.read_bytes())
    for offset in range(0, len(data), 512):
        data[offset : offset + 16] = b"\xff" * 16
    path.write_bytes(data)


def test_check_database_ok(tmp_path: Path) -> None:
    path = tmp_path / "ok.db"
    _make_valid_db(path)

    result = check_database(path, "业务库")

    assert result.ok is True
    assert result.status == "ok"
    assert result.detail == "ok"
    assert result.label == "业务库"
    assert result.path == path


def test_check_database_missing_is_skipped(tmp_path: Path) -> None:
    result = check_database(tmp_path / "missing.db", "行情库")

    assert result.ok is True
    assert result.status == "missing"


def test_check_database_detects_malformed_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.db"
    _make_valid_db(path)
    _corrupt_db(path)

    result = check_database(path, "业务库")

    assert result.ok is False
    assert result.status == "failed"
    assert "malformed" in result.detail or "not a database" in result.detail


def test_check_databases_covers_business_and_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scheduler import config as config_module

    monkeypatch.setattr(config_module, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(config_module, "LOCAL_CONFIG_PATH", tmp_path / "missing.yaml")
    config = build_config("dev")
    config.db_path.parent.mkdir(parents=True, exist_ok=True)
    _make_valid_db(config.db_path)
    _make_valid_db(config.ledger_path)

    results = check_databases(config)

    assert [item.label for item in results] == ["业务库", "调度账本"]
    assert all(item.status == "ok" for item in results)


def test_main_aborts_when_database_check_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scheduler.config import build_config as real_build_config

    def fake_build_config(mode):
        return real_build_config(mode)

    started: list[str] = []

    class FailIfCalled:
        def __init__(self, *args, **kwargs):
            started.append("store")

    monkeypatch.setattr(main_module, "build_config", fake_build_config)
    monkeypatch.setattr(main_module, "setup_logging", lambda log_dir: logging.getLogger("test-db-check"))
    monkeypatch.setattr(main_module, "ensure_databases", lambda config: [])
    monkeypatch.setattr(
        main_module,
        "check_databases",
        lambda config: [
            DatabaseCheckResult(
                label="业务库",
                path=config.db_path,
                status="failed",
                detail="sqlite3.DatabaseError: database disk image is malformed",
                duration_ms=1,
            )
        ],
    )
    monkeypatch.setattr(main_module, "Store", FailIfCalled)
    monkeypatch.setattr(main_module, "Runner", FailIfCalled)

    exit_code = main_module.main(["--mode", "dev"])

    assert exit_code == 1
    assert started == []


def test_check_database_logs_start_before_result(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "ok.db"
    _make_valid_db(path)

    with caplog.at_level(logging.INFO, logger="scheduler"):
        result = check_database(path, "业务库")

    assert result.ok is True
    messages = [record.getMessage() for record in caplog.records]
    assert any("业务库" in m and "开始 quick_check" in m for m in messages)
