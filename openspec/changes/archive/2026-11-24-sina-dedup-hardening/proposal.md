# Proposal

## Why

数据检查 S1 发现 3,437 组重复 `sina_id`、3,444 条多余记录。抽样显示重复行的时间完全相同、`id` 相邻（`id_span = 1`），说明同一个 `sina_id` 在极短时间内被写了两次。

现有去重只在一个进程的一次运行内有效：`_insert_feeds` 先查库、插入后再把 id 加入内存集合。两个写入方（两个调度进程、或新旧程序并存）会在对方提交前读到相同的 `MAX(sina_id)`，随后各自插入；`sf_news.sina_id` 没有唯一约束，数据库层无法拦截。2023 年占 99.6%，但 2024–2026 仍有 13 组，说明机制至今仍存在。

## What Changes

- 新建库的 `sf_news.sina_id` 增加唯一约束；存量库由修复脚本在清洗后显式创建唯一索引。
- `insert_news` 改为冲突忽略写入，返回 `None` 表示未新增；任务在未新增时跳过标签写入，也不计为新增。
- 新增一次性修复脚本 `scripts/repair_sina_duplicates.py`：默认 dry-run 输出将合并/删除的数量，`--apply` 时先自动创建带时间戳的一致性备份，再写入；覆盖 S1 去重（保留标签最多 → 正文最长 → id 最小）、S2 空正文清理、S4 空名标签清理，并在最后创建唯一索引。
- 不做自动迁移：`ensure_schema` 保持「不修改已存在表结构」的约定，存量库必须显式执行修复脚本。

## Capabilities

### New Capabilities

- `sina-dedup`: 快讯唯一性约束、冲突容忍写入与一次性数据修复的可验证行为。

### Modified Capabilities

无。

## Impact

- 修改：`src/backend/scheduler/lib/db.py`（建表语句、`insert_news`）、`src/backend/scheduler/tasks/sina_news.py`（跳过标签与计数）。
- 新增：`scripts/repair_sina_duplicates.py`、`tests/test_sina_dedup.py`、`tests/test_sina_news.py`。
- 修改测试：`tests/test_admin_checks.py` 中构造历史重复数据的用例改用无唯一约束的旧库。
- 文档：根 `readme.md` 与 `src/backend/scheduler/README.md` 说明唯一约束与修复脚本。
- 不修改：数据检查器、管理 API、调度账本结构。
