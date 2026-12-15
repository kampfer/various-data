﻿# Tasks

## 1. 检查器基础设施

- [x] 1.1 新增 `src/backend/admin/checks/__init__.py` 与 `base.py`：定义 `CheckItem`、`CheckReport`、`Checker` 契约以及判定阈值常量（语义窗口 7 天、小时基线 20%、每日基线 30 天与 20%/300%、时间倒挂 24 小时）。验证：`python -c` 导入模块并构造一个 `Checker` 子类成功。
- [x] 1.2 实现只读连接工厂（`mode=ro` URI、`row_factory`、`busy_timeout`），不调用建表逻辑。验证：对临时 SQLite 库执行查询后对比文件 mtime 与行数不变；对不存在的路径返回明确异常。

## 2. 新浪快讯检查器

- [x] 2.1 实现结构检查 S1–S4（`sina_id` 重复、正文为空、`sf_news_tag` 孤儿行、`sf_tag` 同名重复且空名不计；`url` 为空不检查）。验证：在临时库中逐项构造坏数据，命中条数与级别符合 spec。
- [x] 2.2 实现语义检查 V1/V3/V5/V8（时间值域、时间倒挂、`url` 重复、`significance` 越界）。验证：构造每条违规数据后对应条目 `passed=false`，且 `value` 与 `threshold` 有值。
- [x] 2.3 实现完整性检查 C2/C3：全库时间范围内逐小时空洞（零入库或低于全库小时均值 20%），以及每日入库量异常（最后 7 个完整日对比前 30 天中位数，低于 20% 或高于 300%）。验证：构造整日无入库得到偏低、构造十倍日量得到偏高、构造连续小时数据时对应条目标记通过。
- [x] 2.4 组装 `run()`：始终列出全部 14 个检查条目并逐条标记通过/异常，统计未通过项、填充 `scope`（表名、总行数、最新 `sina_id`、最早与最新时间）与耗时。验证：空库与正常库各跑一次，报告条目齐全、状态均为 success。

## 3. 管理 API

- [x] 3.1 扩展 `AdminContext` 注入检查器列表与每检查器互斥锁，新增 `GET /api/checks` 返回检查器标识、名称与说明。验证：`TestClient` 请求返回 `sina_news` 一项。
- [x] 3.2 新增 `POST /api/checks/{checker_id}/run`：同步执行并返回报告；未知检查器返回 404；执行中重复请求返回 409；业务库不可用时返回 `status=failed` 且 HTTP 200。验证：以上四种情况各有对应测试通过。
- [x] 3.3 新增 `tests/test_admin_checks.py` 覆盖成功、失败、并发与只读性（执行前后业务库 mtime 与 `sf_news` 行数一致），并在 `src/backend/scheduler/README.md` 的后台管理段落补充「数据检查只读业务库、结果不落库」。验证：`cd src/backend && uv run pytest -q` 全部通过。

## 4. 前端页面

- [x] 4.1 在 `src/frontEnd/src/types.ts` 增加报告与检查项类型，在 `api.ts` 增加 `fetchCheckers()` 与 `runCheck()`（该请求单独 `timeout: 120000`）。验证：`npm run type-check` 通过。
- [x] 4.2 新增 `src/frontEnd/src/pages/Checks.tsx` 并在 `App.tsx` 注册「数据检查」Tab：检查器说明、开始按钮、进行中禁用、级别统计、扫描范围与全部检查条目结果表格（结果、编号、级别、标题、描述、实测值、阈值、详情）。验证：`npm run build` 成功，产物包含新页面。
- [x] 4.3 端到端手工验证：启动 `--mode dev` 后打开页面点击检查，能看到统计与检查项表格；断开业务库路径时能看到失败原因并可再次触发。验证：浏览器实测正常库显示「检查概览 + 检查项」表格，业务库缺失时显示「检查未完成 / 业务库不存在」且按钮恢复可点击。

## 5. 集成验证

- [x] 5.1 在 dev 模式下执行一次真实检查，记录扫描耗时与检查结果，确认页面与接口返回一致、业务库未被修改。
- [x] 5.2 确认业务库表结构基线未被影响。验证：`git diff --stat -- src/backend/scheduler/lib/db.py` 输出为空，真实检查前后 `sf_news` 行数与业务库文件 mtime 均不变。

