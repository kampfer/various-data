# db-sync-api Specification

## Purpose

提供与具体数据库无关的通用同步 HTTP 通道：消费方以本地副本消费数据，服务端只负责握手清单、全量快照与一致性增量切片，让任意注册库都能被安全、高效地镜像到消费端本地。

## Requirements

### Requirement: 可同步库注册与发现

系统 SHALL 以注册表声明可同步的逻辑库（逻辑名 → 数据库文件与同步计划），并提供 `GET /api/sync/dbs` 返回注册清单。未注册的库 MUST NOT 可同步；服务端私有运行状态库（调度器账本）MUST NOT 注册。

#### Scenario: 发现可同步库

- **WHEN** 请求 `GET /api/sync/dbs`
- **THEN** 返回已注册逻辑库清单（至少含 `market` 与 `sinaFinancialNews`）
- **AND** 每项包含逻辑名与 schema_version

#### Scenario: 未注册库拒绝访问

- **WHEN** 请求 `GET /api/sync/scheduler/manifest`（未注册逻辑名）
- **THEN** 返回 404，MUST NOT 暴露任何数据库内容

### Requirement: 握手清单

系统 SHALL 提供 `GET /api/sync/{db}/manifest`，返回 schema_version、不透明 version、warnings 与各表的 count/watermark/pk/columns。version MUST 在库内任何数据变更后改变；count 与 watermark MUST 反映当前真实数据，MUST NOT 使用进程内永久缓存的陈旧统计。columns MUST 反映该表当前真实列结构（列名、类型、主键位置），以 `PRAGMA table_info` 现算，供客户端检测结构漂移。

#### Scenario: 清单字段完整

- **WHEN** 请求 `GET /api/sync/market/manifest`
- **THEN** 返回 schema_version、version、warnings
- **AND** tables 中每张表包含 count、watermark、pk、columns 字段
- **AND** columns 为该表按序的列清单，每列含 name、type、pk

#### Scenario: 列结构随表结构变化

- **WHEN** 注册库某表新增一列后请求 manifest
- **THEN** 该表 columns MUST 包含新列，与服务端当前表结构一致

#### Scenario: 数据变更后版本改变

- **WHEN** 采集流水线成功运行一次后再次请求 manifest
- **THEN** version MUST 与运行前不同

#### Scenario: 无变更时版本稳定

- **WHEN** 数据无任何变更时连续两次请求 manifest
- **THEN** 两次 version MUST 相同

### Requirement: 全量快照下载

系统 SHALL 提供 `GET /api/sync/{db}/snapshot`，流式返回该库的一致性整库 SQLite 快照。快照 MUST 可通过 integrity_check；生成快照 MUST NOT 阻塞并发采集写入。

#### Scenario: 快照完整可用

- **WHEN** 请求 `GET /api/sync/market/snapshot` 并保存响应体为文件
- **THEN** 文件 MUST 是可打开的 SQLite 库且 integrity_check 通过
- **AND** 各表 count 与下载时刻 manifest 一致（允许下载期间新提交导致的滞后，以快照切片为准）

#### Scenario: 快照不阻塞采集

- **WHEN** 快照生成期间采集流水线正在写入
- **THEN** 写入 MUST NOT 被快照阻塞
- **AND** 快照内容为某一一致性切片的完整数据

### Requirement: 一致性增量切片

系统 SHALL 提供 `GET /api/sync/{db}/delta`，以查询参数接收客户端各表水位（参数名=表名，值=水位），在单个读事务内计算并返回各表行集与本切片的 version 戳。响应 MUST 是跨表一致性切片，MUST NOT 出现跨表撕裂读。

#### Scenario: 日常增量

- **WHEN** 客户端以本地各表水位请求 `GET /api/sync/market/delta`
- **THEN** 返回各表按策略计算的行集与切片 version
- **AND** 客户端应用后本地各表 count 与切片时刻服务端一致

#### Scenario: 计算期间发生提交

- **WHEN** delta 计算期间采集流水线提交了新数据
- **THEN** 响应 MUST 仍为单一一致性切片（全部表来自同一读事务）

#### Scenario: 非法表名拒绝

- **WHEN** delta 查询参数含未注册的表名
- **THEN** 返回 4xx 显式错误，MUST NOT 返回部分结果

### Requirement: 表级同步策略

注册表中每张表 SHALL 声明一种同步策略：`full`（忽略水位，返回全表）、`append`（返回水位之后的新行）、`window`（返回日期不早于客户端水位减去服务端重叠天数的行）。`window` 表 MUST 并入水位之后首次出现的主键（新上市标的）的全部历史行。重叠天数 MUST 由服务端声明，客户端 MUST NOT 需要感知该常量。

#### Scenario: full 表全量返回

- **WHEN** delta 请求中 corporate_actions 声明为 full
- **THEN** 无论客户端水位为何，返回该表全部行

#### Scenario: append 表只返回新行

- **WHEN** 客户端 sf_news 水位为本地 max(id)
- **THEN** 仅返回 id 大于该水位的行

#### Scenario: window 表覆盖回写窗口

- **WHEN** 客户端 daily_bars 水位为本地最大 bar 日期，服务端重叠为 5 天
- **THEN** 返回 date >= 水位 − 5 天的全部行（含被回写修正的近端 bar）

#### Scenario: 新股全史补全

- **WHEN** 某标的 list_date 晚于客户端 daily_bars 水位
- **THEN** delta 的 daily_bars 行集 MUST 包含该标的全部历史 bar

### Requirement: 同步端点并发与失败语义

同步端点 SHALL 每请求使用独立数据库连接；并发同步请求 MUST NOT 相互触发连接重置或数据损坏。库文件缺失或不可打开时 MUST 返回 503 显式错误。

#### Scenario: 并发请求安全

- **WHEN** 多个 manifest/delta/snapshot 请求并发到达
- **THEN** 各请求 MUST 正常完成，MUST NOT 出现连接重置

#### Scenario: 库缺失显式失败

- **WHEN** 注册库文件缺失时请求其 manifest
- **THEN** 返回 503，错误信息指向该库不可用
