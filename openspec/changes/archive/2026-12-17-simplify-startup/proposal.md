# Proposal

## Why

启动入口承担了过多可选分支：`--no-admin` 让管理/同步服务可被单独关掉（消费端依赖同步通道，关掉即断供），`--run-once` / `--print-registry` 在管理页「立即执行」与任务注册表展示就位后已无使用场景，`--admin-host` / `--admin-port` 与部署环境变量重复表达同一配置。同时各库的创建时机分散（业务库等首个任务、账本等 Store、market.db 等首次采集），首次部署时服务处于「半就绪」状态，缺乏统一策略。

## What Changes

- **BREAKING**：`main.py` 仅保留 `--mode`；移除 `--no-admin`、`--run-once`、`--print-registry`、`--admin-host`、`--admin-port` 五个参数。
- 管理服务（含同步 API）随调度进程**无条件启动**：要么全部服务启动，要么进程退出；`AdminSettings.enabled` 移除，管理端口被占用等启动失败仍以非零码退出。
- 监听地址与端口改由 `config.local.yaml` 的 `admin` 段配置（默认 `127.0.0.1:8787`）；部署侧 `install.sh` 生成/补齐该段（`0.0.0.0:8787`），`run.sh` 只传 `--mode`，`/etc/default` 仅保留 `VD_MODE`，移除 `VD_ADMIN_ENABLED` / `VD_ADMIN_HOST` / `VD_ADMIN_PORT`。
- 新增启动统一数据库初始化：业务库、调度账本、market.db 缺失时一律在启动阶段按各自标准 schema 创建空库并记日志；已存在的库不改动内容。损坏拒启检查维持现状（业务库 + 账本 quick_check；market.db 因数 GB 体积豁免启动扫描）。
- market.db 预创建后同步握手立即可用（空副本，首次采集后 version 变化触发增量）；503 仅表达真实故障。
- 概览接口保留 `admin.enabled` 字段恒为 `true`，前端零改动。
- 启动日志显式化自检窗口：自检开始输出提示（说明管理服务尚未监听）、逐库记录开始与结果，自检完成前不输出服务就绪类信息；部署脚本的「已启动/健康检查」提示同步区分「进程已拉起」与「服务就绪」。
- 文档同步：readme、scheduler/README 移除已删参数示例，补充统一初始化与本地配置说明。

## Capabilities

### New Capabilities

- `database-init`：启动阶段数据库统一初始化——缺失库按标准 schema 创建、已存在库不改动、损坏库拒绝启动的检查边界。

### Modified Capabilities

- `scheduler-admin`：「管理服务随调度进程启动」改为无条件启动、监听配置来自本地配置文件（移除启动参数开关与改地址端口的表述）；「数据访问与访问范围约束」的非回环告警场景由启动参数改为本地配置触发。

## Impact

- 代码：`scheduler/main.py`（参数与分支删减、初始化接线）、`scheduler/config.py`（admin 段解析、移除 enabled）、`admin/server.py`（移除 enabled 分支）、新增 `scheduler/db_init.py`；`admin/api.py` 概览字段恒真。
- 部署：`deploy/run.sh`、`deploy/install.sh`（env 模板、config.local.yaml 生成与升级补齐、防火墙提示改读本地配置）、`config.local.example.yaml` 增 admin 段。
- 测试：`test_main_wiring.py`（去 no-admin 用例）、`test_admin_server.py`（去 enabled=False 用例）、`test_db_check.py`（AdminSettings 签名）、新增 `test_db_init.py`。
- 消费方：leek-kitchen 不受影响（同步端点路径与协议不变）；运维不能再以参数关闭管理服务或改端口，改端口走 config.local.yaml。
- 依赖：零新增。