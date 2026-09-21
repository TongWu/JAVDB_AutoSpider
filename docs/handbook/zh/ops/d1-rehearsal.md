# 一次性 D1 备份恢复演练

本手动流程检查三份 D1 SQL 备份能否恢复到新建的隔离 D1 数据库，不提升目标，也不恢复到已有数据库。D1 始终是权威源，流程不读取 SQLite 镜像。参见 [ADR-062](../../../design/ADR-062-D1-Backup-Restore-Rehearsal/ADR-062-d1-backup-restore-rehearsal.zh.md)。

## 前提与权限

1. 完成独立评审，并先运行合成测试：

   ```sh
   python3 -m pytest tests/unit/test_d1_rehearsal.py -q
   python3 -m apps.cli.db.rehearsal --help
   ```

2. 为一次性数据配置专用 Cloudflare 账户，必须不同于源账户及所有生产账户。不得部署应用、binding 或定时写入器；演练期间只有演练操作员可以写入。
3. 在操作员拥有的策略文件中列出**全部**生产账户 ID 和数据库 UUID，确认三个源身份。清单遗漏会使安全保证失效，CLI 无法发现遗漏的生产账户。保护策略、备份 bundle 和 manifest，避免其他用户修改。
4. 从密钥管理器取得两个不同的凭据。`D1_CAPTURE_TOKEN` 仅具有源账户读取/导出权限；`D1_REHEARSAL_TOKEN` 仅具有专用账户的 D1 创建/读取/导入/删除权限。独立核对供应商 IAM 授权，目标令牌绝不能访问生产。不要将令牌值放进命令、策略、Git 或报告。建议在不同 shell 进程中仅注入当前需要的令牌；捕获或确认 apply 时，两个变量同时存在且相等会被拒绝；预览不检查凭据。不使用默认 `CLOUDFLARE_API_TOKEN`、config.py 或 Wrangler 登录。
5. 捕获或确认 apply 需要安装操作员审查过的 Wrangler 4 可执行程序，通过 `wrangler` 或 `--wrangler /absolute/path/to/wrangler` 指定。CLI 不安装或更新 Wrangler。API 使用显式账户 URL；Wrangler 使用生成配置、隔离的 home/cwd 和显式令牌。
6. 在 Git 外的加密本地卷存放制品。捕获/apply 的输出目录必须尚不存在且父目录已经存在；本地预览不创建目录；CLI 以 0700 创建目录、0600 创建文件。绝不将 SQL 或 manifest 上传到公共 CI 制品。

策略示例（`/secure/d1/policy.json`；用核验过的清单替换全部身份）：

```json
{
  "version": 1,
  "production_inventory_complete": true,
  "production_accounts": ["aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"],
  "production_database_ids": [
    "00000000-0000-0000-0000-000000000001",
    "00000000-0000-0000-0000-000000000002",
    "00000000-0000-0000-0000-000000000003"
  ],
  "source_account_id": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "sources": {
    "history": "00000000-0000-0000-0000-000000000001",
    "reports": "00000000-0000-0000-0000-000000000002",
    "operations": "00000000-0000-0000-0000-000000000003"
  },
  "rehearsal_account_id": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
}
```

源可以是已经隔离的 D1 副本。源 UUID 即使不在生产清单中，也不能作为恢复目标。策略版本 1 要求三个不同源库位于同一账户。不提供覆盖目标 UUID 的选项。

## 支持的备份边界

