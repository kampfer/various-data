# daily-kline-ingestion Specification

## Purpose

从外部数据源采集 A 股日线 K 线数据、公司行为和证券主数据到本地 SQLite，供回测和分析使用。

## Requirements

### Requirement: 证券清单定期刷新
系统 SHALL 每周自动从交易所和东财抓取最新的 A 股证券清单（含上市/退市信息），写入 `stock_master` 表。

#### Scenario: 每周日自动刷新
- **WHEN** 时间为每周日凌晨 4:00
- **THEN** 系统自动抓取上交所全量、深交所终止上市名单和东财 F10 基本信息
- **THEN** 合并后按交易所优先覆盖，写入 `stock_master`
- **THEN** 校验清单总量 >= 4000 且退市 >= 100，不通过则中止

#### Scenario: 刷新失败中止
- **WHEN** 任一数据源（上交所/深交所/东财）抓取失败
- **THEN** 系统 SHALL 中止整个清单刷新，MUST NOT 使用旧清单

### Requirement: 日线数据每日增量更新
系统 SHALL 每天收盘后对全市场标的执行增量日线更新，数据源优先新浪、回退腾讯，同时拉取公司行为。

#### Scenario: 增量补齐
- **WHEN** 每天 18:00 触发
- **THEN** 对每只标的比较已落库最大日期，仅抓取缺失的日线
- **THEN** 日线优先从新浪（akshare）获取，失败时回退腾讯按年分块
- **THEN** 公司行为从东财 RPT 报表获取，退市股回退 F10
- **THEN** 每只标的完成后写入 `pipeline_progress` 断点记录

#### Scenario: 断点续跑
- **WHEN** 进程在上次更新中途被中断
- **THEN** 下次启动时检测 `pipeline_progress` 中有覆盖记录
- **THEN** 跳过已覆盖到目标日期的标的
- **THEN** 未完全覆盖的标的从断点日期次日继续抓取

#### Scenario: 连续失败中止
- **WHEN** 连续 10 只标的抓取失败
- **THEN** 系统 SHALL 中止整个批次（判定数据源不可用）
- **THEN** 保留断点记录，下次重跑时续传

### Requirement: 增量边界回看
系统 SHALL 在增量模式下对边界日前后 5 天的数据做回看覆盖，用本次数据源覆盖边界行，避免跨数据源差异。

#### Scenario: 边界覆盖
- **WHEN** 某标的已落库最大日期为 D
- **THEN** 增量抓取从 D-5 天开始（不早于上市日）
- **THEN** 新数据 upsert 覆盖边界行，消除来源切换导致的舍入差异

### Requirement: 数据校验自动运行
系统 SHALL 在每次日线更新完成后自动运行数据校验，检测覆盖率空洞、价格准确率和基础完整性。

#### Scenario: 覆盖率空洞检测
- **WHEN** 日线更新完成
- **THEN** 抽样 100 只活跃股票，按全市场交易日历检查缺失交易日 > 5 天的空洞
- **THEN** 交易日历由 daily_bars 中存在任意日线的日期推导，全市场休市日（周末/节假日）MUST NOT 计为空洞
- **THEN** 检查最近 5 个交易日的活跃股覆盖率
- **THEN** 覆盖率低于 50% 视为 error，低于 80% 视为 warn

#### Scenario: 校验时间戳写入
- **WHEN** 数据校验完成
- **THEN** 系统在同一未关闭的数据库连接上写入 meta `last_validation_at`

#### Scenario: 准确率交叉校验
- **WHEN** 参考股票（茅台、平安银行等 8 只）同时存在新浪和腾讯日线
- **THEN** 比对最新共同交易日的 close 价格
- **THEN** 差异 > 2% 视为 error，> 1% 视为 warn

#### Scenario: 校验严重时抛异常告警
- **WHEN** 抓取失败 >= 100 只或校验 error >= 3 条
- **THEN** 系统 SHALL 抛 `MarketDataError` 异常
- **THEN** 调度器 Runner SHALL 进入重试，重试耗尽后发送邮件告警

### Requirement: 日线数据源为新浪→腾讯
系统 SHALL 使用新浪（akshare）作为日线主数据源，腾讯为回退数据源，MUST NOT 使用东财日线 API。

#### Scenario: 新浪优先
- **WHEN** 抓取单只标的日线
- **THEN** 首先尝试新浪 akshare `stock_zh_a_hist_sina`
- **THEN** 新浪成功返回数据则使用之，标记 source=sina

#### Scenario: 新浪失败回退腾讯
- **WHEN** 新浪请求失败或返回空数据
- **THEN** 回退到腾讯 `ifzq.gtimg.cn` 按年分块抓取
- **THEN** 腾讯成功返回数据则使用之，标记 source=tencent
- **THEN** 成交量自动从股换算为手
- **THEN** 任一腾讯年度块失败则放弃该标的，不写不完整数据