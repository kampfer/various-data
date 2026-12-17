# Spec Delta

## MODIFIED Requirements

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