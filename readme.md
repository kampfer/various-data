# various-data

定时数据采集与备份服务：APScheduler 负责按 cron 触发，SQLite 账本负责记录每次运行、重试、补跑与告警状态，进程内附带一个 React + antd 管理页面。

## 功能

| 任务 | 频率 | 数据源 | 产出 |
| --- | --- | --- | --- |
| `sina_news` | 每小时整点 | 新浪财经快讯 | `sf_news` / `sf_tag` / `sf_news_tag` |
| `omo` | 每天 12:00 | 央行公开市场业务公告 | `omo_repo` / `omo_rrp` / `omo_mlf` / `omo_tmlf` / `omo_nb` / `omo_cb` |
| `db_backup` | 每月 1 日 00:00 | 本地业务库 | 在线快照写入 `backup/` |

可靠性设计：

- 每次计划触发先入账，再由单线程消费者串行执行，避免并发写库。
- 失败按 `max_attempts` / `interval_seconds` 重试，重试记录仍挂在同一条运行记录上。
- 启动时统一初始化三库（业务库、调度账本、market.db）：缺失即按标准 schema 建空库；随后对业务库与调度账本执行 SQLite 完整性检查，发现损坏立即记录错误并中止启动，避免拖到定时任务执行时才报错。
- 启动时按水位补账：可回溯任务合并补跑，不可回溯任务记 `lost` 并立即告警。
- 进程收到 SIGINT 时先停调度器，再停消费者与管理服务，不遗留半执行状态。
- 管理页提供按需数据检查：以只读方式扫描业务库，检查结构约束、字段语义与完整性，逐项列出并标记通过/异常，结果一次性返回、不落库。

## 目录结构

```
src/
  backend/                     Python 后端（一个 uv 项目）
    pyproject.toml             依赖清单
    uv.lock
    admin/                     管理 API（FastAPI + 线程内 uvicorn）
      checks/                  数据检查器（只读业务库，结果不落库）
      sql_console.py           只读 SQL 查询（白名单 + 5 秒超时 + 行数上限）
    api/                       数据 API（sync 同步路由）
    sync/                      可同步库注册表与每库同步计划（market / sinaFinancialNews）
    scheduler/                 调度器
      main.py                  入口
      config.py                路径、时区、重试、SMTP
      registry.py              任务注册
      store.py                 运行账本
      runner.py                单线程消费者
      catchup.py               启动补账
      alert.py                 邮件告警
      lib/                     业务库与日志
      tasks/                   sina_news / omo / db_backup
      config.local.example.yaml
  frontEnd/                    管理页面（React 18 + antd 5）
    dist/                      构建产物（git 忽略）
deploy/                        打包、部署与远程备份脚本
  backup_remote_db.ps1         远程快照并断点续传下载业务库
scripts/                       数据修复与结构校验脚本
tests/                         后端测试
data/                          业务库与调度账本（git 忽略）
log/                           运行日志
backup/                        数据库备份
```

## 环境要求

