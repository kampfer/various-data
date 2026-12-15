"""新浪财经快讯抓取任务。

每次运行先抓最新一页落库，再补跑库内最新记录与接口之间的缺口：
单次最多补 ``MAX_BACKFILL_PAGES`` 页、页间间隔 ``PAGE_INTERVAL_SECONDS`` 秒，
每页写入后立即提交并把补跑游标持久化到业务库 ``app_state``，请求失败可续跑，
已成功抓到的数据不会因为后续页面失败而丢失。
"""

from __future__ import annotations

import json
import logging
import time
from contextlib import closing
from datetime import datetime

import requests

from scheduler.config import Config
from scheduler.lib import db
from scheduler.lib.tasklock import TaskLockBusy, exclusive_lock

FEED_URL = "https://zhibo.sina.com.cn/api/zhibo/feed"
TIMEOUT = (30, 30)  # (连接, 读取) 秒
# 与业务库同目录的锁文件，防止定时任务与手动 --run-once 并发操作补跑游标。
LOCK_FILE_NAME = "sina_news.lock"
# 单次任务最多补跑的页数（不含最新页），避免积压时连续请求被限流。
MAX_BACKFILL_PAGES = 10
# 补跑翻页之间的间隔，降低被接口限流的概率。
PAGE_INTERVAL_SECONDS = 1.0
# 补跑进度：已连续覆盖到的最旧 sina_id 与本次补跑的下界（进入补跑时的库内水位）。
BACKFILL_CURSOR = "sina_backfill_cursor"
BACKFILL_TARGET = "sina_backfill_target"
# 接口已回溯到的最旧 id；低于它的断层无法回补，不再重复触发。
BACKFILL_FLOOR = "sina_backfill_floor"
# 库内时间断层检测：相邻快讯时间差超过阈值视为漏抓（用于补回旧逻辑跳过的缺口）。
GAP_THRESHOLD_SECONDS = 6 * 3600
GAP_SCAN_DAYS = 30
# 单次补跑结果：追平、到达单次页数上限、到达接口可回溯的最旧位置。
BACKFILL_DONE = "done"
BACKFILL_PENDING = "pending"
BACKFILL_EXHAUSTED = "exhausted"

logger = logging.getLogger("scheduler")


class SinaFeedError(RuntimeError):
    """新浪快讯接口返回异常。"""


def _base_params() -> dict:
    return {
        "callback": "jQuery123",
        "page": 1,
        "page_size": 100,
        "zhibo_id": 152,
        "tag_id": 0,
        "dire": "f",
        "dpc": 1,
        "pageSize": 100,
        "id": None,
        "type": None,
        "_": int(datetime.now().timestamp() * 1000),
    }


def _fetch(params: dict) -> dict:
    payload = dict(params)
    try:
        response = requests.get(FEED_URL, params=payload, timeout=TIMEOUT)
    except requests.RequestException as exc:
        raise SinaFeedError(f"请求新浪快讯接口失败: {exc}") from exc

    if not response.ok:
        raise SinaFeedError(f"新浪快讯接口返回 HTTP {response.status_code}")

    text = response.text.strip()
    start = text.find("(")
    if start < 0:
        raise SinaFeedError("新浪快讯接口响应不是预期的 JSONP 格式")

    # 响应形如 try{jQuery123({...});}catch(e){};，用 raw_decode 只取第一个 JSON 值，
    # 忽略 JSONP 包装与尾部的 ";}" 等字符。
    try:
        data, _ = json.JSONDecoder().raw_decode(text[start + 1 :])
    except json.JSONDecodeError as exc:
        raise SinaFeedError(f"新浪快讯接口响应无法解析: {exc}") from exc

    code = data.get("result", {}).get("status", {}).get("code")
    if code != 0:
        raise SinaFeedError(f"新浪快讯接口业务状态码非 0: {code}")

    feed = data.get("result", {}).get("data", {}).get("feed")
    if not isinstance(feed, dict):
        raise SinaFeedError("新浪快讯接口响应缺少 feed 数据")
    return feed


