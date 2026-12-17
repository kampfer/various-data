# Design

## Context

动机见 proposal.md - Why。现状约束：

- kline 路由 `src/backend/api/kline.py`：`create_kline_router(market_db_path)` 在路由创建时打开**一条共享连接**（`check_same_thread=False`、`query_only=ON`），同步 handler 跑在 anyio 线程池（默认 40 线程）里并发使用它——并发重置的根因。挂载于 `src/backend/admin/api.py:386-388`。
- 库：`data/market.db`（2.8GB，WAL 已持久化在文件上；表 stock_master / daily_bars / corporate_actions / meta / pipeline_progress，schema v4）；`data/various_data.db`（862MB，业务库：sf_news / sf_news_tag / sf_tag / app_state / omo_*，全部 INSERT OR IGNORE 纯追加，小表 upsert）；`scheduler.db` 为调度器私有账本。
- 采集语义：daily_kline 流水线每日 18:00 运行，daily_bars 按 `INCREMENTAL_OVERLAP_DAYS = 5` 重叠回写（`pipeline.py:38`），corporate_actions 每次全量重 fetch；收尾写 meta：`last_bars_refresh`、`last_corporate_actions_refresh`、`daily_bars_count`、`latest_bar_date`、`data_quality_warnings`（`pipeline.py:166-175`）。
- 快照模式已有验证：`scheduler/tasks/db_backup.py` 的 `sqlite3.Connection.backup()` → 临时文件 → `integrity_check` → 原子替换。
- 消费方 leek-kitchen 配套变更 `add-local-market-replica`：本地 SQLite 副本 + 启动握手同步，运行期不再逐只请求。

## Goals / Non-Goals

**Goals:**

- 通用同步协议：与具体库无关，注册即可同步（market 首发，sinaFinancialNews 就绪）
- delta 跨表一致性切片；snapshot 不阻塞采集；每请求独立连接
- 协议精简：4 个端点替代 5 个逐只端点

**Non-Goals:**

- 不做鉴权（局域网无鉴权现状不变）
- 不改采集流水线与调度器
- 不同步 scheduler.db；不做跨库事务
- 不做行级变更日志（daily_bars 无 updated_at 列，加列需重写 1846 万行，弃）
- 不做 Arrow/Parquet 二进制线格式（JSON 日增量 ~20MB 足够，零新依赖）

## Decisions

### D1：协议形状——4 端点 + 表水位查询参数 + 三种表策略

**选择**：`GET /api/sync/dbs`、`/{db}/manifest`、`/{db}/snapshot`、`/{db}/delta?表名=水位&...`。每表声明 `full` / `append` / `window` 之一；客户端按 mode 通用应用（full→整表替换，append/window→upsert），不含库-specific 逻辑。

**理由**：水位即客户端本地各表的 MAX 值，语义自明；GET 幂等可重试；表策略把「哪些行会变」的知识留在服务端注册表，协议信封通用。

**替代方案**：
- 每库定制端点（kline 专用 bars-since/actions-all）——用户明确要求通用，弃；
- POST body 传水位——GET 更简单、可缓存、无副作用语义更清晰，弃；
- 行级变更日志（since 时间戳）——需给 daily_bars 加 updated_at 并重写全表，代价不成比例，弃。

### D2：注册表 + 代码化同步计划

**选择**：`SyncRegistry = dict[str, SyncPlan]`，每库一个计划类（market.py / sina_financial_news.py），声明表策略并实现 manifest/delta/snapshot。version 导出各库自定：market 取 meta `last_bars_refresh`；sinaFinancialNews 由各表统计拼成——append 表取水位（sf_news `max(id)`、sf_news_tag `max(rowid)`），full 小表取 `count + 内容摘要`（按 PK 排序行集的哈希）。摘要不可省：app_state 等小表是 upsert，改值不改计数/主键，纯 PK/MAX 拼接会漏掉这类变更，违反「任何数据变更后 version 必变」。全部现算免写 meta，小表摘要成本可忽略。

**理由**：计划含库-specific 钩子（market 的新股全史补全），代码化比配置驱动引擎简单直接；注册表即「可同步边界」，scheduler.db 不注册即不可同步。

**替代方案**：纯配置驱动的通用 delta 引擎——表达不了新股补全这类钩子，过度设计，弃。

### D3：一致性——delta 单读事务，snapshot 走 backup API

