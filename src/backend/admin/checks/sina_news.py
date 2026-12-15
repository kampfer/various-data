"""新浪财经快讯的数据检查：结构约束、字段语义与完整性。

检查项编号与 ``specs/data-quality-check/spec.md`` 对应：
S1-S4 结构、V1/V3/V5/V8 语义、C2 完整性。报告始终列出全部条目。
"""

from __future__ import annotations

import statistics
import time
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

from admin.checks.base import (
    DAILY_BASELINE_DAYS,
    DAILY_HIGH_RATIO,
    DAILY_LOW_RATIO,
    DAILY_WINDOW_DAYS,
    GAP_MIN_RATIO,
    GAP_WINDOW_DAYS,
    MS_PER_DAY,
    MS_PER_HOUR,
    ORDER_REGRESS_HOURS,
    CheckItem,
    CheckReport,
    readonly_connect,
    summarize,
)
from scheduler.config import TZ, now, now_iso

# 早于 2000 年的毫秒时间戳视为单位或解析错误。
MIN_VALID_MS = int(datetime(2000, 1, 1, tzinfo=TZ).timestamp() * 1000)


def _now_ms() -> int:
    return int(now().timestamp() * 1000)


def _ms_to_iso(value: int | None) -> str | None:
    if not value:
        return None
    return datetime.fromtimestamp(int(value) / 1000, TZ).isoformat(timespec="seconds")


def _window_start_ms(now_ms: int) -> int:
    return now_ms - GAP_WINDOW_DAYS * MS_PER_DAY


def _check_structure(conn) -> list[CheckItem]:
    items: list[CheckItem] = []

    duplicates = int(
        conn.execute(
            "SELECT COUNT(*) FROM "
            "(SELECT sina_id FROM sf_news GROUP BY sina_id HAVING COUNT(*) > 1)"
        ).fetchone()[0]
    )
    items.append(
        CheckItem(
            code="S1",
            level="error",
            title="快讯标识重复",
            description="同一 sina_id 出现多条记录，说明同一条快讯被重复入库",
            metric="duplicate_sina_id_groups",
            value=duplicates,
            threshold=0,
            passed=duplicates == 0,
            detail=(
                f"存在 {duplicates} 组重复的 sina_id"
                if duplicates
                else "没有重复的 sina_id"
            ),
        )
    )

    empty_content = int(
        conn.execute(
            "SELECT COALESCE(SUM(content IS NULL OR TRIM(content) = ''), 0) FROM sf_news"
        ).fetchone()[0]
    )
    items.append(
        CheckItem(
            code="S2",
            level="error",
            title="正文为空",
            description="content 为 NULL 或空白，前端将无法展示快讯内容",
            metric="empty_content",
            value=empty_content,
            threshold=0,
            passed=empty_content == 0,
            detail=(
                f"{empty_content} 条记录的 content 为 NULL 或空串"
                if empty_content
                else "正文均非空"
            ),
        )
    )

    orphans = conn.execute(
        "SELECT"
        " (SELECT COUNT(*) FROM sf_news_tag nt LEFT JOIN sf_news n ON n.id = nt.left_id"
        "  WHERE n.id IS NULL) AS news_side,"
        " (SELECT COUNT(*) FROM sf_news_tag nt LEFT JOIN sf_tag t ON t.id = nt.right_id"
        "  WHERE t.id IS NULL) AS tag_side"
    ).fetchone()
    orphan_news = int(orphans["news_side"])
    items.append(
        CheckItem(
            code="S3",
            level="error",
            title="关联指向不存在的快讯",
            description="sf_news_tag 的 left_id 在 sf_news 中没有对应记录",
            metric="orphan_news_links",
            value=orphan_news,
            threshold=0,
            passed=orphan_news == 0,
            detail=(
                f"{orphan_news} 条标签关联的 left_id 在 sf_news 中不存在"
                if orphan_news
                else "所有标签关联都指向存在的快讯"
            ),
        )
    )
    orphan_tag = int(orphans["tag_side"])
    items.append(
        CheckItem(
            code="S3",
            level="error",
            title="关联指向不存在的标签",
            description="sf_news_tag 的 right_id 在 sf_tag 中没有对应记录",
            metric="orphan_tag_links",
            value=orphan_tag,
            threshold=0,
            passed=orphan_tag == 0,
            detail=(
                f"{orphan_tag} 条标签关联的 right_id 在 sf_tag 中不存在"
                if orphan_tag
                else "所有标签关联都指向存在的标签"
            ),
        )
    )

    duplicate_names = int(
        conn.execute(
            "SELECT COUNT(*) FROM "
            "(SELECT name FROM sf_tag WHERE name IS NOT NULL"
            " GROUP BY name HAVING COUNT(*) > 1)"
        ).fetchone()[0]
    )
    items.append(
        CheckItem(
            code="S4",
            level="warning",
            title="同名标签重复",
            description="sf_tag 中存在多条同名标签（空名不计），可能导致标签分裂",
            metric="duplicate_tag_name_groups",
            value=duplicate_names,
            threshold=0,
            passed=duplicate_names == 0,
            detail=(
                f"存在 {duplicate_names} 组同名标签"
                if duplicate_names
                else "标签名称没有重复（空名标签不计入）"
            ),
        )
    )

    return items


