"""A 股市场数据类型：日线、公司行为。

从 leek-kitchen/engines/common/types.py 提取，自包含无外部依赖。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from enum import Enum


class CorporateActionKind(str, Enum):
    """公司行为分类（仅用于报告；入账逻辑按字段值驱动）。"""

    CASH_DIVIDEND = "CASH_DIVIDEND"
    SHARE_DIVIDEND = "SHARE_DIVIDEND"
    CONSOLIDATION = "CONSOLIDATION"
    RIGHTS_ISSUE = "RIGHTS_ISSUE"
    MIXED = "MIXED"


@dataclass(frozen=True)
class CorporateAction:
    """单只标的的一次公司行为（每股口径，不可变）。"""

    ticker: str
    ex_date: date
    cash_per_share: float = 0.0
    share_per_share: float = 0.0
    rights_per_share: float = 0.0
    rights_price: float = 0.0
    kind: CorporateActionKind = CorporateActionKind.MIXED

    def __post_init__(self) -> None:
        if not self.ticker:
            raise ValueError("CorporateAction.ticker 不能为空")
        if self.cash_per_share < 0:
            raise ValueError(f"cash_per_share 不能为负（当前值: {self.cash_per_share}）")
        if self.share_per_share <= -1:
            raise ValueError(f"share_per_share 必须 > -1（当前值: {self.share_per_share}）")
        if self.rights_per_share < 0:
            raise ValueError(f"rights_per_share 不能为负（当前值: {self.rights_per_share}）")
        if self.rights_price < 0:
            raise ValueError(f"rights_price 不能为负（当前值: {self.rights_price}）")


@dataclass(frozen=True)
class DailyBarRow:
    """一行原始不复权日线。"""

    code: str
    date: date
    open: float
    high: float
    low: float
    close: float
    volume: float | None = None
    amount: float | None = None


__all__ = [
    "CorporateAction",
    "CorporateActionKind",
    "DailyBarRow",
]