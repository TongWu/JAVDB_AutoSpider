# BFR-046：Docker 未持久化规范 reports 路径

**状态：** Fixed — 已更新部署配置与文档；一次性 Docker 烟测已使用替代镜像通过，尚未使用 `Dockerfile.api` 构建的镜像验证
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B10
**影响位置：** [docker/docker-compose.yml:23](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/docker/docker-compose.yml#L23)
**跟踪 Issue：** [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292)
**英文版本：** [English](BFR-046-docker-reports-persistence.md)

## 症状

默认 Compose 部署挂载的是已退役的 `/app/Ad Hoc` 与 `/app/Daily Report`，而所有已配置的本地数据库和报告产物均写入 `/app/reports`。重建该容器可能丢失写在可丢弃容器层中的本地产物；这从不意味着会删除 D1 权威数据。

## 根因

报告输出迁移到单一 `reports/` 根目录后，Compose 文件、独立 `docker run` 示例、安装脚本和 Docker 手册没有同步更新。Compose 缺少 `/app/reports`，镜像反而创建了已退役目录。cron 有意以非 root 的 `spider`（UID/GID 10001）启动任务，因此宿主机绑定挂载还必须预先具备最小权限的所有权或 ACL；镜像层的 `chown` 无法改变宿主机绑定挂载。

## 修复

自动升级审查（PR 评论 4067544383）发现：在 `up -d` 前创建空运行时绑定目录，
可能删除旧容器内唯一的 reports 副本。修复通过包含已停止容器的成功查询及
reports/logs 精确可写绑定检查，才能允许重建。新安装和已使用两个新绑定的容器
可以继续；旧布局或状态不明时停止并打印迁移命令，不改变源容器运行状态。
即使目标已有副本也必须拒绝，因为副本存在不证明它仍是最新快照。迁移工具
在停止或复制前拒绝源挂载与目标目录重叠的情况，包括空的新绑定；运行时父目录是符号链接时也会拒绝。

当前提交审查发现两项不安全假设：GNU `stat %F` 会本地化，复制正在写入的 SQLite/WAL
目录树也不能产生一致快照。修复采用特权数值文件类型位，并通过按 UID 选择的特权 install
路径准备缺失的运行时根目录。迁移必须检查源容器运行状态，停止后再复制 reports 与 logs
（包括 API 任务历史），验证并修复暂存的常规文件和目录，仅发布完整副本，然后恢复先前运行
状态。失败时清理本次部分副本并尝试恢复；恢复失败必须返回非零并提供明确恢复命令。
原先停止的容器保持停止，不删除源数据。迁移期间操作者必须阻止其他写入者或容器重启；
切换部署前不得让旧容器再次写入，否则应丢弃目标副本并重新迁移。

提供的 Compose 文件和独立命令现在将被忽略、专用于运行时的
`.docker-runtime/reports` 宿主机根目录绑定挂载到精确容器目标
`/app/reports`；不再把受 Git 跟踪的仓库 `reports/` 树当作运行时状态。
因此，即使新克隆包含归克隆用户所有的历史报告和 SQLite 文件，默认部署仍是安全的。
双语手册记录了两种旧布局：宿主机绑定挂载和修复前默认 `javdb-spider` 容器的可写层。
同一辅助脚本可从两种布局导出 reports 与 logs，拒绝缺失的源容器或非空目标，保留源数据，
并在源停止期间准备运行时副本。操作者会在重建前运行
`./docker/migrate-container-reports.sh javdb-spider`。

修复前镜像从未创建 `/app/reports`，因此从未运行过任务的旧源容器只有 `/app/logs`（PR 评论
4067681849）。辅助脚本仅把 Docker 对该路径的“不存在”响应视为空的 reports 树；缺失
`/app/logs` 及其他任何复制错误仍会中止迁移，因此错误的容器名称也不会产生看似“成功”的空迁移。

两条受支持的准备路径都会先以调用者身份创建或修复未挂载的 `.docker-runtime` 父目录，模式为
`0700`；如果此前父目录由 root 所有，则使用相同的特权选择机制修复它。这样父目录仍是私有的，
但普通调用者能够创建同一文件系统上的 `.migration.*` 暂存目录。`logs` 和 `reports` 叶目录仍
分别由 UID/GID `10001` 所有，模式为 `0700`；修复父目录不会放宽叶目录的所有权或权限。
迁移辅助脚本在执行非特权目标检查和 `mktemp` 暂存前也会进行相同的父目录修复（PR 评论
4067362064），因此在直接用 `sudo install` 创建叶目录或由 Docker 创建绑定源之后单独运行它，
也不会再失败。

受支持的 `docker-build.sh` 路径会创建空运行时根目录，并以特权遍历、传播任何遍历失败后
才允许 Compose 构建/启动。它要求 `.docker-runtime/logs` 与 `.docker-runtime/reports` 下
每个现有条目均归 UID/GID 10001 所有。文件必须有所有者读位和写位（`0600`），目录必须同时有
所有者读位、写位和执行/搜索位（`0700`），并会在特权元数据/类型检查后拒绝符号链接、FIFO
及其他不受支持类型；这消除了只检查顶层、遍历、目录模式 `0300` 以及 SQLite 文件模式 `0200`
的假通过。其展示的手动命令会以 `spider` 身份运行 `python3`。fullstack API 使用
`Dockerfile.api` 与显式 UID/GID `10001`，因此其 API 启动的子进程使用相同的运行时树所有者。
`tests/unit/test_docker_reports_persistence_contract.py` 会清点全部已发布的
`*compose*.yml` 和 `*compose*.yaml`，要求每个声明的工作负载服务各自拥有可写且**精确**的
`../.docker-runtime/reports:/app/reports` 宿主机 bind 挂载，并拒绝命名卷、替代源路径、只读
挂载、非持久化的 `tmpfs`、挂载到错误服务以及祖先 `/app` 挂载。它还会从 `config.py.example`
读取五个数据库/报告默认路径，并要求它们都解析到该 `/app/reports` 绑定挂载之下。

一体化 API 的两个运行时绑定挂载现在使用 Compose 的
`create_host_path: false`，并由 `./docker/prepare-runtime-directories.sh`
在 `up` 前以 UID/GID `10001` 创建两个被忽略的宿主机源目录；这避免了全新、按文档执行的
启动通过短格式 bind 挂载创建 root 所有的路径。准备和迁移辅助脚本均按 UID 选择特权方式：
root 直接执行、不依赖 `sudo`，非 root 操作者才使用 `sudo`。默认 Compose 快速开始调用该准备
脚本，而不是直接执行 `sudo install` 命令（PR 评论 4067681852），因此没有 `sudo` 的 root 宿主机
也能按步骤完成。运行时验证也会以与遍历相同的
特权读取后代元数据和类型，因此有效的私有 `0750` 目录树不会仅因调用者不能搜索而被拒绝。

根 `.dockerignore` 明确排除 `/.docker-runtime/`。因此，每个以仓库根目录为构建上下文的已发布
Compose 构建都会在向构建器发送上下文之前排除运行时 SQLite 镜像、报告和日志。

2026-09-26 的 PR #313 审查轮次补齐了六处剩余缺口：

- `docker-build.sh` 过去会为每个运行时条目执行特权 `stat`（GNU `stat` 下为两次），因此在
  `Defaults timestamp_timeout=0` 时可能每个文件都要求重新认证，大型目录树也很慢。现在它只检测一次
  `stat` 类型，然后对每个运行时目录执行一次特权 `find ... -exec sh -c ... stat {} +` 遍历，读取所有
  条目的元数据。条目名称始终保存在以 NUL 分隔的记录中，遍历失败仍会让脚本在 Compose 前停止。
- 一次性烟测的清理不再覆盖正在传播的烟测失败。它会打印资源前缀警告并重新抛出原始错误；
  仅在烟测本身通过时才抛出自身的清理错误。
- 双语 Docker 快速开始、一体化部署指南和开发者烟测清单已标注为仅适用于全新部署：已有部署必须先完成
  迁移与切换，然后才能执行任何 Compose 命令。
- 默认 Compose 文件的 `logs` 与 `reports` 绑定挂载现在与一体化文件一样使用带
  `create_host_path: false` 的长格式，源目录缺失时会失败，而不会被创建为 root 所有。契约测试固定了
  这两个绑定挂载。烟测会先确认当前 Compose 版本如何报告该标志，因为 compose-go v2.10.0 之前的版本
  省略 `false`，之后的版本省略默认值 `true`。这些烟测变更尚未在 Docker 守护进程上运行。
- 升级门禁与部署指南此前没有给出迁移成功后的切换步骤：门禁会继续拒绝仍使用原名的源容器，且只提示
  运行迁移辅助脚本，而该脚本随后会因目标非空而拒绝执行。两者现在都给出维护窗口序列：停止源容器、
  迁移、关闭其重启策略、将其改名为 `javdb-spider-pre-migration` 作为回滚副本，然后重新运行
  `docker-build.sh`。
- `prepare-runtime-directories.sh` 与 `docker-build.sh` 过去在检查路径之前就执行特权 `install -d`。
  `install -d` 会跟随符号链接，因此链接形式的 `.docker-runtime`（即使在 `.gitignore` 中，Git 仍可跟踪它）
  或链接形式的叶目录会让 root 修改链接目标（例如 `/etc`）的属主与模式。现在两者都会先拒绝属于符号链接
  或非目录的运行时路径，并先检查父目录再检查其条目；迁移辅助脚本此前已会拒绝这类路径。

## 副作用

该挂载会在容器重建时保存本地 SQLite 镜像和运行产物；不会将 SQLite 提升为高于仍保持
权威地位的 D1。自动脚本会有意拒绝未准备好或无法遍历的运行时树，而不是仅发出警告后继续。仅限直接执行 Docker Compose 时可使用仅 ACL 的访问配置：`docker-build.sh` 不检查有效 ACL，
因此其受支持路径要求满足文档中的数值 UID/GID 与所有者模式门禁。Docker Desktop 的
所有权映射仍需要本地写入检查。

## 后续工作

- [x] 在两个提供的 Compose 部署中持久化规范 `/app/reports` 根目录。
- [x] 对齐独立命令、安装脚本、Dockerfile 与双语手册文档。
- [x] 记录专用运行时绑定挂载的非 root `spider` 安全所有权、特权遍历、两条先复制迁移路径，以及仅直接 Compose 可用的 ACL 边界。
- [x] 添加按工作负载服务限定的可写且持久化 Compose 部署契约回归，以及祖先挂载、遍历失败、目录搜索位和现有运行时后代文件/目录的自动部署门禁回归。
- [x] 在 `up` 前准备全新一体化绑定挂载源目录、阻止 Compose 以 root 创建它们、以遍历特权读取后代元数据/类型，并支持迁移时没有 `sudo` 的 root 宿主机。
- [x] 要求目录具备所有者 `0700` 权限、拒绝所有不受支持的运行时条目类型、记录最小权限的后代 chmod 修复命令，并将 Compose 契约固定到已发布的宿主机绑定源与目标。
- [x] 用数值模式位替代本地化类型字符串，以精确 install UID/GID/模式准备缺失根目录，停止并恢复迁移源，保留任务日志，并清理失败副本。
- [x] 在准备私有 spider 所有的叶目录前为调用者修复未挂载运行时父目录，并从每个已发布的根 Docker 构建上下文排除 `/.docker-runtime/`。
- [x] 修正双语 fullstack 部署与开发者烟测步骤，新增 `docker/smoke-reports-persistence.py`，可重复验证镜像/UID、持久化、WAL 一致性和源状态。
- [x] 在构建前及 up 前立即拒绝自动重建旧布局或状态不明的容器；包括已停止容器，检查两个精确新绑定，并拒绝自拷贝迁移。
- [x] 在迁移辅助脚本中同样修复运行时父目录，并将缺少 `/app/reports` 的旧源容器迁移为空 reports 树，同时保持缺失 logs 及其他复制失败为致命错误。
- [x] 在默认 Compose 快速开始中调用免 sudo 的准备脚本，固定每个文档化首次启动都先准备再执行 `up`，并对齐双语烟测清单的步骤顺序。
- [x] 2026-09-24，`docker/smoke-reports-persistence.py --image <stand-in>` 在真实 Docker 29.3.1 守护进程（root 操作者、cgroup v1）上通过：Compose 规范化、UID/GID `10001` 写入/删除/重建/读取，以及运行中/已停止源的 WAL 迁移。替代镜像为 `python:3.11-slim`，并使用与 `Dockerfile.api` 相同的 `useradd -m -u 10001` 用户、`/app/logs`、`/app/reports` 与 `USER spider`。另有一个没有 `/app/reports` 的运行中修复前布局源容器，也被迁移为空 reports 树及其 logs。
- [ ] 使用由 `docker/Dockerfile.api` 构建的镜像，并以非 root 的 `sudo` 操作者重复该烟测。验证主机无法构建该镜像：其 apt 与 rustup 步骤需要该主机代理无法提供的网络访问。
- [x] 每个运行时目录只执行一次特权遍历来读取元数据，不再逐条执行 `sudo stat`（PR #313 审查 [discussion_r4109801671](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801671)）。
- [x] 防止烟测清理失败覆盖正在传播的烟测错误（[discussion_r4109801673](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801673)）。
- [x] 将双语 Docker 快速开始、一体化部署指南与烟测清单标注为仅适用于全新部署，直到迁移与切换完成（[discussion_r4109801675](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801675)）。
- [x] 禁止默认 Compose 文件创建缺失的运行时绑定源，并在契约测试与烟测中验证两个绑定挂载（[discussion_r4109801680](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109801680)）。
- [x] 在升级门禁与双语指南中给出容器迁移成功后可执行的切换步骤（[discussion_r4109957966](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109957966)）。
- [x] 在任何特权 `install -d` 之前拒绝属于符号链接或非目录的运行时路径（[discussion_r4109987477](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313#discussion_r4109987477)）。
- [x] 修复 PR：[#313](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/313)。