**选择**：delta 在每请求独立只读连接上 `BEGIN` 后计算全部表行集与 version 戳（WAL 快照隔离，计算期间的新提交不可见）；snapshot 用 `src.backup(dst)` 生成临时文件 → `integrity_check` → `FileResponse` 流式返回，`BackgroundTask` 清理临时文件。

**理由**：跨表撕裂读会破坏副本正确性；backup API 是在线一致性快照的既定模式（db_backup.py 已验证），WAL 下不阻塞写。

### D4：连接模型——每请求独立连接

**选择**：所有同步 handler 每请求 `sqlite3.connect`（`query_only=ON`、`busy_timeout=30000`），用完即关；snapshot 的 backup 用独立源连接。

**理由**：根治共享单连接跨线程问题；WAL 读连接开销极小（~µs 级），同步端点低频，无需连接池。

**替代方案**：共享连接 + 全局锁——串行化且仍脆弱，弃。

### D5：window 重叠与新股补全留在服务端

**选择**：`overlap_days` 直接引用 `pipeline.INCREMENTAL_OVERLAP_DAYS`；market 计划的补全钩子 = `SELECT code FROM stock_master WHERE list_date > 客户端水位`，对这些 code 取全史并按 PK 并入 window 行集（去重）。

**理由**：重叠常量与回写语义同源，客户端只传本地 MAX(date)，永不感知常量；新股补全对客户端透明（只是多出来的 rows）。

### D6：manifest 统计杜绝陈旧缓存

**选择**：count/latest 优先读流水线收尾写入的 meta 键；缺失时**每请求现算**（COUNT(*)/MAX 一次性回退，不做进程内缓存）；stock_count 现算（小表）；各表 watermark 用 PK/MAX 索引查询（daily_bars 的 watermark 优先 meta `latest_bar_date`，避免千万级表无 date 前缀索引的 MAX 扫描）。每表另返回 `columns`：`PRAGMA table_info` 现算的列清单（name/type/pk，按 cid 序），不含索引与建表 DDL 细节。

**理由**：现 kline health 的进程内永久缓存在旧库上会陈旧到重启；meta 缺失只是过渡态（下次流水线运行即写入），现算回退保证正确。columns 让握手自描述：客户端应用 delta 前比对本地 `PRAGMA table_info`，结构不一致即放弃 delta 回退 snapshot——sinaFinancialNews 库建表是 `CREATE TABLE IF NOT EXISTS`、无迁移与版本机制，schema_version 常量不足以暴露加列漂移，列结构才是可信来源。

## 文件清单与核心定义

**删除**：`src/backend/api/kline.py`

**新增**：
- `src/backend/api/sync.py`
  ```python
  def create_sync_router(registry: SyncRegistry) -> APIRouter:
      """prefix=/api/sync；dbs / {db}/manifest / {db}/snapshot / {db}/delta。"""
  ```
- `src/backend/sync/__init__.py`
- `src/backend/sync/registry.py`
  ```python
  @dataclass(frozen=True)
  class TablePlan:
      name: str
      mode: str                      # "full" | "append" | "window"
      pk: tuple[str, ...]
      watermark_col: str | None = None   # append: id/rowid；window: date
      overlap_days: int = 0              # 仅 window

  class SyncPlan(Protocol):
      name: str
      db_path: Path
      schema_version: str
      tables: tuple[TablePlan, ...]
      def manifest(self) -> dict: ...
      def delta(self, watermarks: dict[str, str]) -> dict: ...
      def snapshot(self) -> Path: ...    # 返回临时快照文件，路由负责流式发送与清理

  SyncRegistry = dict[str, SyncPlan]
  def build_registry(config) -> SyncRegistry: ...
  def open_readonly(db_path: Path) -> sqlite3.Connection: ...
  ```
- `src/backend/sync/market.py`
  ```python
  class MarketSyncPlan:
      # tables: daily_bars(window, pk=(code,date), watermark_col="date",
      #                    overlap_days=INCREMENTAL_OVERLAP_DAYS)
      #         stock_master(full, pk=(code,))
      #         corporate_actions(full, pk=(code,ex_date))
      # manifest: version=meta.last_bars_refresh；corporate_actions_version 同报；
      #           count/latest 优先 meta，缺失现算；各表含 columns（PRAGMA 现算）
      # delta 钩子: backfill_codes(conn, wm) = stock_master.list_date > wm
  ```
