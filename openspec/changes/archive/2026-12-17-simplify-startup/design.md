# Design

## Context

动机见 proposal.md - Why。现状约束：

- `scheduler/main.py`：`parse_args` 提供 `--mode` 之外的 5 个参数；`--print-registry` / `--run-once` 在账本与检查之后提前退出；管理服务由 `config.admin.enabled` 条件构造（main.py:200-224）。
- `scheduler/config.py`：`AdminSettings(enabled, host, port)`，`build_config(mode, admin=None)` 仅接受 CLI 注入，不读本地配置的 admin 段；`config.local.yaml` 现只有 retry / smtp 两段。
- 建库时机分散：业务库由任务经 `lib/db.connect_business_db` 按需建；账本由 `Store.__init__`（store.py:81-87，幂等 executescript）建；market.db 由 `daily_kline/schema.connect`（幂等 ensure_schema，写 meta.schema_version）在首次采集建。`db_check.py` 只查业务库 + 账本，market.db 因数 GB 体积豁免（Android/Linux Deploy 部署，慢存储上全量扫描代价高）。
- 部署链路：`install.sh` 写 `/etc/default/various-data-scheduler`（VD_MODE / VD_ADMIN_ENABLED / VD_ADMIN_HOST / VD_ADMIN_PORT）→ `run.sh` 转成 CLI 参数；`install.sh:346` 用 `VD_ADMIN_HOST=0.0.0.0` 判断是否提示防火墙。
- 前端 `Overview.tsx` 读 `admin.enabled` 决定显示地址或「已关闭」。
- `sina_news.py` 的任务锁注释提到 `--run-once`；锁本身防多进程并发，与 CLI 无关，保留。

## Goals / Non-Goals

**Goals:**

- 启动入口只留 `--mode`；管理/同步服务与调度器同生共死
- 监听配置单一来源：config.local.yaml 的 admin 段
- 三库缺失统一在启动阶段初始化，服务启动即就绪

**Non-Goals:**

- 不改同步协议与端点（db-sync-api 不受影响）
- 不改 market.db 豁免启动完整性扫描的现状（性能约束）
- 不动前端代码（概览 `admin.enabled` 字段保留恒真）
- 不做旧 CLI 参数的兼容别名（BREAKING，直接移除）

## Decisions

### D1：CLI 只留 --mode，管理服务无条件启动

**选择**：删除 5 个参数与对应分支；`AdminSettings` 移除 `enabled` 字段；`AdminServer.start()` 删除 enabled 短路；main 中管理构造不再有条件分支，启动失败仍 `runner.stop()` + 非零退出（现有路径）。

**理由**：消费端依赖同步通道，「关管理留调度」是断供陷阱；run-once 直调 `spec.func()` 绕过账本/重试/串行约束，管理页「立即执行」是更安全的等价物；print-registry 的信息管理页任务区已覆盖。

**替代方案**：保留参数但废弃告警——用户明确要求移除，弃。

### D2：监听配置来自 config.local.yaml 的 admin 段

**选择**：`build_config(mode)` 解析本地配置 `admin: {host, port}`，缺省 `127.0.0.1:8787`；port 非法（非整数或越界）抛 ValueError 中止启动。部署默认 `0.0.0.0:8787` 由 install.sh 写入 config.local.yaml，而非环境变量。

**理由**：单一配置来源；本地配置文件已是 retry/smtp 的既定载体，运维心智一致。环境变量方案要保留 run.sh 转换层，与「去参数」目标重复。

**替代方案**：env 直读（VD_ADMIN_HOST/PORT）——部署链路多一层隐式约定，弃；固定回环——局域网消费端断供，弃。

### D3：统一初始化 ensure_databases，先于完整性检查与服务启动

**选择**：新增 `scheduler/db_init.py`，启动顺序变为 `ensure_databases → check_databases → Store → 补账 → Runner → Admin → Scheduler`。三库缺失即按各自标准 schema 建空库；已存在则零操作。market.db 预创建含 meta.schema_version，同步握手立即可用（空清单），首次采集后 version 变化触发增量。

**理由**：统一策略消除「半就绪」窗口；空 market 库的 count=0 是显式空态，优于 503 的「未就绪」歧义。初始化复用各库既有幂等建表函数，不复制 DDL。

**替代方案**：维持按需建库——用户指出策略不统一，弃；缺失拒启——破坏首次部署，弃。

### D4：概览接口 enabled 恒真，前端零改动

**选择**：`/api/overview` 的 `admin.enabled` 输出常量 True；AdminSettings 内部不再有该字段。

**理由**：避免前端 types/Overview 联动修改与重新构建；「已关闭」分支成为死代码但无害。

### D5：自检窗口日志显式化，顺序不变

**选择**：保持「自检先于管理服务」的顺序（quick_check 已是全量校验最快路径，822MB 本机 SSD 实测 ~1.1s，Android 慢存储放大到几十秒；无亚线性全量校验）。main 在 `check_databases` 前输出自检开始横幅（说明管理端口尚未监听、勿以端口未通判失败），`db_check.check_database` 内部记录每库检查开始日志，结果日志沿用 main 现有输出；自检通过后输出「启动自检通过」。就绪类日志（管理服务已启动/调度器启动）本就在自检之后，保持不变。部署侧：install.sh 进程模式「已启动」改为「进程已拉起，服务就绪需待自检完成」；deploy_remote.ps1 健康检查失败提示改为「可能仍在启动自检，稍后重试」。

