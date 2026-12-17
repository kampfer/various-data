"""数据校验：覆盖率空洞检测 + 准确率交叉校验。

全部结果返回结构化数据，不落表。
"""

from __future__ import annotations

import bisect
import logging
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from collections.abc import Sequence

logger = logging.getLogger(__name__)


@dataclass
class ValidationFinding:
    level: str       # ok / warn / error
    category: str    # coverage / accuracy / integrity
    detail: str


@dataclass
class ValidationResult:
    findings: list[ValidationFinding] = field(default_factory=list)

    @property
    def errors(self) -> list[ValidationFinding]:
        return [f for f in self.findings if f.level == "error"]

    @property
    def warnings(self) -> list[ValidationFinding]:
        return [f for f in self.findings if f.level == "warn"]

    @property
    def ok(self) -> bool:
        return len(self.findings) == 0


# ---- 覆盖率检查 ----


def _check_coverage_gaps(
    conn: sqlite3.Connection,
    codes: Sequence[str],
    *,
    max_gap_trading_days: int = 5,
    sample_size: int = 100,
) -> list[ValidationFinding]:
    """检查日线数据是否存在异常空洞（按全市场交易日计）。

    交易日历直接从 daily_bars 推导：全市场有任意日线的日期即开市日，
    周末与节假日（全市场休市）天然排除，无需维护节假日表。
    空洞按「两根相邻 bar 之间缺失的开市日数」判定，长假不再误报。
    全市场整体缺数据的日子会被推导为休市，由 _check_daily_coverage
    的最近交易日覆盖率检查兜底。
    """
    findings: list[ValidationFinding] = []
    cutoff = date.today() - timedelta(days=365 * 2)
    market_days = [
        row["date"]
        for row in conn.execute(
            "SELECT DISTINCT date FROM daily_bars WHERE date >= ? ORDER BY date ASC",
            (cutoff.isoformat(),),
        )
    ]
    checked = 0
    gap_stocks = 0

    for code in codes:
        # 只查最近有数据的活跃标的
        row = conn.execute(
            "SELECT MAX(date) FROM daily_bars WHERE code=?", (code,)
        ).fetchone()
        last_date = date.fromisoformat(row[0]) if row and row[0] else None
        if last_date is None or last_date < cutoff:
            continue
        checked += 1
        if checked > sample_size:
            break

        rows = conn.execute(
            "SELECT date FROM daily_bars WHERE code=? AND date >= ? ORDER BY date ASC",
            (code, cutoff.isoformat()),
        ).fetchall()
        dates = [date.fromisoformat(r["date"]) for r in rows]

        for i in range(1, len(dates)):
            # 两根 bar 之间的全市场开市日数（不含两端）
            lo = bisect.bisect_right(market_days, dates[i - 1].isoformat())
            hi = bisect.bisect_left(market_days, dates[i].isoformat())
            gap = hi - lo
            if gap > max_gap_trading_days:
                findings.append(ValidationFinding(
                    level="warn",
                    category="coverage",
                    detail=f"空洞: {code} {dates[i-1]} → {dates[i]} 缺失 {gap} 个交易日",
                ))
                gap_stocks += 1
                break

    if checked > 0:
        logger.info("覆盖率空洞检查：抽样 %d 只，发现空洞 %d 只", checked, gap_stocks)
    return findings


def _check_daily_coverage(
    conn: sqlite3.Connection,
    recent_days: int = 5,
) -> list[ValidationFinding]:
    """检查最近 N 个交易日数据覆盖率。"""
    findings: list[ValidationFinding] = []

    recent_rows = conn.execute(
        "SELECT DISTINCT date FROM daily_bars ORDER BY date DESC LIMIT ?",
        (recent_days * 2,),
    ).fetchall()
    recent_dates = [r["date"] for r in recent_rows]

    if not recent_dates:
        return [ValidationFinding(
            level="error", category="coverage",
            detail="无任何日线数据",
        )]

    today_str = date.today().isoformat()
    active_count = conn.execute(
        """
        SELECT COUNT(*) FROM stock_master
        WHERE list_date IS NOT NULL AND list_date <= ?
        AND (delist_date IS NULL OR delist_date > ?)
        """,
        (today_str, today_str),
    ).fetchone()[0]

    for dt in recent_dates[:recent_days]:
        cnt = conn.execute(
            "SELECT COUNT(DISTINCT code) FROM daily_bars WHERE date=?", (dt,)
        ).fetchone()[0]
        if active_count > 0:
            pct = cnt / active_count * 100
            level = "error" if pct < 50 else ("warn" if pct < 80 else "ok")
            if level != "ok":
                findings.append(ValidationFinding(
                    level=level, category="coverage",
                    detail=f"覆盖率低: {dt} 仅 {cnt}/{active_count} ({pct:.1f}%)",
                ))
            logger.info("  日覆盖率 %s: %d/%d (%.1f%%)", dt, cnt, active_count, pct)

    return findings


# ---- 准确率交叉校验 ----

