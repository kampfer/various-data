# Tasks

测试命令均在 `src/backend` 目录下执行（`uv run pytest`，testpaths 指向 `../../tests`）；单文件验证用 `-k` 过滤（显式传 `../../tests/...` 路径会使 rootdir 漂移、丢失 pythonpath 配置）。

## 1. 配置层

- [x] 1.1 `scheduler/config.py`：`AdminSettings` 移除 `enabled` 字段；新增 `_build_admin(raw)` 解析本地配置 admin 段（host/port 缺省 127.0.0.1:8787，port 非整数或越界抛 ValueError）；`build_config(mode)` 移除 admin 注入参数并接入 `_build_admin`。验证：新增 `tests/test_config_admin.py`（缺省/自定义/非法 port/非映射降级），`uv run pytest -k config_admin`
- [x] 1.2 `scheduler/config.py`：`AdminSettings.describe` 与 `describe_config` 去掉「已关闭」分支。验证：`tests/test_config_admin.py` 增 describe 断言，`uv run pytest -k config_admin`

## 2. CLI 精简与管理服务无条件启动

- [x] 2.1 `scheduler/main.py`：`parse_args` 只保留 `--mode`；删除 `--print-registry` / `--run-once` 分支与模块 docstring 中的示例。验证：`uv run python scheduler/main.py --help` 仅列 --mode；`uv run pytest -k main_wiring`
- [x] 2.2 `admin/server.py`：`AdminServer.start()` 删除 enabled 短路；`scheduler/main.py` 管理服务无条件构造（失败仍 runner.stop + 非零退出）；`admin/api.py` overview 的 `admin.enabled` 恒 True。验证：`uv run pytest -k "admin_server or admin_api"`
- [x] 2.3 测试更新：`tests/test_main_wiring.py` 删 no-admin 用例、`fake_build_config` 适配新签名、断言管理服务恒启动；`tests/test_admin_server.py` 删 enabled=False 用例；`tests/test_db_check.py` 适配 `build_config` 新签名。验证：`uv run pytest -k "main_wiring or admin_server or db_check"`

## 3. 统一数据库初始化

- [x] 3.1 新增 `scheduler/db_init.py`：`InitResult` 与 `ensure_databases(config)`（业务库 lib/db schema、账本 store.SCHEMA_SQL、market daily_kline schema；缺失建空库、已存在零操作）。验证：新增 `tests/test_db_init.py`（全缺失建三库且 schema/meta.schema_version 正确、已存在库内容与 mtime 不变），`uv run pytest -k db_init`
- [x] 3.2 `scheduler/main.py`：在 `check_databases` 之前接线 `ensure_databases` 并输出初始化日志。验证：`tests/test_main_wiring.py` 增断言（ensure 先于 check 被调用），`uv run pytest -k main_wiring`

## 4. 部署与配置样例

- [x] 4.1 `scheduler/config.local.example.yaml`：新增 admin 段示例（host/port 与注释）。验证：与 `_build_admin` 解析键逐一核对
- [x] 4.2 `deploy/run.sh`：只传 `--mode "${VD_MODE:-pro}"`，删除 VD_ADMIN_* 转换分支。验证：`bash -n deploy/run.sh` 语法检查（无 bash 时人工核对）+ grep 确认无 VD_ADMIN 残留
- [x] 4.3 `deploy/install.sh`：env 模板只留 VD_MODE；config.local.yaml 生成与 upgrade 路径均确保 admin 段（缺失追加 host: 0.0.0.0 / port: 8787）；防火墙提示改读 config.local.yaml。验证：`bash -n deploy/install.sh` + grep 确认 VD_ADMIN_ENABLED/HOST/PORT 不再被读取

## 5. 文档与注释

- [x] 5.1 `readme.md`：删除 --no-admin / --admin-host / --admin-port / --print-registry / --run-once 示例；配置表补 admin 段；部署参数表只留 VD_MODE；补统一初始化说明。验证：readme 命令与 `--help` 输出逐一核对
- [x] 5.2 `src/backend/scheduler/README.md`：同步删除已移除参数示例与相关运维段落。验证：grep 确认无 `--no-admin|--run-once|--print-registry|--admin-host|--admin-port` 残留
- [x] 5.3 `scheduler/tasks/sina_news.py`：任务锁注释去掉 `--run-once` 表述（锁逻辑不变）。验证：grep 确认 src 下无 `--run-once` 残留

## 6. 自检窗口日志

- [x] 6.1 `scheduler/db_check.py`：`check_database` 增加每库检查开始日志；`scheduler/main.py`：`check_databases` 前输出自检开始横幅（管理端口尚未监听），通过后输出「启动自检通过」。验证：`tests/test_db_check.py` 增 caplog 断言（开始日志先于结果），`uv run pytest -k db_check`
- [x] 6.2 `tests/test_main_wiring.py`：caplog 断言就绪类日志（管理服务已启动/调度器启动）出现在自检事件之后。验证：`uv run pytest -k main_wiring`
- [x] 6.3 `deploy/install.sh` 进程模式「已启动」提示改为「进程已拉起，服务就绪需待自检完成」；`deploy/deploy_remote.ps1` 健康检查失败提示改为自检窗口说明。验证：`bash -n deploy/install.sh` + 提示文案与自检顺序核对

## 7. 集成验证

- [x] 7.1 全量测试通过：`uv run pytest`（src/backend 下）
- [x] 7.2 规格校验通过：仓库根执行 `openspec validate simplify-startup --strict`

## Workflow follow-up

- 与 add-db-sync-api 一并部署（服务端先上线）；升级时 install.sh 补齐 admin 段，确认局域网 `/api/sync/dbs` 可达。
- 部署验证后归档本变更并核对归档结果。