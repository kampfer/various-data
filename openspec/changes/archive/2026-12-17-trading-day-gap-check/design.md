# Design

## Context

动机见 proposal.md - Why。现状：`_check_coverage_gaps` 按自然日间隔 > 7 天判空洞，春节/国庆休市 8~9 天必然误报；`bars.py` 的 `set_meta` 在 `finally: conn.close()` 之后执行（已先行修复并加回归测试）。

## Goals / Non-Goals

**Goals:**
- 长假零误报，真实停牌/缺口仍可检出
- 零节假日数据维护、零网络依赖

**Non-Goals:**
- 不引入外部交易日历 API（akshare 交易日历需网络与缓存，复杂化）
- 不改每日覆盖率/准确率/完整性检查

## Decisions

### D1：交易日历从数据推导，而非节假日表

**选择**：`SELECT DISTINCT date FROM daily_bars WHERE date >= cutoff ORDER BY date` 得到全市场开市日序列；个股两根相邻 bar 之间的开市日数（bisect 定位，不含两端）> 5 判为空洞。

**理由**：全市场休市日（周末/节假日）在数据中天然无记录，推导即准确，自维护；5 个交易日 ≈ 原 7 个自然日的敏感度。外部节假日表需逐年维护，akshare 日历引入网络失败面，均弃。

**边界**：全市场整体缺数据的日子会被误推导为休市——由 `_check_daily_coverage`（最近 5 日覆盖率 <50% error）兜底，不在本检查重复处理。

### D2：set_meta 移入 try 块（已实施）

校验与 meta 写入共用同一连接，`finally` 只负责关闭；回归测试 `tests/test_daily_kline_bars.py` 覆盖。

## 文件清单与核心定义

**修改**：`src/backend/scheduler/tasks/daily_kline/validate.py`
```python
def _check_coverage_gaps(
    conn, codes, *, max_gap_trading_days: int = 5, sample_size: int = 100
) -> list[ValidationFinding]:
    # market_days = 全市场开市日（cutoff 起，升序）
    # gap = bisect_left(market_days, d_i) - bisect_right(market_days, d_{i-1})
    # gap > max_gap_trading_days → warn「空洞: {code} {d1} → {d2} 缺失 {gap} 个交易日」
```
`bars.py`：`set_meta` 已在 try 内（本次不再改动）。

**新增**：`tests/test_daily_kline_validate.py`

## Risks / Trade-offs

- [DISTINCT date 全表扫描 ~1-2s] → 每日一次，与既有完整性检查同量级，接受
- [真实 8~10 自然日但 ≤5 交易日的缺口不再报] → 敏感度与原意图（>7 自然日≈5 交易日）一致，非回归
- [全市场缺数据日被当作休市] → 每日覆盖率检查兜底（见 D1 边界）