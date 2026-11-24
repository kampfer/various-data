# Proposal

## Why

调度器持续把新浪财经快讯写入 `sf_news` / `sf_tag` / `sf_news_tag`，但现有链路只能证明「请求没报错、SQL 执行成功」，无法回答数据本身是否正确、是否还在持续更新。重复 `sina_id`、空的 `content` / `url`、时间倒挂、数据长时间停滞，都可能在没有任何告警的情况下累积，运维目前只能手写 SQL 抽查。

需要一个入口：在管理页点一下，就能拿到一份按严重级别组织的数据检查报告。

## What Changes

- 新增检查器模块 `src/backend/admin/checks/`：定义最小 `CheckItem` / 检查器接口，并实现第一个检查器 `sina_news`。
- 管理 API 新增两个只读接口：`GET /api/checks` 列出可用检查器，`POST /api/checks/{checker_id}/run` 同步执行并一次性返回报告。
- 前端新增「数据检查」Tab：展示检查器说明、触发按钮、级别统计、扫描范围与全部检查条目的结果表格。
- 新浪快讯检查共 10 项、报告逐条列出 14 个条目：结构约束 4 项（`sina_id` 重复、正文为空、关联表两类孤儿、标签同名重复）、字段语义 4 项（时间值域、时间倒挂、`url` 重复、`significance` 越界）、完整性 2 项（全库逐小时空洞、每日入库量异常）。`url` 为空或形态异常均不参与检查。运行结束后每个条目都标记通过或异常，未通过的排在前面。
- 检查结果 MUST NOT 持久化：不建表、不写调度账本、不注册定时任务、不触发邮件告警，页面每次点击都是独立的一次计算。
- 业务库连接 MUST 使用只读方式打开（`mode=ro`），检查器 MUST NOT 写出任何数据。
- 同一检查器在进程内互斥：执行期间重复请求返回 409，避免并发全表扫描。
- 检查阈值（语义窗口 7 天、小时基线比例 20%、每日基线 30 天与 20%/300%、时间倒挂 24 小时）先以模块常量表达，不引入配置项。

## Capabilities

### New Capabilities

- `data-quality-check`: 数据检查器的定义、新浪快讯的检查项与判定级别、检查报告的结构、只读访问边界，以及通过管理页手动触发并查看报告的行为。

### Modified Capabilities

无。项目主 `openspec/specs/` 目前为空（`scheduler-admin` 与 `scheduler-fault-tolerance` 均未归档），因此对既有 `scheduler-admin`「MUST NOT 读取业务库」约束的调整，按已有先例以 ADDED requirement 的形式落在新能力 `data-quality-check` 中，待旧变更归档后再由后续变更收敛。

## Impact

- 新增：`src/backend/admin/checks/__init__.py`、`base.py`、`sina_news.py`；`src/frontEnd/src/pages/Checks.tsx`。
- 修改：`src/backend/admin/api.py`（新增两个接口与检查器上下文）、`src/frontEnd/src/App.tsx`、`src/frontEnd/src/api.ts`、`src/frontEnd/src/types.ts`。
- 不修改：`src/backend/scheduler/**`（注册表、账本、任务实现均不动）、业务库表结构、`openspec/specs/`。
- 依赖：不新增运行时依赖，复用已有的 `fastapi`、`axios`、`antd`。
- 数据：只读业务库；不产生任何写入。
- 风险：接口同步执行，一次检查会占用一个线程池线程数秒；大库上多次全表扫描可能让单次请求达到十秒级，因此前端该请求必须单独放宽超时。
