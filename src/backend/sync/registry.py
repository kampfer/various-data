"""可同步库注册表：表策略声明、计划协议、只读连接与通用同步引擎。

注册表即「可同步边界」：只有注册的逻辑库可经 /api/sync 访问，
调度器账本（scheduler.db）为服务端私有运行状态，不注册。
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Protocol

if TYPE_CHECKING:
    from scheduler.config import Config

MODE_FULL = "full"
MODE_APPEND = "append"
MODE_WINDOW = "window"


@dataclass(frozen=True)
class TablePlan:
    """单表同步策略。

    - full：忽略客户端水位，每次返回全表（客户端整表替换）；
    - append：返回水位列之后的新行（客户端按 PK upsert）；
    - window：返回日期不早于「客户端水位 − overlap_days」的行，
      重叠天数由服务端声明，客户端无需感知。
    """

    name: str
    mode: str
    pk: tuple[str, ...]
    watermark_col: str | None = None
    overlap_days: int = 0


class SyncPlan(Protocol):
    """每库同步计划：声明表策略并实现握手/增量/快照。"""

    name: str
    db_path: Path
    schema_version: str
    tables: tuple[TablePlan, ...]

    def manifest(self) -> dict: ...

    def delta(self, watermarks: dict[str, str]) -> dict: ...

    def snapshot(self) -> Path:
        """返回临时快照文件路径，路由负责流式发送与清理。"""
        ...


SyncRegistry = dict[str, SyncPlan]


def open_readonly(db_path: Path) -> sqlite3.Connection:
    """打开每请求独立的只读连接；文件缺失显式报错，绝不创建库文件。"""

    if not db_path.exists():
        raise FileNotFoundError(f"数据库文件不存在: {db_path}")
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def build_registry(
    config: Config, market_db_path: Path | None = None
) -> SyncRegistry:
    """注册可同步库：market（行情）与 sinaFinancialNews（业务）；账本不注册。"""

    from sync.market import MarketSyncPlan
    from sync.sina_financial_news import SinaFinancialNewsSyncPlan

    return {
        "market": MarketSyncPlan(market_db_path or config.market_db_path),
        "sinaFinancialNews": SinaFinancialNewsSyncPlan(config.db_path),
    }


# ---------------------------------------------------------------- 通用引擎


def table_columns(conn: sqlite3.Connection, table: str) -> list[dict]:
    """PRAGMA table_info 现算列结构，供客户端检测结构漂移。"""

    return [
        {"name": row["name"], "type": row["type"], "pk": row["pk"]}
        for row in conn.execute(f"PRAGMA table_info({table})")
    ]


def table_stats(
    conn: sqlite3.Connection,
    plan: TablePlan,
    *,
    count: int | None = None,
    watermark: object = None,
) -> dict:
    """单表 count/watermark/pk/mode/columns；可传入 meta 缓存值免全表扫描。"""

    if count is None:
        count = conn.execute(f"SELECT COUNT(*) FROM {plan.name}").fetchone()[0]
    if watermark is None and plan.watermark_col:
        watermark = conn.execute(
            f"SELECT MAX({plan.watermark_col}) FROM {plan.name}"
        ).fetchone()[0]
    return {
        "count": count,
        "watermark": watermark,
        "pk": list(plan.pk),
        "mode": plan.mode,
        "columns": table_columns(conn, plan.name),
    }


def validate_watermarks(
    tables: tuple[TablePlan, ...], watermarks: dict[str, str]
) -> None:
    """未知表名或非法水位格式抛 ValueError，由路由转 422。"""

    known = {plan.name: plan for plan in tables}
    for name in watermarks:
        if name not in known:
            raise ValueError(f"未注册的表名: {name}")
    for plan in tables:
        raw = watermarks.get(plan.name)
        if raw is None or plan.mode == MODE_FULL:
            continue
        if plan.mode == MODE_APPEND:
            try:
                int(raw)
            except ValueError:
                raise ValueError(f"表 {plan.name} 水位必须为整数: {raw!r}") from None
        elif plan.mode == MODE_WINDOW:
            try:
                date.fromisoformat(raw)
            except ValueError:
                raise ValueError(
                    f"表 {plan.name} 水位必须为 YYYY-MM-DD 日期: {raw!r}"
                ) from None


def _select_rows(conn: sqlite3.Connection, plan: TablePlan, where: str = "", params: tuple = ()) -> list[dict]:
    # rowid 水位表需把 rowid 带回，客户端才能推进水位
    cols = "rowid, *" if plan.watermark_col == "rowid" else "*"
    sql = f"SELECT {cols} FROM {plan.name}"
    if where:
        sql += f" WHERE {where}"
    return [dict(row) for row in conn.execute(sql, params)]


def compute_delta(
    conn: sqlite3.Connection,
    tables: tuple[TablePlan, ...],
    watermarks: dict[str, str],
    backfill: Callable[[sqlite3.Connection, TablePlan, str], Iterable[dict]] | None = None,
) -> dict:
    """按表策略计算行集；调用方须已 BEGIN，保证跨表一致性切片。"""

    out: dict[str, dict] = {}
    for plan in tables:
        raw = watermarks.get(plan.name)
        if plan.mode == MODE_FULL or raw is None:
            rows = _select_rows(conn, plan)
        elif plan.mode == MODE_APPEND:
            rows = _select_rows(
                conn, plan, f"{plan.watermark_col} > ?", (int(raw),)
            )
        else:  # window
            cutoff = (
                date.fromisoformat(raw) - timedelta(days=plan.overlap_days)
            ).isoformat()
            merged = {
                tuple(row[col] for col in plan.pk): row
                for row in _select_rows(
                    conn, plan, f"{plan.watermark_col} >= ?", (cutoff,)
                )
            }
            if backfill is not None:
                for row in backfill(conn, plan, raw):
                    merged.setdefault(tuple(row[col] for col in plan.pk), row)
            rows = [merged[key] for key in sorted(merged)]
        out[plan.name] = {"mode": plan.mode, "rows": rows}
    return out


def run_delta(
    db_path: Path,
    tables: tuple[TablePlan, ...],
    watermarks: dict[str, str],
    version_fn: Callable[[sqlite3.Connection], str],
    backfill: Callable[[sqlite3.Connection, TablePlan, str], Iterable[dict]] | None = None,
) -> dict:
    """单读事务一致性增量：BEGIN 后计算 version 与全部表行集。"""

    validate_watermarks(tables, watermarks)
    conn = open_readonly(db_path)
    try:
        conn.execute("BEGIN")
        version = version_fn(conn)
        return {"version": version, "tables": compute_delta(conn, tables, watermarks, backfill)}
    finally:
        conn.close()


def table_digest(conn: sqlite3.Connection, plan: TablePlan) -> str:
    """小表内容摘要（按 PK 排序行集哈希），覆盖 upsert 改值不改计数。"""

    digest = hashlib.sha1()
    order = ", ".join(plan.pk)
    for row in conn.execute(f"SELECT * FROM {plan.name} ORDER BY {order}"):
        digest.update(repr(tuple(row)).encode("utf-8"))
    return digest.hexdigest()[:12]


def create_snapshot(db_path: Path) -> Path:
    """backup API 一致性快照 → 临时文件 → integrity_check；失败即清理。"""

    if not db_path.exists():
        raise FileNotFoundError(f"数据库文件不存在: {db_path}")
    fd, tmp_name = tempfile.mkstemp(prefix="vd-sync-", suffix=".db")
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        src = sqlite3.connect(str(db_path), timeout=30)
        dst = sqlite3.connect(str(tmp))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        conn = sqlite3.connect(str(tmp))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
        finally:
            conn.close()
        result = str(row[0]) if row else "no result"
        if result != "ok":
            raise RuntimeError(f"快照完整性检查未通过: {result}")
        return tmp
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