def crawl_latest() -> dict:
    """抓取最新一页原始 feed（含 list 与 min_id）。"""

    return _fetch(_base_params())


def crawl_before(cursor: int) -> dict:
    """抓取比 cursor 更旧的一页原始 feed。"""

    params = dict(_base_params())
    params["id"] = cursor
    params["type"] = 1
    return _fetch(params)


def _create_time_millis(raw: str) -> int:
    parsed = datetime.strptime(raw, "%Y-%m-%d %H:%M:%S")
    return int(parsed.timestamp() * 1000)


def _insert_feeds(conn, feeds: list[dict]) -> int:
    sina_ids = [int(item["id"]) for item in feeds]
    existing = db.get_existing_sina_ids(conn, sina_ids)
    inserted = 0

    for item in feeds:
        sina_id = int(item["id"])
        if sina_id in existing:
            continue

        news_id = db.insert_news(
            conn,
            sina_id=sina_id,
            create_time=_create_time_millis(item["create_time"]),
            content=item["rich_text"],
            url=item["docurl"],
            significance=0,
        )
        existing.add(sina_id)
        if news_id is None:
            continue

        for tag in item.get("tag") or []:
            tag_name = tag["name"]
            tag_id = db.get_tag_id_by_name(conn, tag_name)
            if tag_id is None:
                tag_id = db.insert_tag(
                    conn,
                    name=tag_name,
                    is_sina_tag=True,
                    sina_id=str(tag.get("id", "")),
                )
            db.link_news_tag(conn, news_id, tag_id)

        inserted += 1

    return inserted


def _find_gap(conn, now_ms: int) -> tuple[int, int] | None:
    """找出最近 GAP_SCAN_DAYS 天内最大的时间断层，返回（较新 id, 较旧 id）。"""

    since_ms = now_ms - GAP_SCAN_DAYS * 86400 * 1000
    row = conn.execute(
        """
        WITH ordered AS (
            SELECT sina_id AS cur_id,
                   create_time AS cur_ms,
                   LAG(sina_id) OVER (ORDER BY create_time, sina_id) AS prev_id,
                   LAG(create_time) OVER (ORDER BY create_time, sina_id) AS prev_ms
            FROM sf_news
            WHERE create_time >= ?
        )
        SELECT cur_id, prev_id
        FROM ordered
        WHERE prev_ms IS NOT NULL AND cur_ms - prev_ms > ?
        ORDER BY cur_ms - prev_ms DESC
        LIMIT 1
        """,
        (since_ms, GAP_THRESHOLD_SECONDS * 1000),
    ).fetchone()
    if row is None:
        return None
    return int(row["cur_id"]), int(row["prev_id"])


def _load_backfill(conn) -> tuple[int | None, int | None]:
    cursor = db.get_app_state(conn, BACKFILL_CURSOR)
    target = db.get_app_state(conn, BACKFILL_TARGET)
    if cursor is None or target is None:
        return None, None
    return int(cursor), int(target)


def _save_backfill(conn, cursor: int, target: int) -> None:
    db.set_app_state(conn, BACKFILL_CURSOR, str(cursor))
    db.set_app_state(conn, BACKFILL_TARGET, str(target))


def _clear_backfill(conn) -> None:
    db.delete_app_state(conn, BACKFILL_CURSOR)
    db.delete_app_state(conn, BACKFILL_TARGET)


