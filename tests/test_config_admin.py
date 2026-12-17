"""本地配置 admin 段解析与管理服务配置测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

import scheduler.config as config_module
from scheduler.config import AdminSettings, build_config, describe_config


def _use_local(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str | None) -> None:
    path = tmp_path / "config.local.yaml"
    if content is not None:
        path.write_text(content, encoding="utf-8")
    monkeypatch.setattr(config_module, "LOCAL_CONFIG_PATH", path)


def test_admin_defaults_without_local_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use_local(monkeypatch, tmp_path, None)

    config = build_config("dev")

    assert config.admin.host == "127.0.0.1"
    assert config.admin.port == 8787
    assert config.admin.is_loopback


def test_admin_reads_local_section(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use_local(monkeypatch, tmp_path, "admin:\n  host: 0.0.0.0\n  port: 9000\n")

    config = build_config("dev")

    assert config.admin.host == "0.0.0.0"
    assert config.admin.port == 9000
    assert not config.admin.is_loopback


def test_admin_partial_section_fills_defaults(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use_local(monkeypatch, tmp_path, "admin:\n  port: 9000\n")

    config = build_config("dev")

    assert config.admin.host == "127.0.0.1"
    assert config.admin.port == 9000


def test_admin_invalid_port_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for raw in ("admin:\n  port: abc\n", "admin:\n  port: 0\n", "admin:\n  port: 70000\n"):
        _use_local(monkeypatch, tmp_path, raw)
        with pytest.raises(ValueError):
            build_config("dev")


def test_admin_non_mapping_falls_back(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use_local(monkeypatch, tmp_path, "admin: 随便写\n")

    config = build_config("dev")

    assert config.admin == AdminSettings()


def test_describe_has_no_disabled_branch(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _use_local(monkeypatch, tmp_path, None)

    config = build_config("dev")

    assert config.admin.describe() == "http://127.0.0.1:8787"
    assert "管理服务=http://127.0.0.1:8787" in describe_config(config)
    assert "已关闭" not in describe_config(config)
