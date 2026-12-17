"""main() 装配顺序的单元测试：用假实现替换调度器与消费者。"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

import scheduler.main as main_module


class FakeRunner:
    def __init__(self, store, registry, notifier, logger, events=None):
        self.events = events

    def start(self) -> None:
        assert self.events is not None
        self.events.append("runner.start")

    def stop(self) -> None:
        assert self.events is not None
        self.events.append("runner.stop")

    def wake(self) -> None:
        pass


class FakeSpec:
    id = "sina_news"
    name = "测试任务"
    max_attempts = 3
    retry_interval_seconds = 300

    def build_trigger(self) -> object:
        return object()

    def describe(self) -> str:
        return "测试任务"


class FakeScheduler:
    def __init__(self, job_defaults=None, timezone=None, events=None):
        self.events = events

    def add_job(self, *args, **kwargs) -> None:
        pass

    def start(self) -> None:
        assert self.events is not None
        self.events.append("scheduler.start")
        raise KeyboardInterrupt

    def shutdown(self, wait: bool = False) -> None:
        assert self.events is not None
        self.events.append("scheduler.shutdown")


class FakeStore:
    def __init__(self, path):
        self.path = path

    def recover_interrupted(self, at, error):
        return 0, 0

    def cleanup(self, cutoff, at):
        return 0

    def count_pending_retries(self):
        return 0


def _patch(monkeypatch: pytest.MonkeyPatch, events: list[str], captured: dict):
    def fake_build_config(mode):
        from scheduler.config import build_config as real_build_config

        return real_build_config(mode)

    monkeypatch.setattr(main_module, "Store", FakeStore)

    def fake_ensure_databases(config):
        events.append("db_init.ensure")
        return []

    def fake_check_databases(config):
        events.append("db_check.check")
        return []

    monkeypatch.setattr(main_module, "ensure_databases", fake_ensure_databases)
    monkeypatch.setattr(main_module, "check_databases", fake_check_databases)
    monkeypatch.setattr(
        main_module, "Runner", lambda *args, **kwargs: FakeRunner(*args, events=events, **kwargs)
    )

    class FakeNotifier:
        def __init__(self, smtp, mode="pro"):
            self.smtp = smtp
            self.mode = mode

        def notify_stopped(self, mode, reason) -> None:
            events.append(f"notifier.notify_stopped:{mode}:{reason}")

    monkeypatch.setattr(main_module, "Notifier", FakeNotifier)
    monkeypatch.setattr(
        main_module, "run_catchup", lambda store, registry, notifier, at: SimpleNamespace(backfilled=0, lost=0)
    )
    monkeypatch.setattr(main_module, "build_registry", lambda config: [FakeSpec()])
    monkeypatch.setattr(
        main_module,
        "BlockingScheduler",
        lambda **kwargs: FakeScheduler(events=events, **kwargs),
    )
    monkeypatch.setattr(main_module, "setup_logging", lambda log_dir: logging.getLogger("test-main"))

    class FakeAdminServer:
        def __init__(self, app, settings, logger):
            captured["app"] = app
            captured["settings"] = settings
            self.events = events

        def start(self) -> None:
            self.events.append("admin.start")

        def stop(self) -> None:
            self.events.append("admin.stop")

    monkeypatch.setattr(main_module, "AdminServer", FakeAdminServer)
    monkeypatch.setattr(
        main_module,
        "create_app",
        lambda ctx: captured.update(context=ctx) or object(),
    )
    monkeypatch.setattr(
        main_module, "build_config", fake_build_config
    )


def test_main_starts_and_stops_components_in_order(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    events: list[str] = []
    captured: dict = {}
    _patch(monkeypatch, events, captured)

    with caplog.at_level(logging.INFO):
        exit_code = main_module.main(["--mode", "dev"])

    assert exit_code == 0
    assert events == [
        "db_init.ensure",
        "db_check.check",
        "runner.start",
        "admin.start",
        "scheduler.start",
        "scheduler.shutdown",
        "runner.stop",
        "admin.stop",
        "notifier.notify_stopped:dev:收到退出信号",
    ]
    assert captured["context"].static_dir.name == "dist"
    assert captured["context"].static_dir.parent.name == "frontEnd"
    assert captured["settings"].port == 8787
    # 同步注册表经由该路径挂载 market 库（见 admin.api 的 create_sync_router）
    assert (
        captured["context"].market_db_path
        == captured["context"].config.market_db_path
    )
    # 就绪类日志必须出现在自检开始之后
    messages = [record.getMessage() for record in caplog.records]
    check_idx = next(i for i, m in enumerate(messages) if "启动自检开始" in m)
    admin_idx = next(i for i, m in enumerate(messages) if "管理服务已启动" in m)
    scheduler_idx = next(i for i, m in enumerate(messages) if "调度器启动" in m)
    assert check_idx < admin_idx
    assert check_idx < scheduler_idx


def test_main_rejects_removed_admin_flags() -> None:
    """管理服务无条件启动：旧关闭/监听参数不再被接受。"""
    for flag in (("--no-admin",), ("--admin-host", "0.0.0.0"), ("--admin-port", "9000")):
        with pytest.raises(SystemExit) as excinfo:
            main_module.main(["--mode", "dev", *flag])
        assert excinfo.value.code == 2