def _check_semantics(conn, now_ms: int) -> list[CheckItem]:
    items: list[CheckItem] = []

    invalid_time = int(
        conn.execute(
            "SELECT COALESCE(SUM(create_time IS NULL OR create_time <= 0"
            " OR create_time > ? OR create_time < ?), 0) FROM sf_news",
            (now_ms, MIN_VALID_MS),
        ).fetchone()[0]
    )
    items.append(
        CheckItem(
            code="V1",
            level="error",
            title="时间字段非法",
            description="create_time 不是有效的毫秒时间戳、不大于零或位于未来",
            metric="invalid_create_time",
            value=invalid_time,
            threshold=0,
            passed=invalid_time == 0,
            detail=(
                f"{invalid_time} 条记录的 create_time 非法"
                if invalid_time
                else "create_time 均为有效时间"
            ),
        )
    )

    regress_threshold_ms = ORDER_REGRESS_HOURS * MS_PER_HOUR
    row = conn.execute(
        """
        WITH windowed AS (
            SELECT create_time, LAG(create_time) OVER (ORDER BY sina_id) AS prev_time
            FROM sf_news
            WHERE create_time >= ?
        )
        SELECT COALESCE(SUM(CASE WHEN prev_time - create_time > ? THEN 1 ELSE 0 END), 0) AS regressions,
               COALESCE(MAX(CASE WHEN prev_time - create_time > ? THEN prev_time - create_time ELSE 0 END), 0) AS max_regress_ms
        FROM windowed
        WHERE prev_time IS NOT NULL
        """,
        (_window_start_ms(now_ms), regress_threshold_ms, regress_threshold_ms),
    ).fetchone()
    regressions = int(row["regressions"])
    max_hours = round(int(row["max_regress_ms"]) / MS_PER_HOUR, 1)
    items.append(
        CheckItem(
            code="V3",
            level="warning",
            title="时间倒挂",
            description="按 sina_id 升序时时间大幅倒退，可能源于时区解析或上游异常",
            metric="time_regressions",
            value=regressions,
            threshold=0,
            passed=regressions == 0,
            detail=(
                f"最近 {GAP_WINDOW_DAYS} 天内出现 {regressions} 处时间倒退"
                if regressions
                else "时间顺序正常"
            ),
        )
    )
    items.append(
        CheckItem(
            code="V3",
            level="warning",
            title="最大时间倒退",
            description="相邻记录的最大时间倒退小时数",
            metric="max_regress_hours",
            value=max_hours,
            threshold=ORDER_REGRESS_HOURS,
            passed=max_hours <= ORDER_REGRESS_HOURS,
            detail=(
                f"最大倒退 {max_hours} 小时，超过 {ORDER_REGRESS_HOURS} 小时阈值"
                if max_hours > ORDER_REGRESS_HOURS
                else f"最大倒退 {max_hours} 小时，在阈值内"
            ),
        )
    )

    duplicate_urls = int(
        conn.execute(
            "SELECT COUNT(*) FROM ("
            "  SELECT url FROM sf_news"
            "  WHERE create_time >= ? AND url IS NOT NULL AND TRIM(url) <> ''"
            "  GROUP BY url HAVING COUNT(DISTINCT sina_id) > 1"
            ")",
            (_window_start_ms(now_ms),),
        ).fetchone()[0]
    )
    items.append(
        CheckItem(
            code="V5",
            level="warning",
            title="链接重复",
            description="同一链接对应多个 sina_id，疑似重复入库",
            metric="duplicate_url_groups",
            value=duplicate_urls,
            threshold=0,
            passed=duplicate_urls == 0,
            detail=(
                f"最近 {GAP_WINDOW_DAYS} 天内有 {duplicate_urls} 个 url 对应多个 sina_id"
                if duplicate_urls
                else "非空链接没有重复"
            ),
        )
    )

    negative_significance = int(
        conn.execute("SELECT COALESCE(SUM(significance < 0), 0) FROM sf_news").fetchone()[0]
    )
    items.append(
        CheckItem(
            code="V8",
            level="error",
            title="重要度为负",
            description="significance 为负数，超出当前写入路径的取值",
            metric="negative_significance",
            value=negative_significance,
            threshold=0,
            passed=negative_significance == 0,
            detail=(
                f"{negative_significance} 条记录的 significance 小于 0"
                if negative_significance
                else "significance 均不小于 0"
            ),
        )
    )

    return items


