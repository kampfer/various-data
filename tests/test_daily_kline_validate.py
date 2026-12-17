"""覆盖率空洞检查测试：交易日语义，长假零误报、真实缺口可检出。"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from scheduler.tasks.daily_kline.schema import connect
from scheduler.tasks.daily_kline.validate import _check_coverage_gaps


def _build_market(tmp_path: Path) -> tuple[Path, list[date]]:
    """模拟最近 40 天：工作日开市，中间挖 8 个连续工作日作为「长假」。

    - 600519.SH：全部开市日有 bar（参照股，无缺口）
    - 000001.SZ：仅长假前后相邻两个开市日有 bar（跨长假，不应报）
    - 000002.SZ：仅首尾两个开市日有 bar（真实缺口，应报）
    """
    today = date.today()
    days = [today - timedelta(days=i) for i in range(40, -1, -1)]
    weekdays = [d for d in days if d.weekday() < 5]
    closure = set(weekdays[10:18])
    trading = [d for d in weekdays if d not in closure]

    db_path = tmp_path / "market.db"
    conn = connect(db_path)
    rows = [("600519.SH", d.isoformat()) for d in trading]
    rows += [("000001.SZ", trading[9].isoformat()), ("000001.SZ", trading[10].isoformat())]
    rows += [("000002.SZ", trading[0].isoformat()), ("000002.SZ", trading[-1].isoformat())]
    conn.executemany(
        "INSERT INTO daily_bars (code, date, open, high, low, close, volume, amount, source) "
        "VALUES (?, ?, 1, 1, 1, 1, 1, 1, 'sina')",
        rows,
    )
    conn.commit()
    conn.close()
    return db_path, trading


def test_long_holiday_is_not_a_gap(tmp_path: Path) -> None:
    db_path, _ = _build_market(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        findings = _check_coverage_gaps(conn, ["000001.SZ", "600519.SH"])
    finally:
        conn.close()

    assert findings == []  # 跨 8 天长假与周末均不报


def test_real_gap_is_flagged_in_trading_days(tmp_path: Path) -> None:
    db_path, trading = _build_market(tmp_path)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        findings = _check_coverage_gaps(conn, ["000002.SZ"])
    finally:
        conn.close()

    assert len(findings) == 1
    finding = findings[0]
    assert finding.level == "warn"
    assert finding.category == "coverage"
    assert "000002.SZ" in finding.detail
    assert "个交易日" in finding.detail
    assert len(trading) - 2 > 5  # 缺口确实超过阈值
