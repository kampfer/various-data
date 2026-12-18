# various-data

定时数据采集与备份服务：APScheduler 按 cron 触发任务，SQLite 账本记录运行、重试、补跑与告警；进程内集成 React 管理页、只读数据检查和数据同步 API。

## 重要角色

| 角色 | 主要职责 |
| --- | --- |
| 调度器 | 触发任务、维护水位与运行账本；启动时检查数据库完整性并补账，失败按策略重试、告警 |
| 任务消费者 | 单线程串行执行任务，避免并发写库；退出时有序停止调度器、消费者和管理服务 |
| 管理服务 | 提供管理页面与 API：任务状态、运行记录、手动执行/重试/取消、数据检查、只读 SQL 和日志 |
| 同步服务 | 向 leek-kitchen 等下游提供可同步库清单、一致性快照和增量切片；调度账本不对外同步 |
| 运维脚本 | 打包部署、服务启停、远程数据库备份和重复数据修复 |

## 主要模块

```
src/backend/
  scheduler/          入口、配置、任务注册、运行账本、消费执行、补账与告警
    tasks/            sina_news / omo / daily_kline / db_backup
  admin/              管理 API、只读数据检查与 SQL 查询
  api/                数据 API
  sync/               可同步库注册表与表同步策略（market / sinaFinancialNews）
src/frontEnd/         React 18 + antd 5 管理页面
deploy/               打包、安装、远程部署与备份脚本
scripts/              数据修复、OMO 解析回归与新闻统计脚本
tests/                后端测试
data/                 业务库、调度账本与 market.db（git 忽略）
log/、backup/         运行日志与数据库备份
```

内置任务：

| 任务 | 频率 | 产出 |
| --- | --- | --- |
| `sina_news` | 每小时整点 | 新浪财经快讯，写入 `sf_news` / `sf_tag` / `sf_news_tag` |
| `omo` | 每天 12:00 | 央行公开市场业务公告，写入 `omo_*` |
| `stock_master` | 每周日 04:00 | 刷新 A 股证券清单，写入 `market.db` 的 `stock_master` |
| `daily_kline` | 每天 18:00（非交易日跳过） | 增量更新 A 股不复权日线与公司行为，并执行数据校验；写入 `market.db` 的 `daily_bars` / `corporate_actions` |
| `db_backup` | 每月 1 日 00:00 | 业务库一致性快照，写入 `backup/` |

## 使用方法

### 环境要求

