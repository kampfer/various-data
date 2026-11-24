# Design

## Context

动机见 `proposal.md - Why`。当前实现约束：

- 管理服务已经是调度器进程内的 FastAPI 应用，路由集中在 `src/backend/admin/api.py`，依赖通过 `AdminContext` 显式注入。
- 业务库表结构由 `src/backend/scheduler/lib/db.py` 的 `SCHEMA_SQL` 定义，`sf_news` 除主键 `id` 外没有二级索引；`id` 是 `INTEGER PRIMARY KEY`（即 rowid）。
- 业务库约 850MB、百万行量级，按 `create_time` 或 `sina_id` 过滤仍是全表扫描，窗口过滤只能减少返回行数，不能降低扫描成本。
- 调度账本与业务库分离；既有 `scheduler-admin` 约束要求管理服务不读业务库，本次按其未被归档的现状，以新能力中的 ADDED requirement 表达新的只读边界。

## Goals / Non-Goals

**Goals:**

- 在管理页内完成「点一次 → 得到一份可读报告」的闭环，不引入后台任务、新表或新服务。
- 检查项覆盖三类问题：结构约束、字段语义、完整性。
- 只读边界在连接层强制，而不是靠调用方自觉。
- 单次检查在百万元级业务库上可在可接受时间内完成，且不与其他检查并发。

**Non-Goals:**

- 不做结果持久化、历史趋势、告警与定时调度。
- 不修复既有数据，也不修改抓取实现（包括 `create_time` 的时区解析问题）。
- 不新增业务库索引或修改表结构。
- 不引入通用的插件发现机制；只做一层可扩展的检查器接口。

## Decisions

### 检查器放在 `admin/checks/`，不进入调度任务体系

唯一调用方是管理 API，检查不参与入账、重试、补跑与告警。放在 `admin/checks/` 下可避免把「只读诊断」混进 `scheduler/tasks/` 的写入任务语义，也不必给注册表增加一个没有实际调度意义的任务。

替代方案：注册为 `data_check` 定时任务。被否——会引入账本记录、重试与告警语义，而需求明确不持久化结果。

### 同步接口，不用异步任务 + 轮询

不持久化时，异步执行的状态只能放在进程内内存里，刷新即丢失，还要额外实现查询接口与过期清理。一次检查的耗时在秒级到十秒级，同步返回更简单且语义完整。

替代方案：内存持有 `running/last_report` 并轮询。被否——额外状态机与竞态，收益仅是「不占用一个请求线程」。

### 检查器接口只定义最小契约

```
CheckItem(code, level, title, description, metric, value, threshold, passed, detail)
CheckReport(checker, status, checked_at, duration_ms, scope, summary, items, error)
Checker(id, name, description, run(db_path) -> CheckReport)
```

报告始终包含全部检查条目（当前 14 条），运行结束后逐条标记 `passed`；`summary` 只统计未通过条目，避免把通过项计入异常。`code` 使用稳定编号（`S1`…`C3`），前端与测试都依赖它做排序和断言。`value` 与 `threshold` 为数值或空，便于表格展示与阈值对比；`detail` 承载文字说明。

### 只读连接在检查器内自建

不复用 `scheduler.lib.db.connect_business_db`：它会 `mkdir` 父目录、执行 PRAGMA，并假设可写。检查器使用 `sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)`，设置 `row_factory` 与 `busy_timeout`，且不调用 `ensure_schema`。这样「不修改业务库」由 SQLite 强制，文件与表结构都不会被改动。

### 扫描策略：全表聚合为主，窗口只约束返回范围

- 全表：`sina_id` 重复、正文为空、标签同名、`create_time` 值域、`significance` 值域。`url` 为空或形态异常均不参与检查；最新时间只用于填充报告范围。
- 最近 7 天窗口：`url` 重复、时间倒挂。
- 全库范围：逐小时空洞与每日入库量。小时基线取全库完整小时的平均入库量，低于其 20% 或为零记为空洞；每日基线取数据最后 7 个完整日之前 30 天的日中位数，低于 20% 记为偏低、高于 300% 记为偏高。数据最后一天可能不完整，不计入观察窗口。
- 不读 `content` 的文本级重复检查：`content` 列长，分组排序代价远高于其他项，收益低，本次不做。

由于缺少二级索引，窗口过滤仍是全表扫描；因此实现上优先把可合并的聚合放进较少量的 SQL，避免十余次独立全表扫描。全库逐小时统计会返回约两万行聚合结果，内存与耗时都可接受。

### 失败与错误的表达分层

- 检查器能完成扫描：HTTP 200，`status=success`，无论是否存在未通过条目。
- 业务库打不开或 SQL 出错：HTTP 200，`status=failed`，`error` 说明原因，`items` 为空。页面需要展示原因，而不是把它当作 HTTP 故障。
- 未知检查器：404；同一检查器执行中：409。这两类是协议层错误，用状态码表达。

替代方案：所有失败都用 5xx。被否——页面无法区分「检查结果不好」与「服务坏了」。

### 并发用进程内锁

`AdminContext` 为每个检查器持有一把 `threading.Lock`，检查开始时非阻塞获取，失败即返回 409。锁只在管理进程内生效；本项目只有一个管理进程实例，无需跨进程协调。

### 阈值先写常量

`GAP_WINDOW_DAYS=7`、`GAP_MIN_RATIO=0.2`、`ORDER_REGRESS_HOURS=24`、`DAILY_WINDOW_DAYS=7`、`DAILY_BASELINE_DAYS=30`、`DAILY_LOW_RATIO=0.2`、`DAILY_HIGH_RATIO=3.0` 作为检查器模块常量。等确实出现调参需求再引入 `config.local.yaml` 的 `data_check` 段，避免为假设需求提前建结构。

### 前端独立超时，不轮询

`api.ts` 中该请求单独设置 `timeout: 120000`；页面用本地 state 展示进行中、成功、失败三种形态，进行中禁用按钮。现有 `usePolling` 不适用于一次性结果。

## Risks / Trade-offs

- [同步长请求占用线程，大库可能接近十秒级] → 检查器串行 + 锁 + 前端独立超时；若实测超时，再评估改为异步。
- [WAL 模式下只读打开可能因无法创建 `-shm` 而失败] → 打开失败按 `status=failed` 返回并提示路径与原因，不重试、不降级为可写连接。
- [全表扫描带来 I/O 压力] → 只在手动触发时发生，且同检查器互斥；不随页面刷新自动执行。
- [`create_time` 的时区解析缺陷会让 V1/V3 持续标记未通过] → 这是本检查的真实产出，本次只报告不修复；修复需单独变更并评估历史数据口径。
- [检查项增加会线性拉长单次耗时] → `CheckItem` 结构与 `code` 稳定，后续可按检查项分组或支持选择性执行，不影响现有报告契约。
