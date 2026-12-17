# Tasks

测试命令均在 `src/backend` 目录下执行（`uv run pytest`，testpaths 指向 `../../tests`）。单文件验证用 `-k` 过滤：显式传 `../../tests/...` 路径会使 rootdir 漂移到仓库根、丢失 pythonpath 配置，不可用。

## 1. 同步注册表与基础设施

- [x] 1.1 实现 `src/backend/sync/registry.py` 的 `TablePlan` / `SyncPlan` Protocol / `SyncRegistry` 类型与 `open_readonly(db_path)`（query_only=ON、busy_timeout=30000、Row factory）；新增 `tests/test_sync_registry.py` 覆盖只读与 pragma 设置。验证：`uv run pytest -k sync_registry`
- [x] 1.2 实现 `build_registry(config)`：注册 market/sinaFinancialNews，scheduler 库不注册。验证：`tests/test_sync_registry.py` 增注册清单断言，`uv run pytest -k sync_registry`

## 2. market 同步计划

- [x] 2.1 实现 `src/backend/sync/market.py` 的 `MarketSyncPlan.manifest()`（version=meta.last_bars_refresh、corporate_actions_version、count/latest 优先 meta 缺失现算不缓存、各表 watermark=MAX、pk、columns=PRAGMA table_info 现算）。验证：新增 `tests/test_sync_market.py`，`uv run pytest -k "sync_market and manifest"`
- [x] 2.2 实现 `MarketSyncPlan.delta()` 的 full 表分支（stock_master / corporate_actions 全表行集，忽略水位）。验证：`uv run pytest -k "sync_market and delta_full"`
- [x] 2.3 实现 `MarketSyncPlan.delta()` 的 window 分支（cutoff = 客户端水位 − `INCREMENTAL_OVERLAP_DAYS`，引用 pipeline 常量）。验证：`uv run pytest -k "sync_market and delta_window"`
- [x] 2.4 实现 `MarketSyncPlan.delta()` 的新股补全钩子 `backfill_codes(conn, wm)`（stock_master.list_date > wm 取全史，按 PK 去重并入）。验证：`uv run pytest -k "sync_market and new_ticker"`
- [x] 2.5 实现 `MarketSyncPlan.snapshot()`（backup API → 临时文件 → integrity_check）。验证：`uv run pytest -k "sync_market and snapshot"`
- [x] 2.6 delta 单读事务一致性：`BEGIN` 后计算全部表与 version，计算期间新提交不可见。验证：`uv run pytest -k "sync_market and consistent_cut"`

## 3. sinaFinancialNews 同步计划

- [x] 3.1 实现 `src/backend/sync/sina_financial_news.py` 的 `SinaFinancialNewsSyncPlan.manifest()`（version 现算拼接：append 表水位 sf_news max(id)、sf_news_tag max(rowid)；full 小表 count+内容摘要，覆盖 app_state 等 upsert 改值；各表含 columns）。验证：新增 `tests/test_sync_sina_financial_news.py`，`uv run pytest -k "sina_financial_news and manifest"`
- [x] 3.2 实现 `SinaFinancialNewsSyncPlan.delta()`：append 表（sf_news 按 id、sf_news_tag 按 rowid）+ full 小表（sf_tag/app_state/omo_*）。验证：`uv run pytest -k "sina_financial_news and delta"`
- [x] 3.3 实现 `SinaFinancialNewsSyncPlan.snapshot()`。验证：`uv run pytest -k "sina_financial_news and snapshot"`

## 4. 同步路由

- [x] 4.1 实现 `src/backend/api/sync.py` 的 `create_sync_router(registry)` 与 `GET /dbs`。验证：新增 `tests/test_sync_api.py`，`uv run pytest -k "sync_api and dbs"`
- [x] 4.2 实现 `GET /{db}/manifest`（未注册逻辑名 404）。验证：`uv run pytest -k "sync_api and manifest"`
- [x] 4.3 实现 `GET /{db}/delta`（查询参数名=表名、值=水位；未知表名/非法水位 422）。验证：`uv run pytest -k "sync_api and delta"`
- [x] 4.4 实现 `GET /{db}/snapshot`（FileResponse 流式 + BackgroundTask 清理临时文件；库缺失 503）。验证：`uv run pytest -k "sync_api and snapshot"`
- [x] 4.5 并发安全：每请求独立连接，并发 manifest/delta/snapshot 无连接重置。验证：`uv run pytest -k "sync_api and concurrent"`

## 5. 接线与清理

- [x] 5.1 `src/backend/admin/api.py` 改挂 `create_sync_router(build_registry(config))`，移除 `create_kline_router` 导入与挂载；更新 `tests/test_main_wiring.py` 断言新路由。验证：`uv run pytest -k main_wiring`
- [x] 5.2 删除 `src/backend/api/kline.py` 与 `tests/test_kline_health.py`。验证：`uv run pytest` 全量通过且仓库无 `create_kline_router` 残留引用（grep 核对）
- [x] 5.3 readme API 章节更新为 `/api/sync/*` 四端点与表策略说明。验证：readme 端点示例与路由逐一核对一致

## 6. 集成验证

- [x] 6.1 全量测试通过：`uv run pytest`（src/backend 下）
- [x] 6.2 规格校验通过：仓库根执行 `openspec validate add-db-sync-api --strict`

## Workflow follow-up

- 与 leek-kitchen `add-local-market-replica` 协同部署：服务端先上线，消费端紧随切换。
- 部署验证后归档本变更并核对归档结果。
