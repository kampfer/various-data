"""调度器入口。

启动方式（从项目根目录）：
    cd src/backend && uv run python -m scheduler --mode dev

管理服务（含同步 API）随进程无条件启动；监听地址与端口由
config.local.yaml 的 admin 段配置。
"""

from __future__ import annotations

import argparse
import signal
import sys
from datetime import timedelta

from apscheduler.schedulers.blocking import BlockingScheduler

from admin.api import AdminContext, create_app
from admin.server import AdminServer, AdminServerError
from scheduler.alert import Notifier
from scheduler.catchup import previous_trigger, run_catchup
from scheduler.config import (
    ADMIN_ROOT_PATH,
    TZ,
    build_config,
    describe_config,
    now,
    now_iso,
    to_iso,
)
from scheduler.db_check import check_databases
from scheduler.db_init import ensure_databases
from scheduler.lib.log import LOG_FILE_NAME, setup_logging
from scheduler.registry import build_registry
from scheduler.runner import Runner
from scheduler.store import Store

RETENTION_DAYS = 90


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="各种数据定时任务调度器（APScheduler + SQLite 账本）"
    )
    parser.add_argument(
        "--mode",
        choices=["dev", "pro"],
        default="dev",
        help="运行环境：dev 使用 various_data_dev.db（默认），pro 使用 various_data.db",
    )
    return parser.parse_args(argv)


def _make_enqueue_callback(spec, trigger, store, runner, logger):
    def callback() -> None:
        at = now()
        scheduled = previous_trigger(trigger, at) or at
        scheduled_iso = to_iso(scheduled)
        inserted = store.enqueue(
            job_id=spec.id,
            scheduled_at=scheduled_iso,
            trigger_kind="schedule",
            max_attempts=spec.max_attempts,
            missed_count=1,
            created_at=to_iso(at),
        )
        store.advance_state(spec.id, scheduled_iso, to_iso(at))
        if inserted:
            logger.info("触发入账 job=%s scheduled_at=%s", spec.id, scheduled_iso)
        runner.wake()

    return callback


def _handle_sigterm(signum: int, frame: object) -> None:
    """把 SIGTERM 转成 KeyboardInterrupt，复用现有的优雅退出路径。"""
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    config = build_config(args.mode)
    logger = setup_logging(config.log_dir)
    logger.info("调度器配置: %s", describe_config(config))

    registry = build_registry(config)

    # 统一初始化：缺失库按标准 schema 建空库，先于损坏门禁与服务启动
    for result in ensure_databases(config):
        logger.info(
            "数据库初始化: %s %s 新建=%s", result.label, result.path, result.created
        )

    logger.info("启动自检开始：quick_check 期间管理服务尚未监听，大库可能耗时数十秒")
    check_results = check_databases(config)
    failed_checks = []
    for result in check_results:
        if result.ok:
            logger.info(
                "启动数据库检查: %s %s 状态=%s 耗时=%dms %s",
                result.label,
                result.path,
                result.status,
                result.duration_ms,
                result.detail,
            )
        else:
            failed_checks.append(result)
            logger.error(
                "启动数据库检查未通过: %s %s 耗时=%dms 错误=%s",
                result.label,
                result.path,
                result.duration_ms,
                result.detail,
            )
    if failed_checks:
        logger.error(
            "数据库检查发现 %d 个异常，中止启动；请先从备份恢复或修复数据库",
            len(failed_checks),
        )
        return 1

    logger.info("启动自检通过，继续启动服务")
    store = Store(config.ledger_path)
    notifier = Notifier(config.smtp, config.mode)
    at = now()

    requeued, terminal = store.recover_interrupted(
        at=to_iso(at), error="进程在执行中中断"
    )
    removed = store.cleanup(
        cutoff=to_iso(at - timedelta(days=RETENTION_DAYS)), at=to_iso(at)
    )
    catchup = run_catchup(store, registry, notifier, at)
    pending_retries = store.count_pending_retries()

    logger.info(
        "启动摘要: 补跑=%d 丢失=%d 待重试=%d 中断重排=%d 中断判失败=%d 清理=%d",
        catchup.backfilled,
        catchup.lost,
        pending_retries,
        requeued,
        terminal,
        removed,
    )

    runner = Runner(store, registry, notifier, logger)
    runner.start()

    # 管理服务（含同步 API）无条件随进程启动；启动失败即退出，
    # 不留下只运行调度器却不提供页面/同步通道的半可用状态。
    if not config.admin.is_loopback:
        logger.warning(
            "管理服务已对外暴露且无鉴权: %s（请确认网络访问范围）",
            config.admin.describe(),
        )
    context = AdminContext(
        config=config,
        store=store,
        registry=registry,
        runner=runner,
        started_at=now(),
        log_path=config.log_dir / LOG_FILE_NAME,
        static_dir=config.repo_root / ADMIN_ROOT_PATH,
        market_db_path=config.market_db_path,
    )
    admin_server = AdminServer(create_app(context), config.admin, logger)
    try:
        admin_server.start()
    except AdminServerError as exc:
        logger.error("管理服务启动失败（%s）: %s", exc.kind, exc)
        runner.stop()
        return 1
    logger.info("管理服务已启动: %s", config.admin.describe())

    scheduler = BlockingScheduler(
        job_defaults={
            "coalesce": False,
            "max_instances": 1,
            "misfire_grace_time": None,
        },
        timezone=TZ,
    )

    for spec in registry:
        trigger = spec.build_trigger()
        scheduler.add_job(
            _make_enqueue_callback(spec, trigger, store, runner, logger),
            trigger=trigger,
            id=spec.id,
            name=spec.name,
            replace_existing=True,
            misfire_grace_time=None,
        )
        logger.info("注册任务: %s", spec.describe())

    logger.info("调度器启动（Ctrl+C 或 SIGTERM 退出）")
    previous_sigterm = signal.getsignal(signal.SIGTERM)
    signal.signal(signal.SIGTERM, _handle_sigterm)
    stop_reason = "收到退出信号"
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("收到退出信号，正在停止调度器")
    except BaseException:
        stop_reason = "异常退出"
        raise
    finally:
        try:
            scheduler.shutdown(wait=False)
        except Exception:
            pass
        runner.stop()
        admin_server.stop()
        signal.signal(signal.SIGTERM, previous_sigterm)
        logger.info("调度器已停止")
        notifier.notify_stopped(config.mode, stop_reason)

    return 0


if __name__ == "__main__":
    sys.exit(main())
