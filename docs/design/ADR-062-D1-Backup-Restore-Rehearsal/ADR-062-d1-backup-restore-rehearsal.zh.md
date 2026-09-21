# ADR-062：一次性 D1 备份恢复演练

**状态：** Accepted（派发中 PO 已接受约束；实现待独立评审）
**日期：** 2026-09-22
**跟踪 Issue：** [#301](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/301)
**D1 Write Class：** Diagnostic；仅隔离的一次性账户
**关联实施计划：** [IMP-ADR062-01](IMP-ADR062-01-rehearsal.md)
**英文版本：** [English](ADR-062-d1-backup-restore-rehearsal.md)

## 背景

D1 是权威源，镜像同步和 Session 回滚不能证明备份可恢复。PO 已接受仅一次性目标、分别捕获及时间戳、明确偏差、版本化证据、损坏合成夹具、失败目标默认保留七天和禁止自动提升。本决策落实这些约束，开发期间不访问生产。

## 决策

内部评审发现初版 CLI 未经单独写入选择即可开始创建/导入。现在 rehearse 和 cleanup 默认仅本地预览：验证本地策略及 bundle/回执，不构造 transport，不需要凭据，不进行远端调用或修改，也不创建/修改输出制品。所有目标修改（创建、导入、删除）都必须同时提供 `--apply` 和与配置 `rehearsal_account_id` 完全相同的 `--confirm-account`；不允许去除空白、忽略大小写、前缀匹配或隐式默认值。提供 `--apply` 但确认值缺失/不匹配时，在构造 transport 前拒绝。只有确认值仍然是预览。生命周期 API 同样执行 `apply=True, confirm_account=...` 闸门。预览只代表本地计划，不构成远端归属或恢复证据；apply 时仍须重新执行全部归属和保留期检查。源捕获仍是由 `--allow-source-export` 单独授权的读取/导出操作。

使用官方 Wrangler 远端 SQL 导出/导入，REST 元数据与只读查询验证。比较过复用已有目标（归属模糊）及仅 SQLite 验证（无法证明 D1 兼容），选择专用非生产 Cloudflare 账户中新建目标。操作员不能传入恢复目标 UUID。必须提供明确的生产账户/UUID 清单和三个源身份，拒绝目标账户与生产或源账户重合，拒绝创建返回的 ID 与生产或源 ID 重合。每次写入须有创建回执并重新核对远端 UUID、名称、创建时间，随机前缀本身不构成证明。导入前持久化回执并预检全部三个目标。

凭据使用独立显式环境变量 D1_CAPTURE_TOKEN 与 D1_REHEARSAL_TOKEN。不加载应用配置、默认 Cloudflare 凭据、Workers binding 或 SQLite 镜像。捕获令牌仅允许读取/导出；演练令牌仅允许专用账户，不能具有生产权限。实际 IAM 授权由操作员核对，程序不声称能证明。捕获与演练是分离命令/进程，演练不构造源客户端。

支持完整 `wrangler d1 export --remote` 的 UTF-8 SQL、普通表及索引。不支持虚拟表、视图、触发器、显式事务、附加数据库、可执行扩展或表达式函数执行。不支持的导出直接拒绝，绝不为导出修改生产结构。每份 SQL 上限 64 MiB，每表不变量投影上限 100,000 行，每次导入/导出上限 900 秒，每次 REST 请求上限 30 秒。源导出可能阻塞并发请求，需另行授权并安排窗口。history/reports/operations 各自记录捕获起止时间、源账户/UUID 和 SHA-256。已有备份必须符合版本 1 bundle 契约，拒绝未知时间或来源。不支持 Time Travel 或原始 SQLite 文件。

内存 SQL 解释器直接从备份计算预期 DDL 哈希和行数，不读镜像。观察证据只能来自恢复后的远端 D1 查询。检查支持的全部结构和行数、外键、ReportMovies 到 Session、ReportTorrents 到 Movie、全部包含 SessionId 的表、Session 状态/WriteMode、Pending Stage ApplyState 及终态 Session 残留及 applied 暂存记录缺少对应已提交历史的情况（种子类型包含 MovieHistoryId、SubtitleIndicator 和 CensorIndicator）。同一 Href 可合法存在于暂存与已提交历史，重叠本身不是损坏。历史 NULL SessionId 行明确统计为 unverifiable。跨库关系是不同捕获时刻的观察，不证明原子快照；不匹配即失败，即使偏差可能解释差异，也不自动修复。

版本 1 manifest 包括源/目标身份、捕获与恢复区间、捕获开始时间偏差与总捕获窗口、预期/实际 DDL 哈希及行数、具名不变量、失败阶段、清理期限和明确的不可验证项（跨库原子性、IAM 授权、完整逐值等价、捕获前来源真实性）。通过仅代表支持的结构及领域检查通过，不代表字节相同或可提升生产。

失败时绝不自动删除目标。所有目标及敏感本地制品默认保留七天。清理是独立命令，默认预览；到期后且所有目标通过新的身份/清单核对才可 apply。记录部分创建/导入/删除进度。操作员保护的回执是清理信任根，不接受不可信回执。创建超时未返回 ID 时，保留唯一名称供控制台排查，禁止猜测 ID 或按前缀删除。

制品存储于 Git 外新建的 0700 目录，文件权限 0600；manifest/日志不包含原始行、令牌或供应商错误正文。使用加密本地存储，不上传公共 CI；完成远端清理/对账后按七天流程删除 SQL、回执及证据。CLI 不自动抹除证据，不提供生产恢复/提升命令。

## 影响

独立账户增加配置成本，但凭据隔离可以评审。不支持的结构或预算超限需重新评审边界，不隐式通过。自动测试全部使用合成替身；操作员在隔离账户执行之前，真实远端验收明确未验证。不改变共享 API/auth/SQL 契约，无需 web 仓配套。

## 实施路线

IMP-ADR062-01 包括策略/证据、安全 D1 传输/生命周期、CLI 和双语操作文档。独立评审先于 PR、关闭 Issue 或真实演练。

## 参考

- [Cloudflare 导入导出边界](https://developers.cloudflare.com/d1/best-practices/import-export-data/)
- [Wrangler D1 命令](https://developers.cloudflare.com/d1/wrangler-commands/)

## 状态记录

- 2026-09-19：从 N03 预留编号。
- 2026-09-22：按 PO 已接受的约束确立上述有限实现。
