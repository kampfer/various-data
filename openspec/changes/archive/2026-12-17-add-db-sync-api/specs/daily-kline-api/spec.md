# Spec Delta

## REMOVED Requirements

### Requirement: 日线 K 线查询

**Reason**: 消费端改为本地副本 + 启动同步模型，逐只读取端点不再是服务边界；全市场逐只 HTTP 预加载实测 8~9 分钟且共享单连接并发不安全。
**Migration**: 日线数据经 `db-sync-api` 的 `market` 库同步（daily_bars 为 window 策略）镜像到消费端本地副本消费。

### Requirement: 股票清单查询

**Reason**: 同上，逐只/清单读取端点退役。
**Migration**: stock_master 经 `db-sync-api` delta 以 full 策略整表同步；时点过滤由消费端本地副本承接。

### Requirement: 股票详情查询

**Reason**: 同上，逐只读取端点退役。
**Migration**: 标的详情由消费端从本地副本的 stock_master 按时点过滤得出。

### Requirement: 公司行为查询

**Reason**: 同上，逐只读取端点退役。
**Migration**: corporate_actions 经 `db-sync-api` delta 以 full 策略整表同步（服务端每次全量重 fetch，全量替换保证任意历史修正正确）。

### Requirement: 数据健康检查

**Reason**: 健康检查职责由同步握手清单承接。
**Migration**: `GET /api/sync/market/manifest` 返回 version（对应原 data_version / corporate_actions_version）、latest_bar_date、stock_count、bar_count、warnings 等等价信息。
