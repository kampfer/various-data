"""A 股日线 K 线数据更新任务集合。

两个独立入口：
  - refresh_master(config): 刷新证券清单（每周一次）
  - update_bars(config):    增量更新日线 + 数据校验（每天一次）
"""


def refresh_master(config):
    """刷新证券清单（惰性导入）。"""
    from scheduler.tasks.daily_kline.master import _run_refresh_master
    return _run_refresh_master(config)


def update_bars(config):
    """增量更新日线 + 数据校验（惰性导入）。"""
    from scheduler.tasks.daily_kline.bars import _run_update_bars
    return _run_update_bars(config)


__all__ = ["refresh_master", "update_bars"]