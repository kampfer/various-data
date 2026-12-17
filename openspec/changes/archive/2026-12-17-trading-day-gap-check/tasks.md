# Tasks

测试命令均在 `src/backend` 目录下执行（`uv run pytest`，testpaths 指向 `../../tests`）；单文件验证用 `-k` 过滤。

## 1. 崩溃修复（已随线上问题先行落地）

- [x] 1.1 `bars.py`：`set_meta(last_validation_at)` 移入 `try` 块（连接关闭前）。验证：`tests/test_daily_kline_bars.py` 回归测试，`uv run pytest -k daily_kline_bars`

## 2. 交易日空洞检查

- [x] 2.1 `validate.py`：`_check_coverage_gaps` 改为全市场交易日历推导 + 缺失交易日 > 5 判定（bisect 计数，warn 文案含交易日数）。验证：新增 `tests/test_daily_kline_validate.py`（长假零误报、真实缺口报 warn、周末不报），`uv run pytest -k daily_kline_validate`

## 3. 集成验证

- [x] 3.1 全量测试通过：`uv run pytest`（src/backend 下）
- [x] 3.2 规格校验通过：仓库根执行 `openspec validate trading-day-gap-check --strict`

## Workflow follow-up

- 重新打包部署后，在管理页对 run=501 失败记录点「重试」补跑。
- 部署验证后归档本变更并核对归档结果。