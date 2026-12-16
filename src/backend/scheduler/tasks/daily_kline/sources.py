"""外部数据源：新浪日线（主力）→ 腾讯日线（回退），东财公司行为。

日线优先新浪（akshare，单次返回全历史），失败回退腾讯（按年分块）。
公司行为统一从东财 RPT 报表获取。
"""

from __future__ import annotations

import json
import logging
import math
import re
import time
import urllib.parse
import urllib.request
import warnings
from datetime import date, datetime
from collections.abc import Iterable

from scheduler.lib.daily_kline_types import (
    CorporateAction,
    CorporateActionKind,
    DailyBarRow,
)

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

# ---- 腾讯日线 ----
_TENCENT_URLS = (
    "https://ifzq.gtimg.cn/appstock/app/fqkline/get",
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
)

# ---- 东财公司行为 ----
_EM_DATA_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_EM_SHAREBONUS = "RPT_SHAREBONUS_DET"
_EM_F10_BONUS_URL = (
    "https://emweb.securities.eastmoney.com/PC_HSF10/BonusFinancing/PageAjax"
)

_CASH_RE = re.compile(r"派\s*([0-9]+(?:\.[0-9]+)?)\s*元")
_SONG_RE = re.compile(r"送(?:红股)?\s*([0-9]+(?:\.[0-9]+)?)\s*股?")
_ZHUAN_RE = re.compile(r"转(?:增)?\s*([0-9]+(?:\.[0-9]+)?)\s*股?")
_PEI_RE = re.compile(r"配\s*([0-9]+(?:\.[0-9]+)?)\s*股")
_PEI_PRICE_RE = re.compile(r"配股(?:价|价格)\s*([0-9]+(?:\.[0-9]+)?)\s*元")
_PER_TEN_RE = re.compile(r"(?:^|\D)10\s*(?:送|转|派|配)")


def _ticker_parts(ticker: str) -> tuple[str, str]:
    code, _, suffix = ticker.partition(".")
    if not code or suffix.upper() not in {"SH", "SZ", "BJ"}:
        raise ValueError(f"无法识别的标的代码: {ticker}")
    return code, suffix.upper()