_REFERENCE_STOCKS = [
    "600519.SH", "000001.SZ", "300750.SZ", "688981.SH",
    "601318.SH", "000858.SZ", "600036.SH", "002594.SZ",
]


def _check_accuracy_cross_validation(
    conn: sqlite3.Connection,
    *,
    max_price_diff_pct: float = 1.0,
) -> list[ValidationFinding]:
    """新浪 vs 腾讯 close 价格交叉比对。"""
    findings: list[ValidationFinding] = []
    checked = 0
    mismatches = 0

    for code in _REFERENCE_STOCKS:
        row = conn.execute(
            """
            SELECT s.date, s.close as sc, t.close as tc
            FROM daily_bars s
            JOIN daily_bars t ON s.code = t.code AND s.date = t.date
            WHERE s.code = ? AND s.source = 'sina' AND t.source = 'tencent'
            ORDER BY s.date DESC LIMIT 1
            """,
            (code,),
        ).fetchone()
        if row is None:
            continue

        checked += 1
        sina_close = row["sc"]
        tencent_close = row["tc"]

        if sina_close and tencent_close and sina_close > 0:
            diff_pct = abs(sina_close - tencent_close) / sina_close * 100
            level = "error" if diff_pct >= 2.0 else ("warn" if diff_pct > max_price_diff_pct else "ok")
            if level != "ok":
                findings.append(ValidationFinding(
                    level=level, category="accuracy",
                    detail=(
                        f"价格差异: {code} {row['date']} "
                        f"sina={sina_close:.2f} tencent={tencent_close:.2f} "
                        f"差异={diff_pct:.2f}%"
                    ),
                ))
                mismatches += 1

    if checked > 0:
        logger.info("准确率交叉校验：比对 %d 只，差异 %d 只", checked, mismatches)
    return findings


# ---- 基础完整性 ----

def _check_basic_integrity(conn: sqlite3.Connection) -> list[ValidationFinding]:
    """基础完整性：OHLC 逻辑、非法值、交叉引用。"""
    findings: list[ValidationFinding] = []

    # OHLC 逻辑
    bad = conn.execute(
        "SELECT COUNT(*) FROM daily_bars "
        "WHERE high < low OR high < open OR high < close OR low > open OR low > close"
    ).fetchone()[0]
    if bad > 0:
        findings.append(ValidationFinding(
            level="error", category="integrity",
            detail=f"OHLC 逻辑错误: {bad} 条",
        ))

    # 非法价格
    bad_price = conn.execute(
        "SELECT COUNT(*) FROM daily_bars WHERE open <= 0 OR close <= 0"
    ).fetchone()[0]
    if bad_price > 0:
        findings.append(ValidationFinding(
            level="error", category="integrity",
            detail=f"非法价格(<=0): {bad_price} 条",
        ))

    # 孤立代码
    orphan_bars = conn.execute(
        """
        SELECT COUNT(DISTINCT d.code) FROM daily_bars d
        LEFT JOIN stock_master s ON d.code = s.code
        WHERE s.code IS NULL
        """
    ).fetchone()[0]
    if orphan_bars > 0:
        findings.append(ValidationFinding(
            level="error", category="integrity",
            detail=f"孤立日线(不在stock_master): {orphan_bars} 只",
        ))

    stocks_wo_bars = conn.execute(
        """
        SELECT COUNT(*) FROM stock_master s
        LEFT JOIN (SELECT DISTINCT code FROM daily_bars) d ON s.code = d.code
        WHERE d.code IS NULL AND s.list_date IS NOT NULL
        """
    ).fetchone()[0]
    if stocks_wo_bars > 0:
        findings.append(ValidationFinding(
            level="warn", category="integrity",
            detail=f"有上市日但无日线: {stocks_wo_bars} 只",
        ))

    return findings


# ---- 综合入口 ----


def run_validation(
    conn: sqlite3.Connection,
    codes: Sequence[str],
    *,
    coverage_sample: int = 100,
) -> ValidationResult:
    """运行全部数据校验，返回结构化结果。"""
    started = time.monotonic()
    all_findings: list[ValidationFinding] = []

    # 覆盖率
    all_findings.extend(_check_coverage_gaps(conn, codes, sample_size=coverage_sample))
    all_findings.extend(_check_daily_coverage(conn))

    # 准确率
    all_findings.extend(_check_accuracy_cross_validation(conn))

    # 完整性
    all_findings.extend(_check_basic_integrity(conn))

    result = ValidationResult(findings=all_findings)
    elapsed = time.monotonic() - started

    if result.ok:
        logger.info("数据校验通过 (%.1fs)", elapsed)
    else:
        logger.info(
            "数据校验完成 (%.1fs): warn=%d error=%d",
            elapsed, len(result.warnings), len(result.errors),
        )
        for f in result.errors:
            logger.error("  [%s] %s", f.category, f.detail)
        for f in result.warnings:
            logger.warning("  [%s] %s", f.category, f.detail)

    return result