def _run_backfill(conn, cursor: int, target: int) -> tuple[int, int, str, int]:
    """从 cursor 向更旧方向补抓，最多 MAX_BACKFILL_PAGES 页。

    每页写入后立即提交，并把游标更新为已覆盖到的最旧 id；返回
    （新增条数, 补跑页数, 结果, 最终游标），结果为 BACKFILL_DONE /
    BACKFILL_PENDING / BACKFILL_EXHAUSTED。
    """

    inserted = 0
    pages = 0
    for _ in range(MAX_BACKFILL_PAGES):
        if cursor <= target:
            return inserted, pages, BACKFILL_DONE, cursor
        time.sleep(PAGE_INTERVAL_SECONDS)
        feed = crawl_before(cursor)
        inserted += _insert_feeds(conn, feed["list"])
        pages += 1
        next_cursor = int(feed["min_id"])
        if next_cursor >= cursor:
            # 接口不再返回更旧的数据，说明已到可回溯的最旧位置，继续重试只会反复失败
            logger.warning(
                "新浪快讯补跑已到达接口可回溯的最旧位置（cursor=%s, target=%s），"
                "更早的历史无法回补，清理补跑状态",
                cursor,
                target,
            )
            return inserted, pages, BACKFILL_EXHAUSTED, cursor
        cursor = next_cursor
        db.set_app_state(conn, BACKFILL_CURSOR, str(cursor))
        conn.commit()
    return inserted, pages, BACKFILL_PENDING, cursor


def run(config: Config) -> None:
    """抓取入口：同一时间只允许一个进程执行，避免并发覆盖补跑游标。"""

    lock_path = config.db_path.parent / LOCK_FILE_NAME
    try:
        with exclusive_lock(lock_path):
            _run_locked(config)
    except TaskLockBusy:
        logger.warning("新浪快讯抓取已在其他进程中运行，本次跳过")


def _run_locked(config: Config) -> None:
    started = time.monotonic()
    with closing(db.connect_business_db(config.db_path)) as conn:
        db.ensure_schema(conn)
        prev_max = db.get_latest_sina_id(conn)
        latest = crawl_latest()
        inserted = _insert_feeds(conn, latest["list"])
        conn.commit()

        cursor, target = _load_backfill(conn)
        floor_raw = db.get_app_state(conn, BACKFILL_FLOOR)
        floor_id = int(floor_raw) if floor_raw else None

        if cursor is not None:
            # 补跑期间新增超过一页时游标回退，避免新出现的缺口被跳过
            if prev_max is not None and latest["list"] and latest["min_id"] > prev_max:
                cursor = int(latest["min_id"])
                _save_backfill(conn, cursor, target)
                conn.commit()
        elif prev_max is not None and latest["list"] and latest["min_id"] > prev_max:
            # 最新页与库内水位之间存在缺口，登记补跑
            cursor = int(latest["min_id"])
            target = prev_max
            _save_backfill(conn, cursor, target)
            conn.commit()
        elif prev_max is not None:
            # 水位已被旧逻辑推到最新时，靠库内时间断层找回历史缺口
            gap = _find_gap(conn, int(datetime.now().timestamp() * 1000))
            if gap is not None:
                newer_id, older_id = gap
                if floor_id is None or older_id >= floor_id:
                    cursor, target = newer_id, older_id
                    _save_backfill(conn, cursor, target)
                    conn.commit()
                    logger.info(
                        "新浪快讯检测到库内时间断层: %d -> %d，开始补跑",
                        older_id,
                        newer_id,
                    )

        if cursor is None:
            logger.info(
                "新浪快讯抓取完成: 抓取 %d 条, 新增 %d 条, 耗时 %.1fs",
                len(latest["list"]),
                inserted,
                time.monotonic() - started,
            )
            return

        extra, pages, outcome, final_cursor = _run_backfill(conn, cursor, target)
        inserted += extra
        if outcome == BACKFILL_EXHAUSTED:
            # 记录接口可回溯的最旧位置，避免同一断层每轮重复触发
            db.set_app_state(conn, BACKFILL_FLOOR, str(final_cursor))
        if outcome != BACKFILL_PENDING:
            _clear_backfill(conn)
            conn.commit()
        if outcome == BACKFILL_DONE:
            note = "，积压已追平"
        elif outcome == BACKFILL_EXHAUSTED:
            note = "，已到达接口可回溯的最旧位置，更早数据无法回补"
        else:
            note = f"，仍有积压，下次继续（单次上限 {MAX_BACKFILL_PAGES} 页）"
        logger.info(
            "新浪快讯抓取完成: 新增 %d 条（补跑 %d 条/%d 页）, 耗时 %.1fs%s",
            inserted,
            extra,
            pages,
            time.monotonic() - started,
            note,
        )
