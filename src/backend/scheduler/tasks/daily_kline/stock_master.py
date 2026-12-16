"""A 股证券主数据抓取、规范化、合并。

数据来源：
  - 上交所全量（含退市日期）
  - 深交所终止上市名单（深市在市标的由东财补全）
  - 东财 F10 基本信息（补 list_date、交叉校验）
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, replace
from datetime import date, datetime
from collections.abc import Iterable, Sequence

from scheduler.tasks.daily_kline.schema import connect, resolve_db_path
from scheduler.tasks.daily_kline.store import upsert_stock_master, utc_now_iso

logger = logging.getLogger(__name__)

_SSE_URL = "https://query.sse.com.cn/commonQuery.do"
_SSE_SQL_ID = "COMMON_SSE_CP_GPJCTPZ_GPLB_GP_L"
_SZSE_URL = "https://www.szse.cn/api/report/ShowReport/data"
_EM_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_EM_REPORT = "RPT_F10_BASIC_ORGINFO"

LIST_DATE_OVERRIDES: dict[str, date] = {
    "000003.SZ": date(1991, 7, 3),
}

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
}

_SH_PREFIXES = ("600", "601", "603", "605", "688", "689")
_SZ_PREFIXES = ("000", "001", "002", "003", "300", "301")

KNOWN_SAMPLES: dict[str, date] = {
    "600001.SH": date(2009, 12, 29),
    "000003.SZ": date(2002, 6, 14),
    "000004.SZ": date(2026, 7, 14),
}


@dataclass(frozen=True)
class StockMasterRow:
    code: str
    name: str
    exchange: str
    board: str
    list_date: date | None
    delist_date: date | None
    source: str

    def to_record(self) -> dict:
        return {
            "code": self.code,
            "name": self.name,
            "exchange": self.exchange,
            "board": self.board,
            "list_date": self.list_date.isoformat() if self.list_date else None,
            "delist_date": self.delist_date.isoformat() if self.delist_date else None,
            "source": self.source,
        }


def _http_get_json(url: str, params: dict, referer: str, attempts: int = 3) -> dict | list:
    full = url + "?" + urllib.parse.urlencode(params)
    headers = dict(_HEADERS, Referer=referer)
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(full, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except Exception as exc:
            last_error = exc
            if attempt < attempts:
                time.sleep(0.5 * attempt)
    raise RuntimeError(f"请求失败 {url}: {last_error}") from last_error


def _parse_date(value: object) -> date | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text in {"-", "--", "0"}:
        return None
    text = text.replace("/", "-")
    if len(text) == 8 and text.isdigit():
        return datetime.strptime(text, "%Y%m%d").date()
    return date.fromisoformat(text[:10])


def board_for(code: str, exchange: str) -> str:
    if exchange == "BJ":
        return "bse"
    if code.startswith(("688", "689")):
        return "star"
    if code.startswith(("300", "301")):
        return "gem"
    return "main"


def normalize_code(raw_code: object, secucode: object = None) -> tuple[str, str] | None:
    """规范化代码，返回 (code, exchange)；非 A 股返回 None。"""
    if raw_code is None:
        return None
    code = str(raw_code).strip()
    if "." in code:
        code = code.split(".", 1)[0]
    if not (len(code) == 6 and code.isdigit()):
        return None

    suffix = ""
    if secucode:
        parts = str(secucode).strip().upper().split(".")
        if len(parts) == 2:
            suffix = parts[1]
            if suffix not in {"SH", "SZ", "BJ"}:
                return None

    if code.startswith(_SH_PREFIXES):
        inferred = "SH"
    elif code.startswith(_SZ_PREFIXES):
        inferred = "SZ"
    elif code.startswith(("4", "8", "92")):
        inferred = "BJ"
    else:
        return None

    if suffix and suffix != inferred:
        return None
    exchange = suffix or inferred
    return f"{code}.{exchange}", exchange


def _make_row(raw_code, name, list_date, delist_date, source, secucode=None):
    normalized = normalize_code(raw_code, secucode)
    if normalized is None:
        return None
    code, exchange = normalized
    return StockMasterRow(
        code=code,
        name=str(name or "").strip(),
        exchange=exchange,
        board=board_for(code, exchange),
        list_date=_parse_date(list_date),
        delist_date=_parse_date(delist_date),
        source=source,
    )


# ---- 抓取 ----


def fetch_sse_stock_list() -> list[StockMasterRow]:
    """抓取上交所 A 股全量清单（含退市日期）。"""
    logger.info("抓取上交所 A 股清单")
    rows: list[StockMasterRow] = []
    page = 1
    while True:
        payload = _http_get_json(
            _SSE_URL,
            {
                "sqlId": _SSE_SQL_ID,
                "isPagination": "true",
                "pageHelp.pageSize": "10000",
                "pageHelp.pageNo": str(page),
                "pageHelp.beginPage": str(page),
                "pageHelp.cacheSize": "1",
                "pageHelp.endPage": str(page),
            },
            referer="https://www.sse.com.cn/",
        )
        for raw in (payload.get("result") if isinstance(payload, dict) else payload or []):
            row = _make_row(
                raw.get("A_STOCK_CODE"), raw.get("COMPANY_ABBR"),
                raw.get("LIST_DATE"), raw.get("DELIST_DATE"), "sse",
            )
            if row:
                rows.append(row)
        page_help = payload.get("pageHelp") if isinstance(payload, dict) else None
        pages = int((page_help or {}).get("pageCount") or 1)
        logger.info("上交所第 %d/%d 页：累计 %d 行", page, pages, len(rows))
        if page >= pages:
            break
        page += 1
    logger.info("上交所清单：%d 行", len(rows))
    return rows


def fetch_szse_delisted() -> list[StockMasterRow]:
    """抓取深交所终止上市名单。"""
    logger.info("抓取深交所终止上市名单")
    rows: list[StockMasterRow] = []
    page = 1
    while True:
        payload = _http_get_json(
            _SZSE_URL,
            {
                "SHOWTYPE": "JSON",
                "CATALOGID": "1793_ssgs",
                "TABKEY": "tab2",
                "PAGENO": str(page),
            },
            referer="https://www.szse.cn/",
        )
        nodes = payload if isinstance(payload, list) else [payload]
        node = next(
            (item for item in nodes if isinstance(item, dict) and item.get("data")), None
        )
        if node is None:
            break
        for raw in node.get("data") or []:
            row = _make_row(raw.get("zqdm"), raw.get("zqjc"),
                          raw.get("ssrq"), raw.get("zzrq"), "szse")
            if row:
                rows.append(row)
        metadata = node.get("metadata") or {}
        pages = int(node.get("pagecount") or node.get("pageCount")
                    or metadata.get("pagecount") or 1)
        logger.info("深交所第 %d/%d 页：累计 %d", page, pages, len(rows))
        if page >= pages:
            break
        page += 1
    return rows


def fetch_eastmoney_stock_list() -> list[StockMasterRow]:
    """抓取东财 F10 全量基本信息（补上市日期）。"""
    logger.info("抓取东财 F10 基本信息")
    rows: list[StockMasterRow] = []
    page = 1
    while True:
        payload = _http_get_json(
            _EM_URL,
            {
                "reportName": _EM_REPORT,
                "columns": (
                    "SECURITY_CODE,SECURITY_NAME_ABBR,LISTING_DATE,"
                    "SECURITY_TYPE,SECUCODE"
                ),
                "pageNumber": str(page),
                "pageSize": "500",
                "source": "WEB",
                "client": "WEB",
            },
            referer="https://data.eastmoney.com/",
        )
        result = (payload.get("result") or {}) if isinstance(payload, dict) else {}
        for raw in result.get("data") or []:
            row = _make_row(
                raw.get("SECURITY_CODE"), raw.get("SECURITY_NAME_ABBR"),
                raw.get("LISTING_DATE"), None, "em",
                secucode=raw.get("SECUCODE"),
            )
            if row:
                rows.append(row)
        pages = int(result.get("pages") or 0)
        logger.info("东财第 %d/%s 页：累计 %d", page, pages or "?", len(rows))
        if not result.get("data") or page >= pages:
            break
        page += 1
    return rows


# ---- 合并与校验 ----


def merge_stock_master(
    sse_rows: Sequence[StockMasterRow],
    szse_rows: Sequence[StockMasterRow],
    em_rows: Sequence[StockMasterRow],
) -> list[StockMasterRow]:
    """按交易所 > 东财的优先级合并清单。"""
    merged: dict[str, StockMasterRow] = {}

    for row in sse_rows:
        merged[row.code] = row

    for row in szse_rows:
        existing = merged.get(row.code)
        if existing is None:
            merged[row.code] = row
        elif existing.delist_date is None and row.delist_date is not None:
            merged[row.code] = replace(existing, delist_date=row.delist_date)

    for row in em_rows:
        existing = merged.get(row.code)
        if existing is None:
            merged[row.code] = row
            continue
        if existing.list_date is None and row.list_date is not None:
            merged[row.code] = replace(
                existing, list_date=row.list_date,
                name=existing.name or row.name,
                source=f"{existing.source}+em",
            )
        elif not existing.name and row.name:
            merged[row.code] = replace(existing, name=row.name)

    for code, day in LIST_DATE_OVERRIDES.items():
        existing = merged.get(code)
        if existing is None or existing.list_date == day:
            continue
        logger.warning("%s 上市日按公告校正：%s → %s", code, existing.list_date, day)
        merged[code] = replace(
            existing, list_date=day, source=f"{existing.source}+override",
        )

    return [merged[code] for code in sorted(merged)]


def validate_stock_master(
    rows: Sequence[StockMasterRow],
    *,
    min_total: int = 4000,
    min_delisted: int = 100,
) -> None:
    """校验合并后的证券主数据。"""
    problems: list[str] = []
    seen: set[str] = set()
    delisted = 0

    for row in rows:
        if row.code in seen:
            problems.append(f"重复代码 {row.code}")
            continue
        seen.add(row.code)
        if row.list_date is not None and row.delist_date is not None:
            if row.list_date >= row.delist_date:
                problems.append(
                    f"{row.code} 上市日 {row.list_date} 不早于退市日 {row.delist_date}"
                )
        if row.delist_date is not None:
            delisted += 1

    by_code = {row.code: row for row in rows}
    for code, expected in KNOWN_SAMPLES.items():
        row = by_code.get(code)
        if row is None:
            problems.append(f"缺少已知样本 {code}")
        elif row.delist_date != expected:
            problems.append(f"{code} 退市日应为 {expected}，实际为 {row.delist_date}")
    market_row = by_code.get("600519.SH")
    if market_row is not None and market_row.delist_date is not None:
        problems.append("600519.SH 应为在市标的")

    if len(rows) < min_total:
        problems.append(f"清单总量 {len(rows)} < {min_total}")
    if delisted < min_delisted:
        problems.append(f"退市标的数量 {delisted} < {min_delisted}")

    if problems:
        raise ValueError("证券主数据校验失败：" + "; ".join(problems))


def fetch_stock_master(*, validate: bool = True) -> list[StockMasterRow]:
    """抓取并合并三大来源的证券主数据。"""
    sse_rows = fetch_sse_stock_list()
    szse_rows = fetch_szse_delisted()
    em_rows = fetch_eastmoney_stock_list()
    rows = merge_stock_master(sse_rows, szse_rows, em_rows)
    if validate:
        validate_stock_master(rows)
    delisted = sum(1 for r in rows if r.delist_date is not None)
    logger.info("证券主数据合并完成：%d 行（退市 %d）", len(rows), delisted)
    return rows


def refresh_stock_master(db_path: str | None = None, *, validate: bool = True) -> int:
    """抓取证券主数据并写入数据库，返回写入行数。"""
    rows = fetch_stock_master(validate=validate)
    conn = connect(resolve_db_path(db_path))
    try:
        count = upsert_stock_master(
            conn, [row.to_record() for row in rows], "exchange+em", utc_now_iso(),
        )
        logger.info("stock_master 写入完成：%d 行", count)
        return count
    finally:
        conn.close()