- Python 3.12+
- [uv](https://docs.astral.sh/uv/)
- Node.js 20+ 与 npm（仅构建前端时需要）
- PuTTY（使用 `deploy_remote.ps1` 或 `backup_remote_db.ps1` 的密码模式时需要）

## 快速开始

```bash
# 1. 安装后端依赖
uv sync --project src/backend

# 2. 构建管理页面
cd src/frontEnd
npm install
npm run build
cd ../..

# 3. 启动（dev 模式）
uv run --project src/backend python src/backend/scheduler/main.py --mode dev
```

启动后访问 http://127.0.0.1:8787 。

## 常用命令

```bash
# 生产模式（读写 data/various_data.db 与 data/scheduler.db）
uv run --project src/backend python src/backend/scheduler/main.py --mode pro

# 后端测试
cd src/backend && uv run pytest

# 前端热更新开发（3001 端口，/api 代理到 8787）
cd src/frontEnd && npm run dev
```

启动入口只有 `--mode` 一个参数；管理服务（含同步 API）随进程无条件启动，监听地址与端口在 `config.local.yaml` 的 `admin` 段配置。手动执行任务请使用管理页「立即执行」。

`main.py` 会自行把 `src/backend` 加入 `sys.path`，不依赖当前工作目录或 `PYTHONPATH`。

## 配置

```bash
cp src/backend/scheduler/config.local.example.yaml src/backend/scheduler/config.local.yaml
```

`config.local.yaml` 已被 git 忽略，可配置：

| 键 | 说明 | 默认 |
| --- | --- | --- |
| `retry.max_attempts` | 最大尝试次数（含首次） | 3 |
| `retry.interval_seconds` | 重试间隔秒数 | 300 |
| `smtp.*` | 告警邮箱；缺省时降级为只记日志 | 不发信 |
| `admin.host` | 管理服务（含同步 API）监听地址 | `127.0.0.1` |
| `admin.port` | 管理服务监听端口 | `8787` |

路径约定：

- 业务库：`data/various_data.db`（dev 为 `data/various_data_dev.db`）
- 调度账本：`data/scheduler.db`（dev 为 `data/scheduler_dev.db`）
- 日志：`log/scheduler.log`
- 备份：`backup/`

快讯唯一性：新库的 `sf_news.sina_id` 带唯一约束，写入冲突会被忽略。存量库需先停调度，再执行修复脚本：默认 dry-run 预览；加 `--apply` 时脚本会先创建带时间戳的备份，再清洗重复、空正文与空名标签并创建唯一索引。

```bash
uv run --project src/backend python scripts/repair_sina_duplicates.py --db data/various_data.db
uv run --project src/backend python scripts/repair_sina_duplicates.py --db data/various_data.db --apply
```

## 后台管理

页面包含六个区域：

- 概览：待执行、待重试、运行中、今日成功/失败、环境与账本路径
- 任务：cron、补跑策略、重试参数、下次触发、水位、最近一次结果
- 运行记录：分页与筛选、错误详情、重试失败记录、取消待执行、按天清理历史
- 数据检查：手动触发新浪快讯检查，逐项标记通过/异常，展示级别统计、扫描范围与发现项明细；只读业务库，结果不落库
- SQL 查询：执行单条 `SELECT / WITH / EXPLAIN` 查看样本与临时统计；只读连接，5 秒超时，最多 500 行
- 日志：`log/scheduler.log` 尾部，可调行数并自动刷新

写操作仍是四个：立即执行、重试失败、取消待执行、按天数清理历史；数据检查与 SQL 查询均为只读操作，不写入任何库。

页面不提供登录鉴权，默认只绑定回环地址；需要远程访问时应通过 SSH 隧道或防火墙限制来源。

## 数据同步 API

消费端（leek-kitchen）采用「本地 SQLite 副本 + 启动握手 + 自动增量同步」模型，服务端提供与具体库无关的通用同步通道 `/api/sync/`。可同步库由注册表声明：

| 逻辑名 | 数据库文件 | 表策略 |
| --- | --- | --- |
| `market` | `data/market.db` | `daily_bars`=window（5 天重叠 + 新股全史补全）；`stock_master` / `corporate_actions`=full |
| `sinaFinancialNews` | `data/various_data.db`（dev 为 `various_data_dev.db`） | `sf_news` / `sf_news_tag`=append；`sf_tag` / `app_state` / `omo_*`=full |

`scheduler.db` 为调度器私有账本，不注册、不可同步。

四个端点：

| 端点 | 说明 |
| --- | --- |
| `GET /api/sync/dbs` | 可同步库清单（逻辑名 + schema_version） |
| `GET /api/sync/{db}/manifest` | 握手清单：schema_version、不透明 version、warnings 与各表 count/watermark/pk/columns |
| `GET /api/sync/{db}/snapshot` | 整库一致性 SQLite 快照流式下载（backup API，不阻塞采集写入） |
| `GET /api/sync/{db}/delta?表名=水位&...` | 单读事务一致性增量切片，按表策略返回行集与切片 version |

表策略语义：`full` 忽略水位返回全表（客户端整表替换）；`append` 返回水位之后的新行（客户端按 PK upsert）；`window` 返回日期不早于「水位 − 服务端重叠天数」的行，并补全水位之后新上市标的的全部历史。重叠天数由服务端声明，客户端无需感知。

manifest 的 `columns` 由 `PRAGMA table_info` 现算；客户端发现本地副本结构与握手不一致时应回退 snapshot 重新同步。version 在库内任何数据变更后改变，无变更时保持稳定。库文件缺失返回 503，未注册逻辑名返回 404，未知表名/非法水位返回 422。

```bash
# 发现可同步库
curl http://127.0.0.1:8787/api/sync/dbs

# 握手清单
curl http://127.0.0.1:8787/api/sync/market/manifest

# 增量切片（daily_bars 本地水位为 2026-12-15）
curl "http://127.0.0.1:8787/api/sync/market/delta?daily_bars=2026-12-15"

# 全量快照
curl -o market.db http://127.0.0.1:8787/api/sync/market/snapshot
```

同步端点与管理页面一样不提供登录鉴权，远程访问请通过 SSH 隧道或防火墙限制来源。

## 运行账本

- `job_run`：每次计划触发一条记录，`trigger_kind` 为 `schedule` / `catchup` / `retry` / `manual`，`status` 为 `pending` / `running` / `success` / `failed` / `lost` / `interrupted` / `cancelled`。
- `job_state`：每个任务的触发水位，用于启动补账。
- 同一 `job_id + scheduled_at` 只入账一次；终态记录保留 90 天，启动时清理。
- 人工重试失败记录时，`attempt` 会回写到 `max_attempts - 1`，只额外授予一次尝试机会。

## 数据库备份

自动备份由 `db_backup` 任务完成，每月 1 日写入 `backup/<源库名>_YYYYMMDD.db`。

需要临时把远程业务库拉到本地时，用 `deploy/backup_remote_db.ps1`：

```powershell
cd "d:\Git仓库\leek\various-data"
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\backup_remote_db.ps1

# 指定地址、用户与端口
.\deploy\backup_remote_db.ps1 -HostName 192.168.1.10 -User android -Port 2222
```

执行流程：服务端用 SQLite 备份 API 生成一致性快照 → `PRAGMA quick_check` → gzip → `psftp` 单会话断点续传下载 → 本地 SHA256 与服务端比对 → 清理远程临时文件。输出为 `backup/various_data-remote-<时间戳>.db.gz`，校验通过前不会写入该目录。

可用参数：`-RemoteDir`、`-RemoteDb`、`-LocalDir`、`-KeepRemoteSnapshot`。脚本只读远程业务库，不修改、不删除数据库文件。

## 打包与部署

本地生成部署包（默认先构建前端，再打包）：

```bash
python deploy/build_zip.py

# 前端没有改动时跳过多余构建
python deploy/build_zip.py --skip-frontend
```

包内包含前端构建产物 `src/frontEnd/dist`，不包含前端源码，服务器上无需 Node。

服务器上安装：

```bash
sudo unzip various-data-scheduler-*.zip -d /srv
cd /srv/various-data-scheduler
sudo bash deploy/install.sh install
```

`/srv` 归 root 所有，所以解压需要 sudo；代码文件归 root，服务仍以 sudo 发起者身份运行，`data/log/backup` 的归属由安装脚本设置。

Windows 本地一键部署：修改 [deploy_remote.ps1](deploy/deploy_remote.ps1) 顶部 `$Config` 中的地址、用户、端口与安装目录（`Password` 保持为空），然后运行

```powershell
cd "d:\Git仓库\leek\various-data"
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\deploy_remote.ps1
```

运行后会提示输入 SSH 密码（不回显），随后自动完成构建前端、打包、上传、解压与安装。要点：

- 密码模式依赖 PuTTY 的 `plink` / `pscp`，密码不会写入脚本或磁盘
- 首次连接会自动接受主机指纹
- 登录用户没有免密 sudo 时，会在安装阶段提示输入 sudo 密码
- 每次都会执行 `install`，进程模式下先停旧进程再启动，等价于一次重启

`install` 会依次完成：`uv sync --frozen --no-dev`、创建运行目录、生成 `config.local.yaml`、写入 `/etc/default/various-data-scheduler`、注册 systemd 并开机自启。

```bash
sudo bash deploy/install.sh start|stop|restart|status
sudo bash deploy/install.sh logs 200
sudo bash deploy/install.sh logs -f
sudo bash deploy/install.sh upgrade    # 重新上传代码后同步依赖并重启
sudo bash deploy/install.sh uninstall  # 保留 data/log/backup
```

升级时先覆盖解压再执行 `upgrade`：

```bash
sudo unzip -o various-data-scheduler-*.zip -d /srv
cd /srv/various-data-scheduler && sudo bash deploy/install.sh upgrade
```

部署参数（`/etc/default/various-data-scheduler`）：

| 变量 | 说明 | 默认 |
| --- | --- | --- |
| `VD_MODE` | 运行模式 | `pro` |

管理服务（含同步 API）无条件随进程启动，监听地址与端口由 `config.local.yaml` 的 `admin` 段配置；安装脚本会在生成/升级时补齐该段（`host: 0.0.0.0`、`port: 8787`）。页面与同步接口均无鉴权，请用防火墙限制来源 IP。

### 无 systemd 环境

容器、chroot、Linux Deploy 等环境里 `systemctl` 不可用，安装脚本会自动检测并切到进程模式（`nohup` + `log/scheduler.pid`），命令保持不变：

```bash
sudo bash deploy/install.sh install
sudo bash deploy/install.sh start|stop|restart|status
sudo bash deploy/install.sh logs 200
```

进程模式下 `stop/restart` 发送 SIGTERM，调度器会先停调度器、再停消费者与管理服务。`logs` 读取 `log/scheduler.log`。

也可以强制指定模式：

```bash
SERVICE_MODE=process sudo bash deploy/install.sh install
```

进程模式安装时会自动注册开机自启：写入 `/etc/init.d/various-data-scheduler`，并执行 `update-rc.d defaults`（或 `chkconfig --add`），同时在 `/etc/rc.local` 的 `exit 0` 之前追加启动命令（重复执行不会重复写入）。

容器/Android 侧仍需满足以下条件才能保证重启后自动拉起：

- Linux Deploy：启用 Autostart；Init 类型为 `sysv` 时会执行 `/etc/init.d`，为 `run-parts` 时需把运行路径指向 `/etc/rc.local` 或 `/etc/init.d`（改用 `systemd` 类型则无需额外配置）
- Android 侧把 Linux Deploy 加入电池优化白名单，避免后台被系统清理

`uninstall` 在进程模式下会同时移除 init 脚本、rc*.d 启动链接与 `/etc/rc.local` 中的启动行。
