# Proposal

## Why

当前项目已接入 A 股日线数据采集能力（从 leek-kitchen 迁移而来），但缺少两点：
1. 采集任务的调度自动化——数据需要手动触发更新，无法确保持续新鲜
2. 数据查询 API——其他模块/前端无法读 `market.db` 获取 K 线和股票代码数据

本变更解决这两个问题：把数据采集注册为定时任务，并提供只读查询 API 供系统内其他模块使用。

## What Changes

- **新增** `daily_kline` 调度任务包：两个任务分别负责证券清单刷新（每周）和日线增量更新（每天），失败时邮件告警
- **新增** 日线数据查询 API：从 `market.db` 只读查询原始日线、股票清单、股票详情、公司行为和数据健康检查，消费端自行复权
- **移除** 东财日线数据源：新浪 → 腾讯两级回退替代东财 → 新浪 → 腾讯三级回退
- **新增** 数据校验：每次日线更新后自动运行覆盖率空洞、准确率交叉比对和基础完整性检查

## Capabilities

### New Capabilities
- `daily-kline-ingestion`: A 股日线数据采集与更新——定时刷新证券清单、增量拉取日线和公司行为、断点续跑、数据校验、失败邮件告警
- `daily-kline-api`: 日线数据查询 API——从本地 SQLite 提供原始日线、股票清单（按时点过滤）、股票详情、公司行为和数据健康检查的只读查询。消费端自行计算复权。

### Modified Capabilities
<!-- None - adding new JobSpec entries to the registry is an implementation detail, not a spec-level change -->

## Impact

- Affected code: `src/backend/scheduler/tasks/daily_kline/`（新增 8 个模块）、`src/backend/scheduler/lib/daily_kline_types.py`（新增）、`src/backend/scheduler/registry.py`（新增 2 个 JobSpec）
- Dependencies: `pyproject.toml` 新增 `akshare>=1.16`
- Database: 读写 `data/history/market.db`（stock_master / daily_bars / corporate_actions / pipeline_progress / meta，5 张表与 leek-kitchen 兼容）
- API: 复用 `src/backend/admin/` 的 FastAPI 框架，新增 `/api/kline/` 路由组（bars / stocks / actions / health）