def _http_get_json(
    url: str, params: dict, attempts: int = 3, timeout: float = 20
) -> dict:
    full = url + "?" + urllib.parse.urlencode(params)
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(full, headers=_HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            last_error = exc
            if attempt < attempts:
                time.sleep(0.5 * attempt)
    raise RuntimeError(f"请求失败 {url}: {last_error}") from last_error


# ===================================================================
# 新浪日线（主力数据源）
# ===================================================================


def _sina_symbol(ticker: str) -> str:
    code, _, exchange = ticker.partition(".")
    prefix = {"SH": "sh", "SZ": "sz", "BJ": "bj"}[exchange]
    return prefix + code


def _finite(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _parse_sina_frame(
    ticker: str,
    frame,
    start: date,
    end: date,
) -> list[DailyBarRow]:
    """把新浪日线 DataFrame 转为原始日线，成交量由股换算为手。"""
    rows: list[DailyBarRow] = []
    for record in frame.to_dict("records"):
        raw_date = record.get("date")
        day = (
            raw_date
            if isinstance(raw_date, date)
            else date.fromisoformat(str(raw_date)[:10])
        )
        if day < start or day > end:
            continue
        volume = _finite(record.get("volume"))
        rows.append(
            DailyBarRow(
                code=ticker,
                date=day,
                open=_finite(record.get("open")),
                high=_finite(record.get("high")),
                low=_finite(record.get("low")),
                close=_finite(record.get("close")),
                volume=None if volume is None else volume / 100.0,
                amount=_finite(record.get("amount")),
            )
        )
    rows.sort(key=lambda r: r.date)
    return rows


def fetch_sina_bars(ticker: str, start: date, end: date) -> list[DailyBarRow]:
    """从新浪（akshare）拉取原始不复权日线，单次返回全历史。"""
    import akshare as ak

    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", message=".*股本数据.*")
        frame = ak.stock_zh_a_hist_sina(
            symbol=_sina_symbol(ticker),
            start_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
            adjust="",
        )
    return _parse_sina_frame(ticker, frame, start, end)


# ===================================================================
# 腾讯日线（回退数据源）
# ===================================================================


def _tencent_symbol(ticker: str) -> str:
    code, suffix = _ticker_parts(ticker)
    return {"SH": "sh", "SZ": "sz", "BJ": "bj"}[suffix] + code


def _parse_tencent_day(ticker: str, symbol: str, payload: dict) -> list[DailyBarRow]:
    """解析腾讯 day 序列（不复权）为原始日线。"""
    node = (payload.get("data") or {}).get(symbol) or {}
    raw = node.get("day")
    if raw is None:
        if node.get("qfqday"):
            raise ValueError(f"腾讯返回了复权序列（{ticker}），拒绝用于原始价回测")
        return []

    rows: list[DailyBarRow] = []
    for parts in raw:
        if len(parts) < 6:
            raise ValueError(f"腾讯 K 线字段不足: {parts!r}")
        rows.append(
            DailyBarRow(
                code=ticker,
                date=date.fromisoformat(parts[0]),
                open=float(parts[1]),
                close=float(parts[2]),
                high=float(parts[3]),
                low=float(parts[4]),
                volume=float(parts[5]),
                amount=None,  # 腾讯不提供成交额
            )
        )
    return rows


def fetch_tencent_bars(ticker: str, start: date, end: date) -> list[DailyBarRow]:
    """从腾讯按年分块拉取原始不复权日线。"""
    symbol = _tencent_symbol(ticker)
    merged: dict[date, DailyBarRow] = {}
    total_chunks = end.year - start.year + 1
    logger.info("腾讯回退 %s：%s ~ %s（%d 个年度块）", ticker, start, end, total_chunks)

    errors = 0
    failed_years: list[int] = []
    last_error: Exception | None = None
    for year in range(start.year, end.year + 1):
        chunk_start = max(start, date(year, 1, 1))
        chunk_end = min(end, date(year, 12, 31))
        payload = None
        last_attempt_error: Exception | None = None
        for url in _TENCENT_URLS:
            try:
                payload = _http_get_json(
                    url,
                    {"param": f"{symbol},day,{chunk_start},{chunk_end},640,"},
                    attempts=1,
                    timeout=10,
                )
                break
            except Exception as exc:
                last_attempt_error = exc
        if payload is None:
            errors += 1
            failed_years.append(year)
            last_error = last_attempt_error
            logger.warning("腾讯 %s %d 年块失败: %s", ticker, year, last_error)
            if not merged and errors >= 3:
                raise RuntimeError(
                    f"腾讯行情连续 {errors} 个年度块不可用；中止 {ticker}"
                )
            continue
        for row in _parse_tencent_day(ticker, symbol, payload):
            merged[row.date] = row
        time.sleep(0.05)

    if failed_years:
        raise RuntimeError(
            f"腾讯 {ticker} 有 {len(failed_years)} 个年度块失败"
            f"（{failed_years[0]}~{failed_years[-1]}），"
            f"已放弃该标的：{last_error}"
        )
    return [merged[key] for key in sorted(merged)]


# ===================================================================
# 日线获取入口：新浪 → 腾讯
# ===================================================================


def fetch_daily_bars(
    ticker: str, start: date, end: date
) -> tuple[list[DailyBarRow], str]:
    """抓取原始日线，优先新浪，失败回退腾讯。

    Returns:
        (rows, source)，source 为 "sina" / "tencent" / "none"。
    """
    # 1. 尝试新浪
    try:
        rows = fetch_sina_bars(ticker, start, end)
        if rows:
            return rows, "sina"
    except Exception as exc:
        logger.warning("新浪日线不可用，回退腾讯：%s", exc)

    # 2. 回退腾讯
    try:
        rows = fetch_tencent_bars(ticker, start, end)
        if rows:
            return rows, "tencent"
    except Exception as exc:
        logger.warning("腾讯日线也不可用：%s", exc)

    return [], "none"


# ===================================================================
# 公司行为（东财 RPT + F10 兜底）
# ===================================================================


def _kind_for(cash: float, share: float, rights: float) -> CorporateActionKind:
    if cash > 0 and (share != 0 or rights > 0):
        return CorporateActionKind.MIXED
    if cash > 0:
        return CorporateActionKind.CASH_DIVIDEND
    if share < 0:
        return CorporateActionKind.CONSOLIDATION
    if share > 0:
        return CorporateActionKind.SHARE_DIVIDEND
    return CorporateActionKind.RIGHTS_ISSUE


def _parse_ratio(value: object) -> float:
    return float(value) if value not in (None, "") else 0.0


def _parse_rpt_actions(
    ticker: str,
    rows: Iterable[dict],
    start: date,
    end: date,
) -> list[CorporateAction]:
    """解析东财 RPT_SHAREBONUS_DET 为每股口径公司行为。"""
    merged: dict[date, dict[str, float]] = {}

    for row in rows:
        raw_date = row.get("EX_DIVIDEND_DATE")
        if not raw_date:
            continue
        ex_date = date.fromisoformat(str(raw_date)[:10])
        if ex_date < start or ex_date > end:
            continue

        cash = _parse_ratio(row.get("PRETAX_BONUS_RMB")) / 10.0
        total_ratio = row.get("BONUS_IT_RATIO")
        if total_ratio is None:
            total_ratio = _parse_ratio(row.get("BONUS_RATIO")) + _parse_ratio(
                row.get("IT_RATIO")
            )
        share = _parse_ratio(total_ratio) / 10.0

        if cash == 0 and share == 0:
            continue

        bucket = merged.setdefault(
            ex_date,
            {"cash": 0.0, "share": 0.0, "rights": 0.0, "rights_price": 0.0},
        )
        bucket["cash"] += cash
        bucket["share"] += share

    actions: list[CorporateAction] = []
    for ex_date in sorted(merged):
        item = merged[ex_date]
        c = round(item["cash"], 6)
        s = round(item["share"], 6)
        r_val = round(item["rights"], 6)
        if c == 0 and s == 0 and r_val == 0:
            continue
        actions.append(
            CorporateAction(
                ticker=ticker,
                ex_date=ex_date,
                cash_per_share=c,
                share_per_share=s,
                rights_per_share=r_val,
                rights_price=round(item["rights_price"], 6),
                kind=_kind_for(c, s, r_val),
            )
        )
    return actions


def _ratios_from_plan(profile: str) -> tuple[float, float, float, float]:
    """从 F10 的 IMPL_PLAN_PROFILE 文本解析每股口径比例。"""
    scale = 10.0 if _PER_TEN_RE.search(profile) else 1.0
    cash = sum(float(m) for m in _CASH_RE.findall(profile)) / scale
    song = sum(float(m) for m in _SONG_RE.findall(profile)) / scale
    zhuan = sum(float(m) for m in _ZHUAN_RE.findall(profile)) / scale
    rights = sum(float(m) for m in _PEI_RE.findall(profile)) / scale
    price_match = _PEI_PRICE_RE.search(profile)
    rights_price = float(price_match.group(1)) if price_match else 0.0
    return cash, song + zhuan, rights, rights_price


def _parse_f10_actions(
    ticker: str, rows: Iterable[dict], start: date, end: date
) -> list[CorporateAction]:
    """解析东财 F10 BonusFinancing（退市股兜底）。"""
    merged: dict[date, dict[str, float]] = {}
    for row in rows:
        if row.get("ASSIGN_PROGRESS") != "实施方案":
            continue
        raw_date = row.get("EX_DIVIDEND_DATE")
        if not raw_date:
            continue
        ex_date = date.fromisoformat(str(raw_date)[:10])
        if ex_date < start or ex_date > end:
            continue

        profile = str(row.get("IMPL_PLAN_PROFILE") or "")
        cash, share, rights, rights_price = _ratios_from_plan(profile)
        if cash == 0 and share == 0 and rights == 0:
            continue

        bucket = merged.setdefault(
            ex_date,
            {"cash": 0.0, "share": 0.0, "rights": 0.0, "rights_price": 0.0},
        )
        bucket["cash"] += cash
        bucket["share"] += share
        bucket["rights"] += rights
        bucket["rights_price"] = max(bucket["rights_price"], rights_price)

    actions: list[CorporateAction] = []
    for ex_date in sorted(merged):
        item = merged[ex_date]
        actions.append(
            CorporateAction(
                ticker=ticker,
                ex_date=ex_date,
                cash_per_share=round(item["cash"], 6),
                share_per_share=round(item["share"], 6),
                rights_per_share=round(item["rights"], 6),
                rights_price=round(item["rights_price"], 6),
                kind=_kind_for(item["cash"], item["share"], item["rights"]),
            )
        )
    return actions


def fetch_corporate_actions(
    ticker: str, start: date, end: date
) -> list[CorporateAction]:
    """从东财拉取公司行为；RPT 报表无数据时回退 F10。"""
    code, _ = _ticker_parts(ticker)
    page = 1
    page_size = 500
    rows: list[dict] = []
    while True:
        payload = _http_get_json(
            _EM_DATA_URL,
            {
                "reportName": _EM_SHAREBONUS,
                "columns": "ALL",
                "filter": f'(SECURITY_CODE="{code}")',
                "pageNumber": str(page),
                "pageSize": str(page_size),
                "sortColumns": "EX_DIVIDEND_DATE",
                "sortTypes": "1",
                "source": "WEB",
                "client": "WEB",
            },
        )
        result = payload.get("result") or {}
        batch = result.get("data") or []
        rows.extend(batch)
        pages = int(result.get("pages") or 0)
        if not batch or page >= pages:
            break
        page += 1

    actions = _parse_rpt_actions(ticker, rows, start, end)
    if actions:
        return actions

    # 退市股回退 F10
    code2, suffix = _ticker_parts(ticker)
    f10_payload = _http_get_json(
        _EM_F10_BONUS_URL,
        {"code": f"{suffix}{code2}"},
    )
    return _parse_f10_actions(
        ticker, f10_payload.get("fhyx") or [], start, end
    )