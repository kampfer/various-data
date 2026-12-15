"""数据检查器契约：只读访问业务库，输出一次性报告。

检查结果不持久化：不建表、不写账本，仅由调用方一次性返回。
报告包含全部检查条目，运行结束后逐条标记通过或异常。
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, Protocol

from scheduler.config import now_iso

Level = Literal["error", "warning", "info"]

# 判定阈值先以模块常量表达，出现调参需求后再迁到本地配置。
GAP_WINDOW_DAYS = 7
GAP_MIN_RATIO = 0.2
ORDER_REGRESS_HOURS = 24

# 每日入库量：以数据最后 7 个完整日为观察窗口，前 30 个完整日中位数为基线。
DAILY_WINDOW_DAYS = 7
DAILY_BASELINE_DAYS = 30
DAILY_LOW_RATIO = 0.2
DAILY_HIGH_RATIO = 3.0

MS_PER_HOUR = 3_600_000
MS_PER_DAY = 86_400_000


@dataclass(frozen=True)
class CheckItem:
    """单个检查条目的结果；无论是否命中都会出现在报告里。"""

    code: str
    level: Level
    title: str
    description: str
    metric: str
    value: float | int | None
    threshold: float | int | None
    passed: bool
    detail: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CheckReport:
    checker: str
    status: str
    checked_at: str
    duration_ms: int
    scope: dict
    summary: dict[str, int]
    items: list[CheckItem]
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "checker": self.checker,
            "status": self.status,
            "checked_at": self.checked_at,
            "duration_ms": self.duration_ms,
            "scope": self.scope,
            "summary": self.summary,
            "items": [item.to_dict() for item in self.items],
            "error": self.error,
        }


class Checker(Protocol):
    id: str
    name: str
    description: str

    def run(self, db_path: Path) -> CheckReport: ...


def readonly_connect(path: Path) -> sqlite3.Connection:
    """以只读方式打开业务库，不建表、不写入任何数据。"""

    if not path.exists():
        raise FileNotFoundError(f"业务库不存在: {path}")
    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 5000")
    return conn


def summarize(items: list[CheckItem]) -> dict[str, int]:
    """按级别统计未通过的条目，通过项不计入。"""

    counts = Counter(item.level for item in items if not item.passed)
    return {
        "error": counts.get("error", 0),
        "warning": counts.get("warning", 0),
        "info": counts.get("info", 0),
    }


def failed_report(checker: str, error: str) -> CheckReport:
    """检查无法完成时的报告，HTTP 层仍返回成功。"""

    return CheckReport(
        checker=checker,
        status="failed",
        checked_at=now_iso(),
        duration_ms=0,
        scope={},
        summary={"error": 0, "warning": 0, "info": 0},
        items=[],
        error=error,
    )
