"""历史行情取数落库的核心循环。

update_history（增量）、rebuild_history（全量）与日常同步都走 run_pipeline。
数据源：新浪优先 → 腾讯回退，公司行为用东财 RPT。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from collections.abc import Sequence

from scheduler.tasks.daily_kline.sources import (
    fetch_corporate_actions,
    fetch_daily_bars,
)
from scheduler.tasks.daily_kline.schema import connect, resolve_db_path
from scheduler.tasks.daily_kline.stock_master import LIST_DATE_OVERRIDES
from scheduler.tasks.daily_kline.store import (
    clear_pipeline_progress,
    load_pipeline_progress,
    load_stock_master,
    mark_pipeline_progress,
    max_daily_bar_date,
    set_meta,
    upsert_corporate_actions,
    upsert_daily_bars,
    utc_now_iso,
)

logger = logging.getLogger(__name__)

DEFAULT_START = date(1990, 1, 1)
DEFAULT_BATCH_SIZE = 300
INCREMENTAL_OVERLAP_DAYS = 5

DATA_QUALITY_WARNINGS: list[str] = [
    "配股数据依赖东财 RPT/F10；无配股价格时 rights_price=0",
    "退市股公司行为回退到东财 F10 BonusFinancing（最多最近 10 条）",
    "北交所清单不保证完整（东财将其标为新三板三板股）",
]

@dataclass
class PipelineResult:
    db_path: Path
    codes: list[str] = field(default_factory=list)
    bars_written: dict[str, int] = field(default_factory=dict)
    actions_written: dict[str, int] = field(default_factory=dict)
    bar_sources: dict[str, str] = field(default_factory=dict)
    failures: list[tuple[str, str]] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    resumed: int = 0


def run_pipeline(
    codes: Sequence[str] | None = None,
    *,
    start: date = DEFAULT_START,
    end: date | None = None,
    db_path: str | None = None,
    incremental: bool = True,
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> PipelineResult:
    """按代码抓取并落库原始日线与公司行为。

    Args:
        codes: 标的列表；为 None 时取 stock_master 全量（含退市）。
        start: 回测开始日。
        end: 结束日；None 表示当天。
        db_path: 数据库路径；None 时按 resolve_db_path 解析。
        incremental: True 时从已落库最大日期次日补齐。
        batch_size: 每批处理的标的数量。
    """
    if batch_size <= 0:
        raise ValueError("batch_size 必须为正数")
    if end is None:
        end = date.today()
    if start > end:
        raise ValueError(f"start {start} 晚于 end {end}")

    resolved_db = resolve_db_path(db_path)
    conn = connect(resolved_db)
    result = PipelineResult(db_path=resolved_db)
    fetched_at = utc_now_iso()

    try:
        master = {row["code"]: row for row in load_stock_master(conn)}
        if codes is None:
            if not master:
                raise ValueError(
                    "stock_master 为空：请先刷新证券清单"
                )
            result.codes = sorted(master)
        else:
            unknown = sorted({code for code in codes if code not in master})
            if unknown:
                raise ValueError("以下代码不在 stock_master 中：" + ", ".join(unknown))
            result.codes = sorted(dict.fromkeys(codes))

        total = len(result.codes)
        total_batches = (total + batch_size - 1) // batch_size
        completed = load_pipeline_progress(conn)
        if completed:
            logger.info("检测到断点记录：%d 只已有覆盖进度", len(completed))
        logger.info(
            "开始更新：%d 只，区间 %s ~ %s，模式 %s",
            total, start, end, "增量" if incremental else "全量",
        )

        consecutive_failures = 0
        success_n = 0
        cache_n = 0
        for batch_index, offset in enumerate(range(0, total, batch_size), start=1):
            chunk = result.codes[offset : offset + batch_size]
            for seq, ticker in enumerate(chunk, start=1):
                covered = _process_ticker(
                    conn, ticker, master[ticker],
                    start=start, end=end, incremental=incremental,
                    fetched_at=fetched_at,
                    covered_through=completed.get(ticker),
                    result=result,
                )
                bars = result.bars_written.get(ticker, 0)
                source = result.bar_sources.get(ticker, "")
                if covered is not None:
                    mark_pipeline_progress(conn, ticker, covered, fetched_at)
                    consecutive_failures = 0
                else:
                    consecutive_failures += 1
                    if consecutive_failures >= 10:
                        raise RuntimeError(
                            "连续 10 只标的抓取失败，数据源可能不可用；"
                            "断点已保留，重跑同一命令即可续传"
                        )

                if bars > 0:
                    success_n += 1
                elif source == "cache":
                    cache_n += 1

                processed = offset + seq
                failed_n = len(result.failures)
                if seq == len(chunk) or processed % 50 == 0:
                    logger.info(
                        "进度 %d/%d（%.0f%%）：成功 %d，失败 %d，"
                        "断点跳过 %d，增量无更新 %d，退市/过期 %d | 批次 %d/%d",
                        processed, total, 100 * processed / total,
                        success_n, failed_n, result.resumed,
                        cache_n, len(result.skipped),
                        batch_index, total_batches,
                    )

        logger.info(
            "更新结束：%d 只，bars +%d，失败 %d，断点跳过 %d",
            total, sum(result.bars_written.values()),
            len(result.failures), result.resumed,
        )
        if result.failures:
            logger.warning("保留断点记录：重跑相同参数将跳过已完成标的")
        else:
            clear_pipeline_progress(conn)

        set_meta(conn, "last_bars_refresh", fetched_at)
        set_meta(conn, "last_corporate_actions_refresh", fetched_at)
        set_meta(conn, "data_quality_warnings", " | ".join(DATA_QUALITY_WARNINGS))
        # 采集收尾一次性统计并缓存，供 /api/sync/market/manifest 直接读取，
        # 避免握手清单每次对千万级 daily_bars 做 COUNT(*) / MAX(date) 全表扫描。
        bar_stats = conn.execute(
            "SELECT COUNT(*), MAX(date) FROM daily_bars"
        ).fetchone()
        set_meta(conn, "daily_bars_count", str(bar_stats[0]))
        set_meta(conn, "latest_bar_date", bar_stats[1] or "")
    finally:
        conn.close()

    return result


def _process_ticker(
    conn, ticker: str, meta: dict, *,
    start: date, end: date, incremental: bool,
    fetched_at: str, covered_through: date | None,
    result: PipelineResult,
) -> date | None:
    """处理单只标的；异常记录到 failures。

    Returns:
        已覆盖到的日期（用于写断点）；None 表示失败。
    """
    started = time.monotonic()
    try:
        delist_date = (
            date.fromisoformat(meta["delist_date"])
            if meta.get("delist_date") else None
        )
        list_date = (
            date.fromisoformat(meta["list_date"])
            if meta.get("list_date") else None
        )
        overridden = LIST_DATE_OVERRIDES.get(ticker)
        if overridden is not None:
            list_date = overridden

        effective_end = end
        if delist_date is not None:
            effective_end = min(end, delist_date - timedelta(days=1))

        if covered_through is not None and covered_through >= effective_end:
            result.bars_written[ticker] = 0
            result.bar_sources[ticker] = "resume"
            result.resumed += 1
            return covered_through

        if effective_end < start:
            result.skipped.append(ticker)
            result.bars_written[ticker] = 0
            result.bar_sources[ticker] = "delisted"
            return effective_end

        fetch_start = start
        if list_date is not None and fetch_start < list_date:
            fetch_start = list_date
        if covered_through is not None:
            resume_start = covered_through + timedelta(days=1)
            if fetch_start < resume_start:
                fetch_start = resume_start

        if incremental:
            last = max_daily_bar_date(conn, ticker)
            if last is not None and last >= effective_end:
                result.bars_written[ticker] = 0
                result.bar_sources[ticker] = "cache"
            else:
                if last is not None:
                    fetch_start = max(
                        start, last - timedelta(days=INCREMENTAL_OVERLAP_DAYS)
                    )
                    if list_date is not None and fetch_start < list_date:
                        fetch_start = list_date
                rows, source = fetch_daily_bars(ticker, fetch_start, effective_end)
                result.bars_written[ticker] = upsert_daily_bars(
                    conn, ticker, rows, source
                )
                result.bar_sources[ticker] = source
        else:
            rows, source = fetch_daily_bars(ticker, fetch_start, effective_end)
            result.bars_written[ticker] = upsert_daily_bars(conn, ticker, rows, source)
            result.bar_sources[ticker] = source

        actions = fetch_corporate_actions(ticker, DEFAULT_START, effective_end)
        result.actions_written[ticker] = upsert_corporate_actions(
            conn, ticker, actions, "eastmoney", fetched_at
        )
    except Exception as exc:
        logger.exception("更新 %s 失败", ticker)
        result.failures.append((ticker, str(exc)))
        return None
    else:
        logger.info(
            "%s: bars +%d（%s），actions +%d，%.1fs",
            ticker,
            result.bars_written.get(ticker, 0),
            result.bar_sources.get(ticker, "-"),
            result.actions_written.get(ticker, 0),
            time.monotonic() - started,
        )
        return effective_end