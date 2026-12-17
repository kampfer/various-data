"""日线增量更新 + 数据校验任务（每天一次）。

流程：
  1. 增量更新日线与公司行为
  2. 数据校验（覆盖率 + 准确率 + 完整性）
  3. 严重问题时抛 MarketDataError → Runner 重试 + 邮件告警
"""

from __future__ import annotations

import logging
import time
from datetime import date

from scheduler.config import Config
from scheduler.tasks.daily_kline.schema import connect, resolve_db_path
from scheduler.tasks.daily_kline.pipeline import run_pipeline
from scheduler.tasks.daily_kline.validate import run_validation
from scheduler.tasks.daily_kline.store import load_stock_master, set_meta, utc_now_iso

logger = logging.getLogger("scheduler")


class MarketDataError(RuntimeError):
    """市场数据严重问题，触发 Runner 重试与邮件告警。"""


def _run_update_bars(config: Config) -> None:
    started = time.monotonic()
    db_path = str(resolve_db_path())

    logger.info("日线增量更新开始: db=%s", db_path)

    # 1. 增量更新日线
    result = run_pipeline(
        db_path=db_path,
        end=date.today(),
        incremental=True,
    )

    bars_total = sum(result.bars_written.values())
    actions_total = sum(result.actions_written.values())
    failure_count = len(result.failures)

    if result.failures:
        failed_codes = [code for code, _ in result.failures]
        logger.warning(
            "日线更新完成但有失败: bars +%d, actions +%d, 失败 %d 只: %s",
            bars_total, actions_total, failure_count,
            ", ".join(failed_codes[:10]),
        )
    else:
        logger.info(
            "日线更新完成: bars +%d, actions +%d, 跳过 %d",
            bars_total, actions_total, result.resumed,
        )

    # 2. 数据校验
    logger.info("开始数据校验")
    conn = connect(db_path)
    try:
        master = load_stock_master(conn)
        codes = [row["code"] for row in master]
        vr = run_validation(conn, codes)
        set_meta(conn, "last_validation_at", utc_now_iso())
    finally:
        conn.close()

    # 3. 严重问题 → 抛异常触发 Runner 告警
    elapsed = time.monotonic() - started
    problems: list[str] = []

    if failure_count >= 100:
        problems.append(f"日线抓取失败 {failure_count} 只（阈值 100）")
    if len(vr.errors) >= 3:
        problems.append(f"数据校验错误 {len(vr.errors)} 条（阈值 3）")

    if problems:
        summary = (
            f"A 股日线更新异常 (%.1fs)\n"
            f"  新增日线: +{bars_total}\n"
            f"  新增公司行为: +{actions_total}\n"
            f"  抓取失败: {failure_count} 只\n"
            f"  校验告警: {len(vr.warnings)} 条\n"
            f"  校验错误: {len(vr.errors)} 条\n"
            % elapsed
        )
        if vr.errors:
            summary += "\n错误详情:\n"
            summary += "\n".join(f"  [{f.category}] {f.detail}" for f in vr.errors[:20])
        if failure_count > 0:
            failed_list = [code for code, _ in result.failures[:20]]
            summary += f"\n\n失败代码(前20): {', '.join(failed_list)}"

        raise MarketDataError(summary)

    logger.info("日线增量更新完成: %.1fs", elapsed)