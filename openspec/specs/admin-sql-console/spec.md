# admin-sql-console Specification

## Purpose

为管理服务提供一个强制只读的 SQL 查询入口，用于查看异常样本、临时统计与修复验证，同时避免把管理页面变成可写库的工具。

## Requirements

### Requirement: 只读查询执行

系统 SHALL 提供接口执行用户提交的单条 SQL，并一次性返回结果。查询 MUST 使用只读连接，且 MUST 只接受以 `SELECT`、`WITH` 或 `EXPLAIN` 开头的语句。`PRAGMA`、`ATTACH`、建表、写入等语句 MUST 被拒绝。一次请求 MUST 只执行一条语句。

#### Scenario: 执行查询

- **WHEN** 用户提交一条合法的 `SELECT` 语句
- **THEN** 系统在只读连接上执行并返回列名与数据行

#### Scenario: 拒绝写操作

- **WHEN** 用户提交 `INSERT`、`UPDATE`、`DELETE`、`PRAGMA`、`ATTACH` 或建表语句
- **THEN** 系统返回 400 并说明仅支持只读查询，且不执行该语句

#### Scenario: 多语句

- **WHEN** 用户一次提交多条以分号分隔的语句
- **THEN** 系统拒绝执行并返回错误说明

### Requirement: 查询限制

一次查询 MUST 在 5 秒后中断并返回超时错误。返回行数默认 200 行、最多 500 行，超出时 MUST 标记结果已截断。

#### Scenario: 查询超时

- **WHEN** 查询执行超过 5 秒仍未完成
- **THEN** 系统中断查询并返回超时错误，服务其余接口仍可用

#### Scenario: 结果被截断

- **WHEN** 查询返回的行数超过请求的行数上限
- **THEN** 系统只返回上限行数，并在结果中标记已截断

### Requirement: 并发互斥

同一时刻 MUST 只允许一个 SQL 查询执行；执行期间的重复请求 MUST 返回 409 且不启动第二个查询。

#### Scenario: 并发查询

- **WHEN** 上一个查询尚未完成时再次提交查询
- **THEN** 系统返回 409，后一个请求不执行

### Requirement: 结果结构

结果 SHALL 包含列名、数据行、返回行数、是否截断、耗时与错误信息。执行失败时 MUST 返回空列与空行，并在错误字段说明原因。

#### Scenario: 成功结果

- **WHEN** 查询执行成功
- **THEN** 结果包含列名、数据行、行数、截断标记与耗时，错误字段为空

#### Scenario: 执行失败

- **WHEN** 查询因表不存在、语法错误或超时而失败
- **THEN** 结果包含错误说明，列与行均为空，HTTP 状态仍为 200

### Requirement: 结果不持久化

查询语句与结果 MUST NOT 写入数据库或文件，页面刷新后 MUST NOT 保留上一次的查询与结果。

#### Scenario: 刷新页面

- **WHEN** 用户执行查询后刷新页面
- **THEN** 查询框与结果区域回到初始状态

### Requirement: 查询页面

管理页面 SHALL 提供 SQL 查询区域，包含语句输入、执行入口、结果表格、耗时与截断提示、错误提示；查询进行中 MUST 禁用重复提交。

#### Scenario: 执行并查看结果

- **WHEN** 用户输入 SQL 并点击执行
- **THEN** 页面展示动态列的结果表格，以及返回行数、是否截断与耗时

#### Scenario: 查询失败

- **WHEN** 接口返回错误信息
- **THEN** 页面展示错误原因，输入内容保留，可修改后再次执行
