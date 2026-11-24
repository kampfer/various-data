﻿# Tasks

## 1. 建表与写入

- [x] 1.1 在 `scheduler/lib/db.py` 的 `sf_news` 建表语句加入 `UNIQUE (sina_id)`，`insert_news` 改为 `INSERT OR IGNORE` 并在冲突时返回 `None`。验证：新库重复写入返回 `None` 且行数不变。
- [x] 1.2 更新 `tasks/sina_news.py` 的 `_insert_feeds`：未新增时加入已存在集合并跳过标签与计数。验证：重复 feed 只落一条、标签只落一组。

## 2. 修复脚本

- [x] 2.1 新增 `scripts/repair_sina_duplicates.py`：默认 dry-run 输出重复组、待删行、待迁移/待删关联、空正文、空名标签数量；`--apply` 先自动备份，再在单事务内完成清洗并创建唯一索引。验证：对 dev 库 dry-run 输出与检查器一致，且数据库 mtime 不变。
- [x] 2.2 脚本可重复执行：第二次 `--apply` 输出各项为 0 且不写库。验证：临时库上连续执行两次。
- [x] 2.3 `--apply` 写入前用 SQLite 备份 API 生成带时间戳快照，备份失败不写库。验证：子进程执行 `--apply` 后存在 `*.backup-*.db` 且快照保留清洗前行数。

## 3. 测试与历史用例

- [x] 3.1 新增 `tests/test_sina_dedup.py` 覆盖唯一约束、`insert_news` 返回 `None`、并发两连接重复写入。验证：`uv run pytest -q` 通过。
- [x] 3.2 新增 `tests/test_sina_news.py` 覆盖 `_insert_feeds` 遇到已存在记录时跳过标签与计数。验证：重复 feed 只产生一行与一组标签。
- [x] 3.3 调整 `tests/test_admin_checks.py`：需要构造历史重复数据的用例改用无唯一约束的旧库。验证：S1 用例仍能制造重复并命中。

## 4. 文档与集成验证

- [x] 4.1 更新根 `readme.md` 与 `src/backend/scheduler/README.md`：说明 `sina_id` 唯一约束、冲突忽略写入与修复脚本用法。
- [x] 4.2 在 dev 库执行 dry-run 并核对输出，备份后执行 `--apply`：删除 3,444 条重复快讯、4 条空正文、14 条空名标签，创建唯一索引；重跑检查 S1–S4 全部通过。