def _completeness_placeholder(detail: str) -> list[CheckItem]:
    """无数据或窗口不足时，仍列出全部完整性条目。"""

    return [
        CheckItem(
            code="C2",
            level="warning",
            title="时间覆盖空洞",
            description=(
                f"全库完整小时中逐小时入库量低于全库小时均值的 "
                f"{int(GAP_MIN_RATIO * 100)}%"
            ),
            metric="hole_hours",
            value=0,
            threshold=0,
            passed=True,
            detail=detail,
        ),
        CheckItem(
            code="C2",
            level="warning",
            title="零入库小时",
            description="全库范围内存在没有任何快讯入库的完整小时",
            metric="empty_hours",
            value=0,
            threshold=0,
            passed=True,
            detail=detail,
        ),
        CheckItem(
            code="C3",
            level="warning",
            title="每日入库量偏低",
            description=(
                f"数据最后 {DAILY_WINDOW_DAYS} 个完整日的入库量低于前 "
                f"{DAILY_BASELINE_DAYS} 天中位数的 {int(DAILY_LOW_RATIO * 100)}%"
            ),
            metric="low_days",
            value=0,
            threshold=0,
            passed=True,
            detail=detail,
        ),
        CheckItem(
            code="C3",
            level="warning",
            title="每日入库量偏高",
            description=(
                f"数据最后 {DAILY_WINDOW_DAYS} 个完整日的入库量高于前 "
                f"{DAILY_BASELINE_DAYS} 天中位数的 {int(DAILY_HIGH_RATIO * 100)}%"
            ),
            metric="high_days",
            value=0,
            threshold=0,
            passed=True,
            detail=detail,
        ),
    ]


