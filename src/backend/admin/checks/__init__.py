"""数据检查器：只读业务库，结果一次性返回、不持久化。"""

from __future__ import annotations

from admin.checks.base import (
    CheckItem,
    CheckReport,
    Checker,
    failed_report,
    readonly_connect,
    summarize,
)
from admin.checks.sina_news import SinaNewsChecker


def default_checkers() -> list[Checker]:
    return [SinaNewsChecker()]


__all__ = [
    "CheckItem",
    "CheckReport",
    "Checker",
    "SinaNewsChecker",
    "default_checkers",
    "failed_report",
    "readonly_connect",
    "summarize",
]
