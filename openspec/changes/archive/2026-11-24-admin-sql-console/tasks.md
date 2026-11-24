﻿# Tasks

## 1. 查询执行模块

- [x] 1.1 新增 `src/backend/admin/sql_console.py`：语句白名单校验（跳过注释后匹配 `SELECT` / `WITH` / `EXPLAIN`）、只读连接执行、BLOB 转占位字符串、失败返回错误结构。验证：单元测试覆盖合法查询、写语句拒绝、未知表错误。
- [x] 1.2 加入 5 秒超时（`set_progress_handler`）与 200 默认 / 500 上限的行数截断。验证：无限递归查询在超时后返回错误；3 行数据按 2 行上限返回并标记截断。

## 2. 管理 API

- [x] 2.1 新增 `POST /api/sql`，请求体包含 `sql` 与可选 `limit`（1–500），复用 `mode=ro` 连接；非法语句返回 400，执行失败返回 200 + `error`。验证：`TestClient` 覆盖成功、400、执行失败、业务库缺失。
- [x] 2.2 在 `create_app` 中增加独立查询锁并暴露到 `app.state.sql_lock`，执行中重复请求返回 409。验证：手动加锁后请求返回 409。
- [x] 2.3 新增 `tests/test_admin_sql.py` 覆盖查询、截断、超时（monkeypatch 缩短超时）、多语句、只读性（业务库 mtime 与行数不变）。验证：`cd src/backend && uv run pytest -q` 全部通过。

## 3. 前端页面

- [x] 3.1 在 `types.ts` 增加查询结果类型，在 `api.ts` 增加 `runSql()`（沿用统一 15 秒超时即可，接口自身 5 秒中断）。验证：`npm run type-check` 通过。
- [x] 3.2 新增 `pages/SqlConsole.tsx` 并在 `App.tsx` 注册「SQL 查询」Tab：多行输入、执行按钮、进行中禁用、动态列结果表、行数/截断/耗时提示、错误提示。验证：`npm run build` 通过。
- [x] 3.3 浏览器实测：执行一条查询看到结果表；提交写语句看到 400 提示；刷新后输入与结果清空。

## 4. 文档与集成验证

- [x] 4.1 更新根 `readme.md` 与 `src/backend/scheduler/README.md`：管理页区域数量、SQL 查询只读与限制说明。
- [x] 4.2 在 dev 库执行一次真实查询（如查看 S1 重复样本），记录耗时与返回行数，确认业务库未被修改。