def _check_hourly_coverage(conn, earliest: int, latest: int) -> list[CheckItem]:
    """在全库时间范围内逐小时统计，找出零入库与明显偏少的小时。"""

    # 只统计完整的小时：排除首尾残缺小时，避免边界误报。
    first_hour = earliest // MS_PER_HOUR + 1
    last_hour = latest // MS_PER_HOUR - 1
    expected_hours = list(range(first_hour, last_hour + 1))
    if not expected_hours:
        return _completeness_placeholder("时间跨度不足一个完整小时")[:2]

    rows = conn.execute(
        "SELECT create_time / ? AS hour_idx, COUNT(*) AS n FROM sf_news"
        " WHERE create_time BETWEEN ? AND ? GROUP BY hour_idx",
        (MS_PER_HOUR, earliest, latest),
    ).fetchall()
    counts = {int(row["hour_idx"]): int(row["n"]) for row in rows}
    total = sum(counts.get(hour, 0) for hour in expected_hours)
    if total == 0:
        return [
            replace(item, detail="完整小时内无入库记录")
            for item in _completeness_placeholder("完整小时内无入库记录")[:2]
        ]

    baseline = total / len(expected_hours)
    threshold = baseline * GAP_MIN_RATIO
    zero_hours = sum(1 for hour in expected_hours if counts.get(hour, 0) == 0)
    hole_hours = sum(1 for hour in expected_hours if counts.get(hour, 0) < threshold)

    return [
        CheckItem(
            code="C2",
            level="warning",
            title="时间覆盖空洞",
            description=(
                f"全库完整小时中逐小时入库量低于全库小时均值的 "
                f"{int(GAP_MIN_RATIO * 100)}%"
            ),
            metric="hole_hours",
            value=hole_hours,
            threshold=round(threshold, 2),
            passed=hole_hours == 0,
            detail=(
                f"全库 {len(expected_hours)} 个完整小时中有 {hole_hours} 个低于小时均值 "
                f"{round(baseline, 2)} 条的 {int(GAP_MIN_RATIO * 100)}%"
                if hole_hours
                else f"全部 {len(expected_hours)} 个完整小时均不低于小时均值 "
                f"{round(baseline, 2)} 条的 {int(GAP_MIN_RATIO * 100)}%"
            ),
        ),
        CheckItem(
            code="C2",
            level="warning",
            title="零入库小时",
            description="全库范围内存在没有任何快讯入库的完整小时",
            metric="empty_hours",
            value=zero_hours,
            threshold=0,
            passed=zero_hours == 0,
            detail=(
                f"全库 {len(expected_hours)} 个完整小时中有 {zero_hours} 个没有任何快讯入库"
                if zero_hours
                else "没有零入库的完整小时"
            ),
        ),
    ]


