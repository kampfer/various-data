"""证券清单刷新任务（建议每周一次）。

从三源抓取：上交所全量 + 深交所终止上市 + 东财 F10 基本信息。
"""

from __future__ import annotations

import logging
import time

from scheduler.config import Config
from scheduler.tasks.daily_kline.schema import resolve_db_path
from scheduler.tasks.daily_kline.stock_master import refresh_stock_master

logger = logging.getLogger("scheduler")


def _run_refresh_master(config: Config) -> None:
    started = time.monotonic()
    db_path = str(resolve_db_path())

    logger.info("证券清单刷新开始: db=%s", db_path)
    count = refresh_stock_master(db_path)
    elapsed = time.monotonic() - started
    logger.info("证券清单刷新完成: %d 行, %.1fs", count, elapsed)