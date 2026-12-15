# Design

## Context

`ensure_schema` 的既有约定是「只在表缺失时创建，不修改已存在的表结构」。存量库中已存在 3,444 条重复行，如果启动时自动建唯一索引会直接失败，因此约束的引入必须区分新库与存量库。

## Goals / Non-Goals

**Goals:**

- 新库从第一天起就不可能写入重复 `sina_id`。
- 存量库通过一次显式、可回滚、可预演的脚本完成清洗并加约束。
- 写入路径在并发竞争下不报错、不重复、不产生孤儿标签。

**Non-Goals:**

- 不做数据库自动迁移，不改变 `ensure_schema` 的语义。
- 不解决「两个调度进程同时运行」的部署问题；唯一约束只保证数据不重复。
- 不修复 `create_time` 的时区隐患（属于另一项变更）。

## Decisions

### 唯一约束只进入建表语句

`SCHEMA_SQL` 的 `sf_news` 增加 `UNIQUE (sina_id)`。`CREATE TABLE IF NOT EXISTS` 对已有表不生效，因此存量库不会被意外改动；新库自动获得保护。存量库的唯一索引由修复脚本在清洗后创建。

替代方案：在 `ensure_schema` 里无条件 `CREATE UNIQUE INDEX IF NOT EXISTS`。被否——存量库有重复数据时会让调度器启动失败，违背「启动不迁移」的约定。

### 冲突忽略写入用 rowcount 判定

`insert_news` 改为 `INSERT OR IGNORE`，通过 `cursor.rowcount == 0` 判定被忽略并返回 `None`。相比 `ON CONFLICT DO NOTHING` + `RETURNING`，前者在旧版 SQLite 上也可用，且行为直观。

`_insert_feeds` 在拿到 `None` 时把 `sina_id` 加入 `existing` 并跳过标签写入，避免给未新增的记录建立关联，也不会虚增新增计数。

### 修复脚本独立于调度器

脚本只依赖标准库 `sqlite3` 与 `argparse`，不 import 调度器模块，这样在旧环境或只装了 Python 的机器上也能执行。默认数据库路径为仓库下的 `data/various_data_dev.db`，可用 `--db` 覆盖。

执行顺序固定为：S1 迁移标签 → 删除非保留关联 → 删除非保留快讯 → S2 删除空正文及其关联 → S4 删除空名标签及其关联 → 创建唯一索引。最后一步放在事务内，索引创建失败会整体回滚，不会留下「清洗完但没有约束」的半成品。

### 写入前自动备份

`--apply` 先用 SQLite 的 `Connection.backup()` API 生成 `<库名>.backup-YYYYmmdd-HHMMSS.db`，再打开可写连接。选择备份 API 而不是文件复制：即使有只读进程占着库，也能得到一致性快照，不会复制到写入中途的半成品。备份失败直接抛错退出，不进入清洗。

### 保留行在 Python 中选出

用一次 JOIN 读取重复组涉及的行（几千行）与这些行的关联，在 Python 里按「关联数 → 正文长度 → id」选出保留行，再写入临时表 `dup_keeper` 供后续 SQL 使用。

最初尝试用 SQL 窗口函数并在 `ORDER BY` 中放相关子查询统计关联数。`sf_news_tag.left_id` 没有索引，3,444 个候选行各自全表扫描 171 万条关联，实测 10 分钟仍未完成。改为 Python 计算后，整个 `--apply` 约 16 秒。

## Risks / Trade-offs

- [库里存在跨标签指向非保留行的关联，迁移时可能产生重复 (keep_id, right_id)] → 迁移使用 `INSERT ... SELECT DISTINCT` 且带 `NOT EXISTS` 判断。
- [清洗后仍有并发写入，索引创建会失败] → 脚本要求停调度进程；失败时事务回滚，可重新执行。
- [删除空正文记录后无法自动补抓] → 脚本在输出中明确提示；需要内容只能按 `sina_id` 回源补录。
- [新库唯一约束与冻结模型基线不一致] → 这是有意的数据完整性增强；基线校验脚本当前已不可运行，不构成阻塞。