Bundle 包含 `bundle.json` 和固定命名的 `history.sql`、`reports.sql`、`operations.sql`。输入是完整 UTF-8 [Wrangler 远端 SQL 导出](https://developers.cloudflare.com/d1/best-practices/import-export-data/)，支持普通表和索引。不支持的 SQL 直接拒绝：虚拟表、视图、触发器、显式事务、ATTACH/DETACH、扩展/函数执行和除 `defer_foreign_keys` 外的 pragma。需要表达式函数的 SQL 不在首版边界内。禁止为绕过限制修改生产结构。不支持原始 SQLite 文件、镜像 dump、Time Travel 恢复或部分/单表导出。

预算：每份 SQL 上限 64 MiB，每张表的不变量投影上限 100,000 行，每次 REST 请求/本地 SQL 解释上限 30 秒，每次 Wrangler 操作上限 900 秒。这些是单次操作限制，不代表原子事务或整次运行 SLA；供应商限制可能更低。超限则演练失败，保留已分配目标。不通过隐式重试创建另一个目标。

已有真实备份须使用原始导出文件，并提供版本 1 的 `bundle.json`，其中 `status: "captured"`，`databases` 对象必须包含三个逻辑库名。每项必须具有：

| 字段 | 含义 |
| --- | --- |
| `source_account_id`, `source_database_id` | 与策略匹配的原始 D1 身份 |
| `capture_started_at`, `capture_finished_at` | 该次导出已知的带时区 ISO 时间戳，结束不早于开始，且不在未来 |
| `sql_sha256` | 精确 UTF-8 文件字节的小写 SHA-256 |

不要编造缺失的来源或时间戳。拒绝不完整/失败的捕获。已有备份元数据是操作员声明，并非源内容的密码学证明；manifest 明确将捕获前来源真实性标为 unverifiable。

## 独立捕获

捕获是读取/导出操作，但可能锁住 D1 请求。执行前安排窗口并取得明确源访问授权。开发/测试本功能不代表已获生产捕获授权。由密钥管理器仅注入 `D1_CAPTURE_TOKEN` 后：

```sh
python3 -m apps.cli.db.rehearsal capture \
  --policy /secure/d1/policy.json \
  --output /secure/d1/capture-20260922 \
  --allow-source-export
```

工具核对各源 UUID，并通过显式生成的 binding 运行 `wrangler d1 export DB --remote`。各库分别捕获，各有开始/结束时间和哈希。导出失败留下 failed bundle 及部分制品供诊断，不可用于演练。不进行源写入、结构调整，也不宣称跨库快照。

## 演练已捕获的备份

演练默认仅本地预览。预览不需要凭据或安装 Wrangler，不构造 transport、不进行远端调用，也不创建输出目录或制品。它验证本地策略、bundle 哈希/时间区间及备份不变量，显示配置的账户和诊断计数。预览不证明目标归属或远端恢复成功：

```sh
python3 -m apps.cli.db.rehearsal rehearse \
  --policy /secure/d1/policy.json \
  --bundle /secure/d1/capture-20260922 \
  --output /secure/d1/run-20260922
```

要允许目标创建/导入，需在另一个仅注入 `D1_REHEARSAL_TOKEN` 的进程中同时提供以下两个参数。示例账户必须替换为已评审策略中的完整 `rehearsal_account_id`：

```sh
python3 -m apps.cli.db.rehearsal rehearse \
  --policy /secure/d1/policy.json \
  --bundle /secure/d1/capture-20260922 \
  --output /secure/d1/run-20260922 \
  --apply --confirm-account bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
```

提供 `--apply` 但缺少 `--confirm-account`，或账户不匹配（包括大小写或空白差异），都会在构造 transport 前以退出码 2 拒绝。账户必须精确匹配，不做规范化，也没有隐式默认值。仅提供 `--confirm-account` 仍是预览。清理删除适用相同规则。生命周期 API 同样要求 `apply=True, confirm_account=...` 才可修改；原有账户、归属和保留期检查仍然必需。

远端创建前先解析全部三份制品。预期值来自全新的内存 SQL 解释器，不来自本地镜像。服务创建唯一命名的目标，立即记录创建回执，并使用供应商最新 UUID/名称/创建时间核对。拒绝目标与源/生产账户或 ID 重合。首次导入前核对全部三个目标，每次导入前再次核对当前目标。

实际 DDL 哈希/行数及领域检查来自导入后的远端 D1 查询，不存在 `--local` 回退。导入失败、查询失败、结构/行数差异和损坏关系产生退出码 1、`status: failed`。预检/CLI 拒绝产生退出码 2。预览在本地输入检查通过时返回 0（备份不变量失败则为 1），不代表远端演练通过。确认 apply 后的退出码 0 仅表示支持的检查通过，不授权提升，也不证明完整逐值等价。

## 证据与解释

`manifest.json` 使用版本 1，记录随机 `run_id`、各库源元数据和目标创建回执、捕获/恢复时间、精确 SQL 哈希、预期/实际结构对象哈希及行数、具名检查、失败阶段/错误类型及 `cleanup_after`。`backup_checks` 单独记录来自制品的诊断，与恢复后 D1 的 `checks` 区分，因此即使 D1 拒绝导入也能保留具体备份缺陷；本地检查不计为远端证明。不包含行投影、原始 DDL、SQL、令牌或供应商错误正文。即使 manifest 不包含数据行，SQL 文件仍是敏感信息。

`capture_start_skew_seconds` 是最晚与最早导出开始时间之差。`capture_window_seconds` 从最早开始到最晚结束。`cross_database_atomic` 始终为 false。跨库 Session 检查受时间偏差影响；即使偏差可能解释异常，关系失败仍标为失败。应检查捕获窗口，而非自动修复数据。

检查覆盖必需表/列、外键、ReportMovies → ReportSessions、ReportTorrents → ReportMovies、TorrentHistory → MovieHistory、全部包含 SessionId 的表、合法 Session 状态/WriteMode、Pending Stage ApplyState、终态 Session 残留，以及 applied 暂存记录缺少对应历史的情况（种子类型使用 MovieHistoryId + SubtitleIndicator + CensorIndicator）。暂存与已提交历史可合法共享 Href。非空孤儿 SessionId 判为失败；领域允许的可空历史 SessionId 计为 `unverifiable`。

明确不可验证的项包括跨库原子性、供应商凭据范围、完整行值相等和捕获前来源真实性。结构/行数证据排除保留的 `sqlite_*` 和 `_cf_*` 对象。DDL/行数一致不能发现所有值变更。这是结构/领域演练，不是完整内容审计。合成测试只验证逻辑，不是远端 D1 演练成功的证据。单独授权隔离运行后，才保存真实远端 manifest。

## 七天清理与敏感制品保留

成功和失败目标默认均保留七天；完整运行的期限为结束后七天。中断运行保留初始七天期限及已经持久化的部分回执。操作员应在可信环境每日运行清理；本功能不安装生产工作流或自动调度器。

清理预览仅访问本地，可在到期前运行：读取受保护回执，不构造 transport、不核查实时归属，不需要凭据，也不重写回执：

```sh
python3 -m apps.cli.db.rehearsal cleanup \
  --policy /secure/d1/policy.json \
  --manifest /secure/d1/run-20260922/manifest.json
```

`cleanup_after` 到期后，删除必须同时提供 `--apply` 和精确账户确认；仅该确认路径构造 transport 并核查远端目标归属：

```sh
python3 -m apps.cli.db.rehearsal cleanup \
  --policy /secure/d1/policy.json \
  --manifest /secure/d1/run-20260922/manifest.json \
  --apply --confirm-account bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
```

确认后的清理 apply 仅信任操作员保护的本地回执和供应商最新身份，不能传入下载或被修改的回执。删除任何目标前核对全部已知目标，每次删除前重新核对，并立即记录每项已成功删除的结果。身份变化/缺失会阻止删除。部分失败后，调查并重跑同一命令，已确认删除的项会跳过。如果删除成功但确认丢失，应在专用账户手动对账；工具不把目标缺失自动视为安全删除。

创建超时可能留下 UUID 未知的目标。`requested_name` 和 `creation_attempted_at` 标识未解决的创建尝试；在供应商控制台对账前，清理返回 `unresolved`（退出码 1）。禁止按前缀删除，禁止将回执缺失当作归属证明，禁止编辑回执以替换为其他目标。

SQL 制品、bundle、回执和 manifest 默认也保留七天。远端清理报告 `deleted`，且所有未知创建尝试已对账后，按加密卷保留流程删除确切的本地 SQL/bundle/证据文件。工具有意不自行抹除诊断制品。没有目标的失败捕获也需在七天后手动删除本地制品。不要对共享备份目录使用递归通配符。若诊断需要延长保留，操作员必须记录明确例外并安排新的删除日期。

## 相关流程

- [Session 回滚](d1-rollback.md) 处理流水线生命周期恢复，不处理备份演练。
- [ADR-062](../../../design/ADR-062-D1-Backup-Restore-Rehearsal/ADR-062-d1-backup-restore-rehearsal.zh.md) 定义边界与实施计划。