**理由**：用户选择以日志消除「开机拒绝连接」的误判，而非调整启动顺序或异步化；改动最小，门禁语义不变。

**替代方案**：管理先行 / 干净退出标记跳过 / 自检异步化——均改变启动顺序或门禁语义，用户未采纳，弃。

## 文件清单与核心定义

**新增**：
- `src/backend/scheduler/db_init.py`
  ```python
  @dataclass(frozen=True)
  class InitResult:
      label: str
      path: Path
      created: bool

  def ensure_databases(config: Config) -> list[InitResult]:
      """三库缺失即建空库；已存在零操作。"""
  ```
  内部初始化器：业务库 `lib/db.connect_business_db + ensure_schema`；账本 `sqlite3.connect + executescript(store.SCHEMA_SQL)`；market `daily_kline/schema.connect`。
- `tests/test_db_init.py`、`tests/test_config_admin.py`

**修改**：
- `src/backend/scheduler/config.py`
  ```python
  @dataclass(frozen=True)
  class AdminSettings:
      host: str = DEFAULT_ADMIN_HOST
      port: int = DEFAULT_ADMIN_PORT
      # is_loopback / describe 保留，describe 去掉「已关闭」分支

  def build_config(mode: str) -> Config: ...   # 移除 admin 注入参数
  def _build_admin(raw: object) -> AdminSettings: ...
  ```
- `src/backend/scheduler/main.py`：`parse_args` 只留 `--mode`；删 print-registry / run-once 分支；接线 `ensure_databases`；管理无条件构造；自检开始横幅与通过日志。
- `src/backend/scheduler/db_check.py`：`check_database` 增加每库检查开始日志（logger "scheduler"）。
- `src/backend/admin/server.py`：`start()` 删 `if not self.settings.enabled: return`。
- `src/backend/admin/api.py`：overview 的 `admin.enabled` 恒 True。
- `src/backend/scheduler/tasks/sina_news.py`：锁注释去掉 `--run-once` 表述。
- `src/backend/scheduler/config.local.example.yaml`：增 admin 段示例。
- `deploy/run.sh`：`ARGS=(--mode "${VD_MODE:-pro}")`，删 VD_ADMIN_* 转换。
- `deploy/install.sh`：env 模板只留 VD_MODE；config.local.yaml 生成/升级时确保 admin 段（缺失追加 `host: 0.0.0.0` / `port: 8787`）；防火墙提示改读 config.local.yaml；进程模式启动提示区分「进程已拉起」与「服务就绪」。
- `deploy/deploy_remote.ps1`：健康检查失败提示改为自检窗口说明。
- `readme.md`、`src/backend/scheduler/README.md`：删已移除参数示例，补统一初始化与 admin 配置说明。
- `tests/test_main_wiring.py`（去 no-admin 用例、fake_build_config 签名）、`tests/test_admin_server.py`（去 enabled=False 用例）、`tests/test_db_check.py`（build_config 签名）。

## 伪代码

**启动顺序（main）**：
```
config = build_config(args.mode)            # admin 段来自本地配置
logger = setup_logging(config.log_dir)
for r in ensure_databases(config):          # 统一初始化
    log("数据库初始化: %s %s 新建=%s", r.label, r.path, r.created)
results = check_databases(config)           # 损坏门禁（业务库+账本）
if any failed: log error; return 1
store = Store(config.ledger_path)
... 恢复/清理/补账 ...
runner.start()
admin_server = AdminServer(create_app(ctx), config.admin, logger)   # 无条件
try: admin_server.start()
except AdminServerError: runner.stop(); return 1
scheduler.start()                           # 阻塞；退出依次停调度/消费者/管理
```

**ensure_databases**：
```
targets = [(业务库, config.db_path, init_business),
           (调度账本, config.ledger_path, init_ledger),
           (行情库, config.market_db_path, init_market)]
for label, path, init in targets:
    if path.exists():
        results.append(InitResult(label, path, created=False))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        init(path)                          # 各自幂等 schema 函数
        results.append(InitResult(label, path, created=True))
```

**install.sh 确保 admin 段（install 与 upgrade 均执行）**：
```
if ! grep -q '^admin:' config.local.yaml:
    printf '\nadmin:\n  host: 0.0.0.0\n  port: 8787\n' >> config.local.yaml
```

## Risks / Trade-offs

- [存量部署 config.local.yaml 无 admin 段 → 回落回环默认，局域网同步断供] → install/upgrade 强制补齐 admin 段（0.0.0.0:8787）；升级说明注明
- [端口冲突现在直接退出（旧可 --no-admin 绕过）] → 有意为之：要么全启动要么不启动；错误日志指明端口
- [空 market 库被消费端镜像为空副本] → count=0 显式空态，首次采集后 version 变化自动增量；消费端无需特殊处理
- [AdminSettings/build_config 签名变更波及测试与调用点] → 任务清单逐一列出，全量回归
- [旧 /etc/default 残留 VD_ADMIN_* 变量] → 不再被读取，无害；install 保留已有 env 文件不强制清洗

## Migration Plan

1. 实现 + 全量测试 + `openspec validate --strict`
2. 部署：上传新包 → `install.sh upgrade`（补齐 admin 段、重启）；run.sh 新版只传 --mode
3. 验证：`/api/sync/dbs` 局域网可达；首次部署场景三库自动创建
4. 回滚：git revert 后重跑 `install.sh install`（恢复旧 env 模板与 run.sh）；数据库文件不受影响

## Open Questions

（无。）