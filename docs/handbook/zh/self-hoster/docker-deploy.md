# Docker 部署

本指南介绍如何使用独立容器或 Docker Compose 运行 JavDB AutoSpider。

## 前置要求

- Docker 20.10+
- Docker Compose v2（用于 Compose 方式）
- 已配置的 `config.py`（参见[配置参考](configuration.md)）

## 使用 Docker Compose 快速开始（推荐）

> **仅适用于全新部署。** 本快速开始仅适用于尚无 `javdb-spider` 容器的主机。已有部署必须先完成
> 下文的[迁移与切换](#从修复前默认容器迁移-reports-与-logs)，然后才能执行任何 Compose 命令；
> 否则 Compose 可能基于空的 `.docker-runtime/reports` 重建容器，丢失仅存在于其可写层中的报告。

```bash
# 克隆仓库
git clone https://github.com/TongWu/JAVDB_AutoSpider_CICD.git
cd JAVDB_AutoSpider_CICD

# 准备配置
cp config.py.example config.py
cp docker/.env.example .env
# 编辑 config.py 填入你的设置（proxy、qBittorrent 等）

# Linux 宿主机：cron 任务由非 root 的 spider 用户（UID/GID 10001）运行。
# 先以调用者身份创建被忽略的运行时父目录，再创建私有的 spider 所有叶目录；
# 不要绑定挂载受跟踪的 reports/ 树，也不要使用 chmod 777。
# 该辅助脚本以 root 身份直接执行，普通操作者则通过 sudo 执行。
./docker/prepare-runtime-directories.sh

# 构建并启动
docker-compose -f docker/docker-compose.yml build
docker-compose -f docker/docker-compose.yml up -d
```

或使用自动构建脚本：

```bash
./docker/docker-build.sh
```

脚本在准备目录前检查 `javdb-spider`，包括已停止的容器。只有成功查询确认没有旧容器，
或现有容器的 `/app/reports` 与 `/app/logs` **同时**精确绑定当前仓库的
`.docker-runtime/reports` 和 `.docker-runtime/logs`、可写且没有遮蔽内容的嵌套挂载时，
才允许继续。旧布局、部分迁移布局或无法检查的布局都会在 Compose 重建前停止，
即使目标目录已有副本也不例外。脚本在 `up -d` 前立即复查；拒绝启动时会打印受此检查
保护的构建命令，供稍后使用。检查本身不会停止或复制源容器。旧布局会显示以下精确命令：

```bash
./docker/prepare-runtime-directories.sh && ./docker/migrate-container-reports.sh javdb-spider
```

检查、迁移和切换期间必须保持独占访问，禁止其他进程并发替换容器或挂载。
迁移辅助脚本也会拒绝与目标运行时树重叠的源挂载，即使新绑定为空；运行时父目录是符号链接时也会拒绝。对于部分迁移的布局，
请保留两边数据并手动处理布局，不要绕过拒绝检查或清空正在使用的绑定目录。
旧布局迁移成功后，构建脚本仍会拒绝旧容器，因为副本存在不能证明它仍是最新快照；
请在源停止写入时按照下文执行手动切换。直接执行 Compose 不会运行此检查。

升级检查通过后，脚本以调用者身份、模式 `0700` 创建或修复未挂载的 `.docker-runtime` 父目录，再通过
特权路径用 `install -d -o 10001 -g 10001 -m 0700` 创建缺失的 spider 所有叶目录（root
直接执行，普通操作者使用 `sudo`）。这使普通操作者可以创建同一文件系统上的迁移暂存目录，
而不会放宽叶目录的所有权或权限；脚本仍会在调用 Docker Compose 前强制执行相同的 UID/GID
`10001` 所有权检查。
由于 `install -d` 会跟随符号链接并修改链接目标的属主与模式，构建脚本和 `prepare-runtime-directories.sh`
会先拒绝属于符号链接或非目录的 `.docker-runtime`、`logs` 或 `reports` 路径。
它会对每个运行时目录执行一次特权遍历，检查其下的每个现有条目（包括符号链接、FIFO 及其他不受支持类型），
因此操作者无法搜索私有 `0700` 运行时树时也不会隐藏后代项。同一次遍历读取元数据和不依赖宿主机
语言的数值文件类型，因此不会为每个条目重新调用 `sudo`。文件需要所有者读位和写位，目录则同时需要所有者读位、写位及执行/搜索位。若遍历失败
或任一运行时树未通过门禁，脚本会在构建或启动前停止，并输出以下用于新运行时根目录的精确
修复命令：

```bash
sudo install -d -o "$(id -u)" -g "$(id -g)" -m 0700 .docker-runtime
sudo install -d -o 10001 -g 10001 -m 0700 .docker-runtime/logs .docker-runtime/reports
```

若现有 `.docker-runtime` 树中的后代项权限不正确，请保留其内容并执行：

```bash
sudo chown -R 10001:10001 .docker-runtime/logs .docker-runtime/reports
sudo find .docker-runtime/logs .docker-runtime/reports -type d -exec chmod 0700 {} +
sudo find .docker-runtime/logs .docker-runtime/reports -type f -exec chmod 0600 {} +
```

以没有 `sudo` 的 root 身份运行时，请从上述手动修复命令中省略 `sudo`。
构建脚本会自动准备缺失的根目录，不修改现有数据。

### 迁移现有 reports 绑定挂载

对于使用旧版 `reports/` 与 `logs/` 绑定挂载的现有容器，请将其名称传给下述同一辅助脚本
（例如 fullstack 的 `javdb-api`）。`docker cp` 可以读取挂载路径与容器可写层。
这会保留用于重建 API 任务历史的旧 `logs/jobs/*.log`。任何容器或宿主进程正在写入时，
都不要复制宿主机 SQLite/WAL 目录树。

### 从修复前默认容器迁移 reports 与 logs

精确的修复前默认 `javdb-spider` 容器没有 reports 绑定挂载，因此其 `/app/reports`
位于可写容器层。在重建前采用修复后的 Compose 文件，必须先把 reports 与 logs 复制到
**新建或为空**的 `.docker-runtime/reports` 与 `.docker-runtime/logs` 目标。
从仓库根目录执行，并确保独占访问：停止其他写入者，禁用可能在迁移期间重启源容器的外部自动化。
辅助脚本拒绝缺失的源容器、挂载检查失败、非空目标，以及与目标运行时树重叠的源挂载：

```bash
./docker/migrate-container-reports.sh javdb-spider
```

辅助脚本检查运行状态，停止正在运行的源（60 秒优雅停止超时），每次复制前确认其已停止，
并在目标文件系统暂存两棵目录树。它拒绝特殊文件与符号链接，递归设置 UID/GID `10001`、
目录模式 `0700` 和常规文件模式 `0600`，再将完整副本重命名到位。原先运行的源会恢复运行；
原先停止的源保持停止。源数据不会被删除，源容器不会被重建。

- 与准备脚本一样，它会先以调用者身份创建或修复未挂载的 `.docker-runtime` 父目录（模式
  `0700`），因此此前由 `sudo install` 或 Docker 创建的 root 所有父目录不会阻止暂存。
- 从未运行过任务的修复前源容器没有 `/app/reports`。仅当 Docker 报告该路径不存在时，
  辅助脚本会发布空的 reports 树；缺失 `/app/logs` 或任何其他复制失败仍会中止迁移。

复制、验证、权限修复或发布失败时，辅助脚本会清理本次部分副本并尝试恢复源。
若重启失败，会返回非零并输出 `docker start <container>` 恢复命令；已发布的完整副本保留。
SIGINT/SIGTERM 也会触发清理；断电或 SIGKILL 后必须手动检查源状态与临时目录。

请在重建 `javdb-spider` 前成功运行，然后立即切换，期间不要再向旧源写入。
维护窗口中可先停止源再调用辅助脚本，使其在整个切换过程中保持停止。如果恢复的源再次写入，
请停止它、另存目标副本，再向空目标重新迁移。不要覆盖非空运行时树。
root 直接执行特权命令，普通操作者需要 `sudo`。D1 仍是权威数据源，本迁移不会读写 D1。

在仓库根目录下，默认容器的完整维护窗口升级步骤如下：

```bash
docker stop javdb-spider
./docker/prepare-runtime-directories.sh
./docker/migrate-container-reports.sh javdb-spider
# 切换：保留旧容器作为无法自动重启的回滚副本。
docker update --restart=no javdb-spider
docker rename javdb-spider javdb-spider-pre-migration
./docker/docker-build.sh   # 回答 y 以启动新容器
```

不再有名为 `javdb-spider` 的容器后，构建脚本的升级门禁即可通过。仅在新容器已读写其报告后，
才用 `docker rm javdb-spider-pre-migration` 删除改名后的副本。全栈部署的 `javdb-api`
按相同步骤使用该名称，然后用 `docker compose -f docker/docker-compose.fullstack.yml up -d --build` 启动。

### 一次性持久化与迁移烟测

Docker 可用时，从仓库根目录运行：

```bash
python3 docker/smoke-reports-persistence.py
# 复用已构建的 Dockerfile.api 镜像：
python3 docker/smoke-reports-persistence.py --image javdb-api:local
```

烟测默认构建 `Dockerfile.api`，规范化两个已发布 Compose 挂载（并确认两个运行时绑定都不会让
Compose 创建缺失的宿主机路径），验证镜像的非 root UID/GID，
写入三个 SQLite 数据库、DailyReport/AdHoc CSV 和任务日志，删除并重建临时容器，再读写同一数据。
它还分别迁移带活动 WAL 文件与旧 logs 绑定挂载的运行中、已停止源，检查 `PRAGMA integrity_check`，
确认原先源状态以及保留的源任务日志。它仅使用临时路径和唯一命名容器；宿主机所有权操作需要
root 或 `sudo`。守护进程缺失或任一探测失败都会返回非零。探测失败后若清理也失败，烟测会打印
需检查的资源前缀，并仍报告原始失败。不要仅凭静态测试声称运行时持久化已验证。

## 独立 Docker 运行

```bash
docker run -d \
  --name javdb-spider \
  --restart unless-stopped \
  -v $(pwd)/config.py:/app/config.py:ro \
  -v $(pwd)/.docker-runtime/logs:/app/logs \
  -v $(pwd)/.docker-runtime/reports:/app/reports \
  --env-file .env \
  ghcr.io/YOUR_USERNAME/javdb-autospider:latest
```

Docker 镜像使用多阶段构建：Rust 构建阶段编译 `javdb_rust_core` 扩展，运行时阶段仅包含编译后的 wheel。

## 卷挂载

| 挂载路径 | 用途 | 模式 |
|-------|---------|------|
| `config.py:/app/config.py` | 主配置文件 | 只读 |
| `.docker-runtime/logs:/app/logs` | 日志文件 | 读写 |
| `.docker-runtime/reports:/app/reports` | SQLite 镜像、报告 CSV 与运行产物 | 读写 |

两个已发布的 Compose 文件都以长格式声明 logs 与 reports 绑定挂载，并设置
`create_host_path: false`。源目录缺失时 Compose 会直接失败，而不是创建 UID/GID `10001`
无法写入的 root 所有目录，因此请先运行 `./docker/prepare-runtime-directories.sh`。

单个 `/app/reports` 挂载覆盖 `history.db`、`reports.db`、
`operations.db`、`DailyReport/` 与 `AdHoc/`；必须使用精确的
`.docker-runtime/reports:/app/reports` 宿主机绑定挂载，不能使用命名卷或挂载
`/app` 之类的祖先目录，因为祖先绑定挂载会遮蔽镜像中的应用程序。cron 守护进程以
root 启动，但每个定时任务均以非 root 的 `spider` 用户（UID/GID `10001`）执行。
在 Linux 上，请使用上面的被忽略 `.docker-runtime` 根目录，切勿将其设为全局可写。
仅限直接执行 Docker Compose 时可使用仅 ACL 的访问配置。受支持的
`./docker/docker-build.sh` 路径不会检查 ACL，并要求每个现有运行时文件/目录均归
UID/GID `10001` 所有：文件需有所有者读位及写位，目录需有所有者读位、写位及执行/搜索位。
Docker Desktop 宿主机对所有权的映射可能不同；在依赖新的挂载前，请在镜像构建后
以 `spider` 身份验证一次写入。

fullstack API Compose 服务使用 `Dockerfile.api`，并显式以 UID/GID `10001` 运行，因此
由 API 启动的任务会与 cron 部署使用相同的共享运行时树所有者。

## 环境变量

设置 `TZ` 以匹配你的时区（默认：`Asia/Shanghai`）。存储和写入模式相关变量同样适用 —— 完整列表请参见[配置参考](configuration.md)。

## 容器管理

### 基础命令

```bash
# 查看容器日志
docker logs -f javdb-spider

# 查看 cron 日志
docker exec javdb-spider tail -f /var/log/cron.log

# 以与 cron 任务相同的非 root 用户手动运行爬虫
docker exec -u spider javdb-spider python3 -m apps.cli.spider --use-proxy

# 以与 cron 任务相同的非 root 用户手动运行流水线
docker exec -u spider javdb-spider python3 -m apps.cli.pipeline

# 以任务用户在容器内执行命令
docker exec -it -u spider javdb-spider bash

# 停止 / 启动 / 重启
docker stop javdb-spider
docker start javdb-spider
docker restart javdb-spider
```

### Docker Compose 命令

镜像或配置变化时，`up -d` 会重建 `javdb-spider`。升级修复前部署时，请先完成
[迁移与切换](#从修复前默认容器迁移-reports-与-logs)，再执行以下第一条命令。

```bash
docker-compose -f docker/docker-compose.yml up -d       # 启动
docker-compose -f docker/docker-compose.yml down         # 停止
docker-compose -f docker/docker-compose.yml logs -f      # 日志
docker-compose -f docker/docker-compose.yml restart      # 重启

# 重新构建（代码或 Dockerfile 变更后）
docker-compose -f docker/docker-compose.yml build --no-cache
docker-compose -f docker/docker-compose.yml up -d
```

## 定时任务调度

编辑 `.env` 文件以配置定时任务：

```bash
# 爬虫每天凌晨 3:00 运行（容器时区）
CRON_SPIDER=0 3 * * *
SPIDER_COMMAND=cd /app && /usr/local/bin/python -m apps.cli.spider --use-proxy >> /var/log/cron.log 2>&1

# 流水线每天凌晨 4:00 运行
CRON_PIPELINE=0 4 * * *
PIPELINE_COMMAND=cd /app && /usr/local/bin/python -m apps.cli.pipeline >> /var/log/cron.log 2>&1
```

修改 `.env` 后，重启容器：

```bash
docker-compose -f docker/docker-compose.yml restart
```

更多调度示例和参数参考请参见 `docker/.env.example`。

## 健康检查

Compose 文件包含健康检查，用于验证 cron 守护进程是否正在运行：

```yaml
healthcheck:
  test: ["CMD", "pgrep", "cron"]
  interval: 30s
  timeout: 10s
  retries: 3
  start_period: 10s
```

## 故障排查

**容器立即退出：**
- 检查 `docker logs javdb-spider` 中的错误信息
- 确认 `config.py` 已正确挂载且语法有效

**定时任务未运行：**
- 检查 `docker exec javdb-spider tail -f /var/log/cron.log`
- 确认 `.env` 中的 cron 表达式有效
- 确保容器时区与预期一致（`TZ` 变量）

**挂载卷权限错误：**
- 确保宿主机目录存在且可写
- 在 Linux 上，检查宿主机与容器之间的 UID/GID 是否匹配