- `src/backend/sync/sina_financial_news.py`
  ```python
  class SinaFinancialNewsSyncPlan:
      # tables: sf_news(append, pk=(id,), watermark_col="id")
      #         sf_news_tag(append, pk=(left_id,right_id), watermark_col="rowid")
      #         sf_tag / app_state / omo_repo / omo_rrp / omo_mlf /
      #         omo_tmlf / omo_nb / omo_cb (full)
      # manifest: version = append 表水位 + full 小表 count/内容摘要拼接（现算）；
      #           各表含 columns（PRAGMA 现算）
  ```

**修改**：`src/backend/admin/api.py` —— 移除 `create_kline_router` 导入与挂载（386-388 行区域），改挂 `create_sync_router(build_registry(config))`。

**测试**：`tests/test_kline_health.py` 删除，新增 `tests/test_sync_api.py`（临时 SQLite + FastAPI TestClient：manifest 字段/版本变化、delta 三策略/新股补全/一致性、snapshot 完整性、404/422/503、并发安全）。

## 伪代码

**delta（一致性切片）**：
```
def delta(watermarks):
    校验: 未知表名 / 水位格式非法 → 422
    conn = open_readonly(db_path)
    try:
        conn.execute("BEGIN")                 # WAL 快照隔离
        version = compute_version(conn)       # 同一事务内
        out = {}
        for t in tables:
            wm = watermarks.get(t.name)       # full 表忽略
            if t.mode == "full":
                rows = SELECT * FROM t
            elif t.mode == "append":
                rows = SELECT * FROM t WHERE {t.watermark_col} > wm
            else:                             # window
                cutoff = date(wm) - t.overlap_days
                rows = SELECT * FROM t WHERE date >= cutoff
                for key in backfill_codes(conn, wm):      # 新股
                    rows += SELECT * FROM t WHERE code = key
                rows = 按 pk 去重合并
            out[t.name] = {"mode": t.mode, "rows": rows}
        return {"version": version, "tables": out}
    finally:
        conn.close()
```

**snapshot**：
```
def snapshot():
    tmp = 唯一临时文件路径
    src = sqlite3.connect(db_path); dst = sqlite3.connect(tmp)
    src.backup(dst); dst.close(); src.close()
    PRAGMA integrity_check(tmp) 失败 → 500 并清理
    return tmp        # 路由: FileResponse(tmp, background=删除 tmp)
```

**manifest（market）**：
```
conn = open_readonly(db_path)
meta = SELECT key,value FROM meta
version = meta["last_bars_refresh"]
bar_count = meta.get("daily_bars_count") or SELECT COUNT(*) FROM daily_bars   # 无缓存
latest   = meta.get("latest_bar_date")  or SELECT MAX(date) FROM daily_bars
tables = {t: {count, watermark=MAX(watermark_col), pk,
              columns=PRAGMA table_info(t)}}   # PK 索引，快；columns 现算
```

## Risks / Trade-offs

- [服务端全量重建改值不改计数，增量无法感知] → 客户端计数校验 + `--resync` 兜底；可选增强 meta `bars_generation` 代际号（非目标）
- [sf_news_tag 用 rowid 水位，VACUUM 可能重排 rowid] → 计数校验发现不符即回退 snapshot；业务库避免 VACUUM 或重建后客户端 resync
- [长时间落后导致 delta 巨大] → 客户端落后 > ~90 天直接走 snapshot（客户端规则）
- [manifest 现算 COUNT(*) 回退慢（1846 万行 ~1-2s）] → 仅 meta 缺失的过渡态出现，下次流水线运行即消除
- [BREAKING 移除 kline 端点 stranded 旧客户端] → 与 leek-kitchen 变更协同部署（见 Migration）；唯一消费方已确认
- [并发 snapshot 占临时磁盘（每份 2.8GB）] → 唯一临时名 + BackgroundTask 必清理；局域网低频场景接受

## Migration Plan

1. 实现 sync 路由 + 注册表 + 两库计划 + 测试，`openspec validate` 通过
2. 部署服务端：`/api/sync/*` 上线、`/api/kline/*` 下线（同一发布）
3. leek-kitchen `add-local-market-replica` 紧随部署（其启动即走同步通道）；窗口期内旧客户端不可用——唯一消费方，协同发布接受
4. 回滚：两仓库各自 git revert；market.db 数据文件不受影响

## Open Questions

（无——阈值类参数（重叠天数引用常量、客户端 90 天阈值）均为可调默认值，不影响规格与任务拆分。）
