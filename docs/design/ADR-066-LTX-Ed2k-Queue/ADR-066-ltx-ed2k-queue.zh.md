# ADR-066: 为只有 ed2k 链接的 LTX 资源排队

**状态 (Status):** Accepted
**日期 (Date):** 2026-12-25
**作者 (Author):** Ted
**关联实现计划 (Related Implementation Plans):** 无（规模小，随本 ADR 一起交付）
**D1 写入类别 (D1 Write Class):** additive <!-- 仅在现有 PikpakHistory 表中新增行；无 schema 变更 -->

## 背景 (Context)

有些影片的 LTX 资源（由 AI 重新生成画面的无码破解）在 JavDB 上只有一条 `ed2k://` 行。
qBittorrent 不接受 ed2k 链接，所以两个解析器一直丢弃这些行，这类资源从未被下载。

2026-12-24 的实测结果：

- JavDB 只对已登录的访客给出真实链接。其他人看到的链接是 `/login`；名称、大小和标签仍然可见。
- PikPak 离线下载在四条链接中成功了一条（START-292，约 2 秒完成）。SNIS-170、SNIS-208 和
  SNIS-188 以 "Task connection timeout, unable to be added" 失败。原因很可能是没有来源，但尚未证实。

## 决策 (Decision)

爬虫把这类链接写入 `PikpakHistory` 排队，由后面一个独立的步骤提交。整条路径默认关闭，
设置 `LTX_ED2K_ENABLED` 后才启用。

### 考虑过的方案 (Approaches Considered)

| 方案 | 未选用的原因 |
| --- | --- |
| **在 `PikpakHistory` 中排队，由独立步骤提交**（选用） | 不适用 |
| 在 bridge 运行中提交 | qBittorrent 不可用时 bridge 会中止，没有旧种子时会提前返回；ed2k 与这两者都无关 |
| 新建一张表 | 需要 D1 migration，而所需的列 `PikpakHistory` 都有 |
| 先收集名称，之后登录重新抓取页面 | 只在详情页匿名抓取时才需要；详情页 worker 共用登录 session 后不再需要 |

### 设计决策 (Design Decisions)

D1. **ed2k 行与磁力分开。** 两个解析器都把它们放进 `MovieDetail.ed2k_links`。`magnets` 不变，
因此 qBittorrent、`TorrentHistory` 和报告 CSV 的数据来源都看不到 ed2k 链接。

D2. **选取。** 只有影片没有 LTX 磁力时才选取。名称必须是 LTX，链接必须是完整的 ed2k 文件链接，
且文件不是字幕文件。有多条时依次比较：字幕标签、分辨率、大小。

D3. **没有链接就不写行。** 解析器会丢弃 `/login` 行。爬虫下次抓取该影片页面时会再有机会。

D4. **状态保存在 `PikpakHistory` 中，** 以小写的 ed2k hash 为键，分类为 `LTX ed2k`，
`TorrentName` 存番号：`queued` → `submitted` → `success` / `failed`。`DateTimeAddedToQb`
存该行的写入时间。`amule_submitted`、`amule_success` 和 `amule_failed` 属于 aMule 集成
（[ADR-064](../ADR-064-Amule-Ed2k-Integration/ADR-064-amule-ed2k-integration.zh.md)），由它写入。

D5. **每部影片一条链接。** 如果 hash 已知，或者同一影片的另一条 ed2k 链接正在等待、进行中或已完成，
则不排队。较早的链接失败后若有新链接排队，较早的那条不再重试。

D6. **提交：aMule 优先，PikPak 兜底。** 每次运行最多 20 条，最早的优先。无法读取历史时什么都不提交。
PikPak 存入 `{PIKPAK_ROOT_FOLDER}/LTX ed2k`，只在以下情况接手：

- aMule 拒绝该链接（同一次运行内接手），或
- aMule 连续 14 天没有收到该文件的数据。aMule 会保留自己的下载，所以文件可能到达两份。

aMule 处理出错的链接留在队列中等下次运行；连续三次出错后，本次运行不再向 aMule 提交。
PikPak 试过的链接不会再交回 aMule。只用 `apps.cli.amule.submit` 手动提交过、爬虫从未排队的链接不会转给 PikPak。未设置 `AMULE_API_URL` 和 `AMULE_API_PASSWORD` 时，所有链接都交给 PikPak。

D7. **PikPak 重试。** 每条链接有 3 次机会，间隔至少 7 天。PikPak 任务 7 天后仍在运行，或已不在任务列表中，
算作失败。两种情况例外：

- 空间已满时不写行，链接继续排队，也不消耗次数。连续三次得到这种答复会停止该批次。
- "File deleted" 永不重试，与 bridge 对种子的规则一致。否则删掉文件的人会再次收到它。

D8. **bridge 忽略 ed2k 行。** 否则它会拿这些 hash 去 qBittorrent 查询。

D9. **不会触发 GDrive 删除。** ed2k 提交不写 `DedupRecords`，也不写 `AcquisitionOutcome`，
因此既不能让文件夹进入删除队列，也不能放行已有的删除候选。

## 后果 (Consequences)

### 正面 (Positive)

- 没有磁力的 LTX 资源可以下载了，且无需 D1 migration。
- 这条路径出错不会影响同一影片的磁力结果。

### 负面 (Negative)

- 只对登录状态下抓取的页面有效。经过 Cloudflare bypass 服务的页面是匿名的，拿不到链接。
- aMule 无法访问期间，排队的链接会一直等待，PikPak 不会接手。
- aMule 不再列出的链接（下载完后被移走，或被取消）保持 `amule_submitted`，不会重新提交。
- 如果 PikPak 任务已被接受但行写入失败，该步骤以 1 退出，下次运行时该链接可能再次提交。
- 两次运行同时进行时（D1 下的手动与定时运行），可能都把同一条链接发给 PikPak。aMule 会拒绝第二次。
- 如果 PikPak 没有返回 `LTX ed2k` 文件夹的 ID，文件会存到账户根目录，与种子的处理一致。
- 文件保留链接中的名称。没有试过在 PikPak 上改名。
- 该步骤不会出现在流水线邮件中。它的日志是 `logs/ltx_ed2k.log`。

## 实施路线图 (Implementation Roadmap)

| 阶段 | 交付内容 | 推迟内容 |
| --- | --- | --- |
| 1（本 ADR） | 解析、选取、排队、提交到 aMule 和 PikPak、开关（关闭） | 不适用 |

**打开开关之前：**

1. aMule 已成功下载一条真实链接。
2. 详情页 worker 已共用登录 session。
3. START-292 已在 `PikpakHistory` 中记为 `success`。它在测试时已经存入 PikPak，否则会再次提交。

## 参考 (References)

- [ADR-064](../ADR-064-Amule-Ed2k-Integration/ADR-064-amule-ed2k-integration.zh.md)：aMule 的 ed2k 链接集成
- [BFR-051](../BFR-051-JavDB-Redesign-Silent-Zero-Output/BFR-051-javdb-redesign-silent-zero-output.zh.md)

## 状态日志 (Status Log)

- 2026-12-25: Accepted。已实现，开关关闭。只用模拟的 aMule 和 PikPak 客户端测试过；
  上述四条链接是在写这段代码之前手工提交的。
