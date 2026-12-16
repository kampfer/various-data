# Tasks

## 1. 数据采集

- [x] 1.1 创建 `scheduler/lib/daily_kline_types.py` 类型模块
- [x] 1.2 创建 `scheduler/tasks/daily_kline/` 包（schema / store / sources / pipeline / stock_master / validate / master / bars / __init__）
- [x] 1.3 注册 `stock_master`（每周日 04:00）和 `daily_kline`（每天 18:00）到 registry.py
- [x] 1.4 添加 `akshare>=1.16` 到 pyproject.toml

## 2. API 路由与端点

- [x] 2.1 创建 `api/kline.py`：5 端点 + 共享只读连接 + WAL 模式
- [x] 2.2 `GET /api/kline/bars` —— 原始日线，ticker/start/end 参数
- [x] 2.3 `GET /api/kline/stocks` + `/{code}` —— 股票清单与详情，snapshot 时点过滤
- [x] 2.4 `GET /api/kline/actions` —— 公司行为，供消费端自行复权
- [x] 2.5 `GET /api/kline/health` —— data_version / corporate_actions_version / latest_bar_date / stock_count / warnings

## 3. AdminContext 集成

- [x] 3.1 `AdminContext` 增加 `market_db_path` 字段
- [x] 3.2 `create_app()` 中挂载 kline_router