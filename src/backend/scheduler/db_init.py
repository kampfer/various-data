"""启动阶段数据库统一初始化。

在调度与管理服务启动前统一检查业务库、调度账本与行情库：
文件缺失时按各自标准 schema 创建空库；已存在时零操作。
损坏门禁由 ``db_check.check_databases`` 在本步骤之后执行。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from scheduler.config import Config
from scheduler.lib import db as business_db
from scheduler.store import Store
from scheduler.tasks.daily_kline.schema import connect as connect_market


@dataclass(frozen=True)
class InitResult:
    """单库初始化结果；created 为 False 表示文件已存在、未做任何操作。"""

    label: str
    path: Path
    created: bool


def _init_business(path: Path) -> None:
    conn = business_db.connect_business_db(path)
    try:
        business_db.ensure_schema(conn)
        conn.commit()
    finally:
        conn.close()


def _init_ledger(path: Path) -> None:
    # Store 构造即幂等建表，与运行期建库路径完全一致
    Store(path)


def _init_market(path: Path) -> None:
    # connect 幂等建表并写入 meta.schema_version
    connect_market(path).close()


def ensure_databases(config: Config) -> list[InitResult]:
    """三库缺失即建空库；已存在零操作，返回逐库结果供启动日志使用。"""

    targets = (
        ("业务库", config.db_path, _init_business),
        ("调度账本", config.ledger_path, _init_ledger),
        ("行情库", config.market_db_path, _init_market),
    )
    results: list[InitResult] = []
    for label, path, init in targets:
        if path.exists():
            results.append(InitResult(label, path, created=False))
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        init(path)
        results.append(InitResult(label, path, created=True))
    return results
