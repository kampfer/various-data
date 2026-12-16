# daily-kline-api Specification

## Purpose

提供 HTTP REST API 从本地 SQLite 只读查询 A 股日线（原始价）、股票清单（按时点过滤）、股票详情、公司行为和数据健康检查。消费端自行计算复权。

## Requirements

### Requirement: 日线 K 线查询
系统 SHALL 提供端点按时间区间查询单只股票的原始日线。

#### Scenario: 区间查询
- **WHEN** 请求 `GET /api/kline/bars?ticker=600519.SH&start=2026-01-01&end=2026-12-15`
- **THEN** 返回 [start, end] 区间内按日期升序的原始日线列表
- **THEN** 每根 bar 包含 date、open、high、low、close、volume、amount 字段
- **THEN** 日期格式为 ISO 8601（YYYY-MM-DD）

#### Scenario: 无数据
- **WHEN** ticker 在 [start, end] 区间内无任何日线
- **THEN** 返回空 bars 列表，状态码 200

### Requirement: 股票清单查询
系统 SHALL 提供端点按时点返回已上市且未退市的股票清单，支持按交易所筛选。

#### Scenario: 全市场清单
- **WHEN** 请求 `GET /api/kline/stocks`
- **THEN** 返回当前所有已上市且未退市的标的
- **THEN** 每只包含 Code、Name、Exchange、Board 字段

#### Scenario: 按交易所筛选
- **WHEN** 请求 `?market=SH`
- **THEN** 仅返回 exchange=SH 的标的

#### Scenario: 历史时点查询
- **WHEN** 请求 `?snapshot=2020-01-01`
- **THEN** 返回 2020-01-01 时已上市且未退市的标的

### Requirement: 股票详情查询
系统 SHALL 提供端点返回单只股票的基本信息，按时点判断是否上市。

#### Scenario: 在市标的详情
- **WHEN** 请求 `GET /api/kline/stocks/600519.SH`
- **THEN** 返回 Code、Name、Exchange、Board、ListDate、DelistDate

### Requirement: 公司行为查询
系统 SHALL 提供端点按时间区间查询单只股票的除权除息事件。

#### Scenario: 区间查询
- **WHEN** 请求 `GET /api/kline/actions?ticker=600519.SH&start=2020-01-01&end=2026-12-31`
- **THEN** 返回 [start, end] 内按 ex_date 升序的公司行为列表
- **THEN** 每项包含 ex_date、cash_per_share、share_per_share、rights_per_share、rights_price、kind

### Requirement: 数据健康检查
系统 SHALL 提供端点返回数据新鲜度信息。

#### Scenario: 健康查询
- **WHEN** 请求 `GET /api/kline/health`
- **THEN** 返回 data_version、corporate_actions_version、latest_bar_date、stock_count、bar_count、warnings
- **THEN** data_version 为最后一次成功更新的时间戳