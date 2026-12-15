# Proposal

## Why

数据检查报告只给出异常条目的数量，定位具体记录仍要登录服务器写临时脚本。一个只读 SQL 控制台可以让运维在浏览器里直接查看样本、验证修复前后的数据、做临时统计，明显缩短排查路径。

同时，管理服务当前没有鉴权、只监听 `127.0.0.1`，如果允许任意 SQL 就会变成可写库的后门，因此本能力必须默认且强制只读。

## What Changes

- 管理 API 新增 `POST /api/sql`：接收单条 SQL，以只读连接执行并一次性返回结果。
- 只接受以 `SELECT` / `WITH` / `EXPLAIN` 开头的单条语句，拒绝 `PRAGMA`、`ATTACH` 等语句；多语句由 SQLite 驱动拒绝。
- 查询超时 5 秒，通过 SQLite 进度回调中断；默认返回 200 行，最多 500 行，超出时标记截断。
- 同一时刻只允许一个查询执行，重复请求返回 409。
- 前端新增「SQL 查询」Tab：输入框、执行按钮、动态结果表、耗时与截断提示、错误展示。
- 查询语句与结果 MUST NOT 持久化：不落库、不写文件、不保留历史。

## Capabilities

### New Capabilities

- `admin-sql-console`: 只读 SQL 查询的执行约束、超时与行数限制、结果结构、并发互斥，以及管理页面的查询与结果展示行为。

### Modified Capabilities

无。

## Impact

- 新增：`src/backend/admin/sql_console.py`、`src/frontEnd/src/pages/SqlConsole.tsx`、`tests/test_admin_sql.py`。
- 修改：`src/backend/admin/api.py`（新增接口与查询锁）、`src/frontEnd/src/App.tsx`、`api.ts`、`types.ts`、根 `readme.md` 与 `src/backend/scheduler/README.md`。
- 不修改：调度任务、业务库结构、数据检查逻辑。
- 风险：只读边界依赖「语句白名单 + `mode=ro` 连接」双保险；若将来管理服务对外暴露，需要先补鉴权。
