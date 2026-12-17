# Proposal

## Why

leek-kitchen 回测全市场预加载需逐只发起 HTTP 请求（约 5950 只），实测耗时 8~9 分钟，不可接受；且只读 API 共享单条 SQLite 连接跑在线程池里，并发即触发连接重置。消费端将改为「本地 SQLite 副本 + 启动握手 + 自动增量同步」模型，服务端 API 随之精简为**通用数据库同步通道**：只服务同步，不再提供逐只读取，且协议与具体库无关，可同时覆盖 market.db 与业务库 various_data.db。

## What Changes

- **BREAKING**：移除 `/api/kline/` 全部 5 个只读端点（`bars`、`stocks`、`stocks/{code}`、`actions`、`health`）。消费方 leek-kitchen 由配套变更 `add-local-market-replica` 切换到本地副本，运行期不再请求逐只端点。
- 新增通用同步 API `/api/sync/`，共 4 个端点：
  - `GET /api/sync/dbs`：可同步库清单（发现用）；
  - `GET /api/sync/{db}/manifest`：握手清单（schema_version、不透明 version、各表 count/watermark/pk/columns、warnings）；columns 为 `PRAGMA table_info` 现算的列结构，客户端据此检测结构漂移并回退快照；
  - `GET /api/sync/{db}/snapshot`：整库一致性 SQLite 快照流式下载（sqlite3 backup API）；
  - `GET /api/sync/{db}/delta?表名=水位&...`：单读事务一致性增量切片，按表策略返回行集。
- 新增可同步库注册表与每库同步计划：
  - `market`：daily_bars 按日期窗口（服务端自带 `INCREMENTAL_OVERLAP_DAYS` 重叠）+ 新股全史补全；stock_master、corporate_actions 每次全量；version 取 meta 时间戳；
  - `sinaFinancialNews`：sf_news（max id）、sf_news_tag（max rowid）纯追加；sf_tag、app_state、omo_* 小表全量；version 由各表 count/水位/小表内容摘要拼成（覆盖 upsert 改值），manifest 现算；
  - `scheduler.db` 为服务端私有运行状态，不注册、不可同步。
- 每张表声明同步策略（`full` / `append` / `window`），客户端按 mode 通用应用，协议不含库-specific 语义。
- 同步端点每请求独立连接；快照走 backup API 独立连接，WAL 下不阻塞采集写入。修复原共享单连接的并发安全问题。
- manifest 的 count/水位统计基于流水线收尾写入的 meta 或 PK 级现算，杜绝进程内永久缓存导致的陈旧读数。

## Capabilities

### New Capabilities

- `db-sync-api`：通用数据库同步 HTTP 通道——库注册与发现、握手清单、全量快照下载、一致性增量切片、表级同步策略与一致性/失败语义。

### Modified Capabilities

- `daily-kline-api`：全部 5 个 requirement（日线 K 线查询、股票清单查询、股票详情查询、公司行为查询、数据健康检查）REMOVED，能力由 `db-sync-api` 承接；该 capability 退役。

## Impact

- 代码：`src/backend/api/kline.py` 移除，新增同步路由与库注册表模块；`src/backend/admin/api.py` 挂载点更换；复用 `db_backup.py` 已验证的 backup→integrity_check→原子替换模式。
- API：`/api/kline/*` 全部下线（BREAKING）；新增 `/api/sync/*`。局域网无鉴权现状不变。
- 消费方：leek-kitchen 配套变更 `add-local-market-replica`（SyncClient + 本地副本）；两变更需协同上线——先部署服务端同步 API，再切换消费端。
- 采集流水线与调度器不改；`daily-kline-ingestion` 写入的 meta 键（last_bars_refresh、daily_bars_count、latest_bar_date 等）成为 manifest 的数据来源，语义不变。
- 依赖：零新增（FastAPI/uvicorn/sqlite3 均已有）。