def _check_daily_volume(conn, latest: int) -> list[CheckItem]:
    """以数据最后 7 个完整日为窗口，与前 30 天日中位数比较。"""

    max_day = datetime.fromtimestamp(latest / 1000, TZ).date()
    last_complete = max_day - timedelta(days=1)
    window_days = [
        last_complete - timedelta(days=offset)
        for offset in range(DAILY_WINDOW_DAYS - 1, -1, -1)
    ]
    baseline_days = [
        last_complete - timedelta(days=offset)
        for offset in range(DAILY_WINDOW_DAYS, DAILY_WINDOW_DAYS + DAILY_BASELINE_DAYS)
    ]

    rows = conn.execute(
        "SELECT date(create_time / 1000, 'unixepoch', '+8 hours') AS d, COUNT(*) AS n"
        " FROM sf_news WHERE create_time > 0 GROUP BY d"
    ).fetchall()
    counts = {str(row["d"]): int(row["n"]) for row in rows}
    baseline_values = [counts.get(day.isoformat(), 0) for day in baseline_days]
    if not any(baseline_values):
        return [
            replace(item, detail="基线区间无入库记录")
            for item in _completeness_placeholder("基线区间无入库记录")[2:]
        ]

    baseline = statistics.median(baseline_values)
    if baseline <= 0:
        return [
            replace(item, detail="基线中位数为 0，无法判断")
            for item in _completeness_placeholder("基线中位数为 0，无法判断")[2:]
        ]

    window_values = [counts.get(day.isoformat(), 0) for day in window_days]
    low_threshold = baseline * DAILY_LOW_RATIO
    high_threshold = baseline * DAILY_HIGH_RATIO
    low_days = sum(1 for value in window_values if value < low_threshold)
    high_days = sum(1 for value in window_values if value > high_threshold)

    return [
        CheckItem(
            code="C3",
            level="warning",
            title="每日入库量偏低",
            description=(
                f"数据最后 {DAILY_WINDOW_DAYS} 个完整日的入库量低于前 "
                f"{DAILY_BASELINE_DAYS} 天中位数的 {int(DAILY_LOW_RATIO * 100)}%"
            ),
            metric="low_days",
            value=low_days,
            threshold=round(low_threshold, 2),
            passed=low_days == 0,
            detail=(
                f"最后 {DAILY_WINDOW_DAYS} 个完整日中有 {low_days} 天低于基线 "
                f"{round(baseline, 1)} 条的 {int(DAILY_LOW_RATIO * 100)}%"
                if low_days
                else f"每日入库量均不低于基线 {round(baseline, 1)} 条的 "
                f"{int(DAILY_LOW_RATIO * 100)}%"
            ),
        ),
        CheckItem(
            code="C3",
            level="warning",
            title="每日入库量偏高",
            description=(
                f"数据最后 {DAILY_WINDOW_DAYS} 个完整日的入库量高于前 "
                f"{DAILY_BASELINE_DAYS} 天中位数的 {int(DAILY_HIGH_RATIO * 100)}%"
            ),
            metric="high_days",
            value=high_days,
            threshold=round(high_threshold, 2),
            passed=high_days == 0,
            detail=(
                f"最后 {DAILY_WINDOW_DAYS} 个完整日中有 {high_days} 天高于基线 "
                f"{round(baseline, 1)} 条的 {int(DAILY_HIGH_RATIO * 100)}%"
                if high_days
                else f"每日入库量均不高于基线 {round(baseline, 1)} 条的 "
                f"{int(DAILY_HIGH_RATIO * 100)}%"
            ),
        ),
    ]


def _check_completeness(conn) -> list[CheckItem]:
    bounds = conn.execute(
        "SELECT MIN(create_time) AS earliest, MAX(create_time) AS latest"
        " FROM sf_news WHERE create_time > 0"
    ).fetchone()
    earliest, latest = bounds["earliest"], bounds["latest"]
    if not earliest or not latest:
        return _completeness_placeholder("无入库记录")

    return _check_hourly_coverage(conn, int(earliest), int(latest)) + _check_daily_volume(
        conn, int(latest)
    )


class SinaNewsChecker:
    id = "sina_news"
    name = "新浪财经快讯"
    description = "校验 sf_news / sf_tag / sf_news_tag 的结构约束、字段语义与完整性"

    def run(self, db_path: Path) -> CheckReport:
        started = time.monotonic()
        checked_at = now_iso()
        now_ms = _now_ms()

        with closing(readonly_connect(db_path)) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS rows, MAX(sina_id) AS latest_id,"
                " MIN(create_time) AS earliest_time, MAX(create_time) AS latest_time"
                " FROM sf_news"
            ).fetchone()
            scope = {
                "table": "sf_news",
                "rows": int(row["rows"]),
                "latest_sina_id": row["latest_id"],
                "earliest_create_time": _ms_to_iso(row["earliest_time"]),
                "latest_create_time": _ms_to_iso(row["latest_time"]),
                "window_days": GAP_WINDOW_DAYS,
            }
            items = (
                _check_structure(conn)
                + _check_semantics(conn, now_ms)
                + _check_completeness(conn)
            )

        return CheckReport(
            checker=self.id,
            status="success",
            checked_at=checked_at,
            duration_ms=int((time.monotonic() - started) * 1000),
            scope=scope,
            summary=summarize(items),
            items=items,
        )