- Python 3.12+ 与 [uv](https://docs.astral.sh/uv/)
- Node.js 20+ 与 npm（仅构建前端时需要）
- PuTTY（仅密码模式远程部署或备份时需要）

### 启动与测试

```bash
# 安装后端依赖
uv sync --project src/backend

# 构建管理页面
cd src/frontEnd
npm install
npm run build
cd ../..

# 开发模式启动
uv run --project src/backend python src/backend/scheduler/main.py --mode dev
```

启动后访问 http://127.0.0.1:8787 。

```bash
# 生产模式
uv run --project src/backend python src/backend/scheduler/main.py --mode pro

# 后端测试
cd src/backend && uv run pytest

# 前端热更新（3001 端口，/api 代理到 8787）
cd src/frontEnd && npm run dev
```

入口只有 `--mode dev|pro` 一个参数，管理服务（含同步 API）随进程启动。手动执行任务请使用管理页「立即执行」。

### 配置

```bash
cp src/backend/scheduler/config.local.example.yaml src/backend/scheduler/config.local.yaml
```

`config.local.yaml` 已被 git 忽略，常用配置：

| 键 | 说明 | 默认 |
| --- | --- | --- |
| `retry.max_attempts` | 最大尝试次数（含首次） | 3 |
| `retry.interval_seconds` | 重试间隔秒数 | 300 |
| `smtp.*` | 告警邮箱；缺省时只记日志 | 不发信 |
| `admin.host` / `admin.port` | 管理与同步服务监听地址、端口 | `127.0.0.1` / `8787` |

路径约定：

- 业务库 `data/various_data.db`（dev 为 `various_data_dev.db`），调度账本 `data/scheduler.db`（dev 为 `scheduler_dev.db`）
- 行情库 `data/market.db`，日志 `log/scheduler.log`，备份 `backup/`

> 管理页、数据检查、SQL 查询和同步 API 均无登录鉴权。部署配置为 `0.0.0.0` 时必须用防火墙限制来源；远程访问建议使用 SSH 隧道。

### 管理页面

页面包含概览、任务、运行记录、数据检查、SQL 查询和日志六个区域。写操作仅有立即执行、重试失败、取消待执行和清理历史；数据检查与 SQL 查询均使用只读连接，不写入业务库。

### 数据同步 API

可同步库由 `src/backend/sync/registry.py` 注册：

| 逻辑名 | 表策略 |
| --- | --- |
| `market` | `daily_bars`=window（5 天重叠 + 新股全史）；`stock_master` / `corporate_actions`=full |
| `sinaFinancialNews` | `sf_news` / `sf_news_tag`=append；`sf_tag` / `app_state` / `omo_*`=full |

| 端点 | 说明 |
| --- | --- |
| `GET /api/sync/dbs` | 可同步库清单与 schema 版本 |
| `GET /api/sync/{db}/manifest` | 握手清单、表水位、主键与列信息 |
| `GET /api/sync/{db}/snapshot` | 整库一致性快照下载 |
| `GET /api/sync/{db}/delta?表名=水位&...` | 单事务一致性增量切片 |

`full` 返回全表，`append` 返回水位后的新行，`window` 返回重叠窗口并补全新股历史。客户端发现表结构与 manifest 不一致时，应回退到 snapshot 重新同步。

```bash
curl http://127.0.0.1:8787/api/sync/dbs
curl "http://127.0.0.1:8787/api/sync/market/delta?daily_bars=2026-12-15"
```

### 打包与部署

```bash
# 本地构建部署包（默认先构建前端）
python deploy/build_zip.py
python deploy/build_zip.py --skip-frontend   # 前端无改动时跳过构建

# 服务器安装
sudo unzip various-data-scheduler-*.zip -d /srv
cd /srv/various-data-scheduler
sudo bash deploy/install.sh install
```

常用运维命令：

```bash
sudo bash deploy/install.sh start|stop|restart|status
sudo bash deploy/install.sh logs 200
sudo bash deploy/install.sh logs -f
sudo bash deploy/install.sh upgrade
sudo bash deploy/install.sh uninstall   # 保留 data/log/backup
```

`install` 已包含依赖同步、运行目录准备和服务重启，因此首次安装或使用一键部署后无需再执行 `upgrade`。只有手动覆盖解压新代码后的日常升级才需要：

```bash
sudo unzip -o various-data-scheduler-*.zip -d /srv
cd /srv/various-data-scheduler && sudo bash deploy/install.sh upgrade
```

Windows 本地一键部署：先修改 [deploy_remote.ps1](deploy/deploy_remote.ps1) 顶部 `$Config` 中的地址、用户、端口与认证方式（`Password` 留空则运行时提示输入，也可设置 `KeyPath` 使用密钥），然后在项目根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\deploy_remote.ps1
```

前端无改动时可追加 `-SkipFrontend`，复用已有部署包可追加 `-SkipBuild`。systemd 不可用时，安装脚本自动降级为进程模式（PID 文件 + 开机自启），上述运维命令保持不变。

### 备份与修复

`db_backup` 每月自动备份；需要将远程业务库拉到本地时：

```powershell
.\deploy\backup_remote_db.ps1
# 可用 -HostName、-User、-Port、-RemoteDir 等参数覆盖默认配置
```

清理新浪快讯重复数据时，先 dry-run，确认后再执行 `--apply`；实际写入前会自动创建带时间戳的备份：

```bash
uv run --project src/backend python scripts/repair_sina_duplicates.py --db data/various_data.db
uv run --project src/backend python scripts/repair_sina_duplicates.py --db data/various_data.db --apply
```

线上应停服后在部署包根目录执行，并使用服务运行用户及 `src/backend/.venv/bin/python`，避免备份和 SQLite WAL 文件属主错误。
