# Design

## Context

本项目已有的 `src/backend/admin/api.py` 使用 FastAPI + dict 返回值模式，管理服务与调度器同进程运行。`market.db` 位于 `data/history/market.db`，与调度业务库分开。

## Goals / Non-Goals

**Goals:**
- 提供 REST API 从 `market.db` 只读查询原始日线、股票清单、股票详情、公司行为和数据健康检查
- 消费端自行计算复权，API 只返回原始价和公司行为

**Non-Goals:**
- 不提供复权计算（由消费端负责）
- 不提供写入接口（写入由 `daily_kline` 调度任务负责）

## Decisions

### 1. API 路由设计

5 个端点，全部只读：

| 方法 | 路径 | 参数 | 返回 |
|------|------|------|------|
| GET | `/api/kline/bars` | ticker, start, end | 原始日线列表 |
| GET | `/api/kline/stocks` | market, snapshot | 股票清单 |
| GET | `/api/kline/stocks/{code}` | snapshot | 股票详情 |
| GET | `/api/kline/actions` | ticker, start, end | 公司行为 |
| GET | `/api/kline/health` | — | 数据新鲜度 |

**替代方案**: 合并 stocks 和 stocks/{code} 为一个端点 → 不选，REST 语义更清晰

### 2. 数据访问层

API 使用一把共享只读 SQLite 连接（`check_same_thread=False`，`PRAGMA query_only=ON`，`WAL` 模式），路由创建时打开，进程生命周期内复用。

## Risks / Trade-offs

- [取舍] 不做数据缓存，一把共享只读连接复用 → WAL 模式保证调度器写入时 API 仍可读
- [取舍] 大量历史 K 线可能返回数 MB JSON → 调用方控制 start/end 区间宽度

## Open Questions

_已决：挂同端口 8787；health 已暴露 data_version / warnings / latest_bar_date。_