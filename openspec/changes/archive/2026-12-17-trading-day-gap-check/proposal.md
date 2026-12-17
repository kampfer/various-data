# Proposal

## Why

线上 `daily_kline` 暴露两个校验问题：其一，`bars.py` 在 `conn.close()` 之后调用 `set_meta` 写 `last_validation_at`，每次任务必然抛 `ProgrammingError`（run=501）；其二，覆盖率空洞检查按自然日间隔 > 7 天判定，A 股春节/国庆休市 8~9 天导致几乎每只活跃股票被误报（抽样 101 只、空洞 100 只），日志刷屏且掩盖真实缺口。

## What Changes

- 修复 `bars.py`：`set_meta(last_validation_at)` 移入连接关闭前执行（恢复规格既有行为，无规格变更）。
- 空洞检查改为**交易日语义**：交易日历直接从 `daily_bars` 推导（全市场有任意日线的日期即开市日），空洞按「两根 bar 之间缺失的开市日数 > 5」判定；周末与节假日全市场休市自然排除，无需维护节假日表、无网络依赖。
- 规格场景「覆盖率空洞检测」由自然日 > 7 天改为交易日 > 5 天（约等价的敏感度），并补充校验时间戳写入场景。

## Capabilities

### New Capabilities

（无）

### Modified Capabilities

- `daily-kline-ingestion`：「数据校验自动运行」的覆盖率空洞检测场景改为基于全市场交易日历的交易日缺口判定；新增校验完成写入 `last_validation_at` 的场景。

## Impact

- 代码：`scheduler/tasks/daily_kline/validate.py`（`_check_coverage_gaps`）、`bars.py`（set_meta 位置，已修复）。
- 测试：新增 `tests/test_daily_kline_validate.py`、`tests/test_daily_kline_bars.py`（已随崩溃修复落地）。
- 性能：每次校验增加一次 `SELECT DISTINCT date`（daily_bars 全表扫描 ~1-2s，与既有完整性检查同量级，每日一次可接受）。
- 边界：全市场整体缺数据的日子会被推导为「休市」而掩盖个股缺口——该情形由既有「最近 5 个交易日覆盖率」检查（<50% error）兜底。
- 依赖：零新增。