# BFR-051：JavDB 改版导致 74 天静默零产出及一次去重误删

**Status**: Mitigated
**Date**: 2026-11-19
**Severity**: Critical
**Affected**: `javdb/rust_core/src/scraper/detail_parser.rs`, `javdb/parsing/fallback/detail_parser.py`, `javdb/spider/auth/login.py`, `javdb/rust_core/src/dedup_ops.rs`, `javdb/spider/services/dedup_query.py`, `javdb/rust_core/src/magnet_extractor.rs`, `javdb/parsing/magnet_categorize.py`
**Related**: [PR #323](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/323), [PR #325](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/325), [PR #326](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/326), [PR #327](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/327), [PR #328](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/328)

---

## 症状

- **2026-09-07 至 2026-11-19 共 74 天零产出。**
  - Daily #317（2026-09-06）是最后一次加了种子的运行（41 个）。
  - 从 Daily #318 起，每部影片都记录 `No suitable magnet found`，每份报告 CSV 都只有表头，qBittorrent 没有收到任何任务。
  - 每次运行仍然显示成功。
- **登录失效。**
  - 日志里每次尝试都是 `No captcha detected`，接着是 `Incorrect captcha code`（或 Cloudflare 403）。
  - AI 验证码识别从未被调用。
- **数据丢失。** 为验证登录修复而触发的 AdHoc #76（2026-11-19）关闭了所有过滤。它的去重执行步骤**删除了 GDrive 上 121 个 `无码破解` 目录**（`Purged: 121, failed: 11`）。

## 根因

1. **详情页磁链。**
   - 改版把每条磁链的元素从 `<div class="item columns is-desktop …">` 改成了 `<div class="item " data-files=…>`。两个解析器都只认旧的 class 字符串。
   - 由于 `#magnets-content` 仍然存在，`parse_success` 一直是 `True`。于是结构变化看起来和"这部片没有种子"一模一样。
2. **登录。**
   - 验证码 `<img>` 不再带 `src`（由 JS 拼出 `/rucaptcha/?t=<ms>`），表单改为向 `/auth/signin` 提交并返回 JSON。
   - 旧代码要求 `img[src]`，并提交到 `/user_sessions`。
   - 之后它靠在 HTML 里搜索"验证码"字样来判断失败原因。重新渲染的表单里总有这个词，所以所有失败都被当成验证码错误。
3. **去重误删（设计缺陷）。**
   - `check_dedup_upgrade` 推断"非破解种子 ⇒ 无码"，并把所有无码破解目录标记为可替换（"Sensor upgrade"）。
   - 这个推断本身就是错的：非破解种子是有码，这条规则会删掉另一个家族的副本。
   - 解析不到磁链时所有标志都是 False，于是这条规则对每部影片都触发，而被删的目录根本没有新版本来替代。
4. **为什么一直没被发现。**
   - "0 个种子"对单部影片来说是合法结果。
   - 没有任何检查在整次运行层面对比"找到的影片数"和"提取到的种子数"。
   - 网站结构监测（site-contract sentinel）没有配置任何锚点。

## 修复

| 方面 | PR | 变更 |
|---|---|---|
| 登录 | #323 | 通过 `_rucaptcha` 输入框和 data 属性找到验证码；带 `X-CSRF-Token` 提交到表单的 `/auth/signin`；解析 `{ok, errors}` JSON（包括 HTTP 422） |
| 验证码准确率 | #325 | 用两个 ddddocr 模型在本地识别，不断换图直到两者给出一致的 5 位字母；AI 识别作为兜底（实测约 80% 的登录尝试验证码正确） |
| 磁链解析 | #326 | 改为匹配 `item` 这个 class；文件数改从 `data-files` 读取 |
| 去重规则 | #327 | 有码、无码每个家族各保留一份中字；中字种子只替换本家族的无字副本；没有种子就不产生删除候选；rclone 跳过要求两个家族都已有中字 |
| 选种 | #328 | 按分辨率 > 体积 > 日期排序；`-UC` 这类命名不再被归入有码中字 |
| 回填 | #329 | `apps.cli.ops.backfill_hrefs` + spider `--href-file` + `DailyIngestion` 的 `backfill_*` 输入 |
| ed2k 条目 | （后续 PR） | 详情页还会列出 `ed2k://` 条目；两个解析器现在只保留 `magnet:` 链接；`2026_11_20_delete_ed2k_torrent_history.sql` 删除 Daily #393 写入 TorrentHistory 的 ed2k 记录 |
| VideoCode 为空 | （后续 PR） | 被访问但没有新种子的影片只会写入一条"仅访问"的待提交记录，而这条记录不带 `VideoCode`，所以提交时新建的 MovieHistory 行 `VideoCode=''`。现在访问记录会带上番号。`--href-file` 允许不带番号的行：详情页运行器从详情页取番号，在抓取之后再做 rclone 过滤，访问记录再把番号写回 D1 |

## 副作用

- **Daily #393（2026-11-20）是修复后的第一次运行，遇到了改版带来的新问题。**
  - 磁链列表里现在还有 `ed2k://` 条目。解析器把它们当成磁链，按体积优先排序时又选中了它们：168 个选中项里有 70 个是 ed2k。
  - qBittorrent 以 HTTP 409 拒绝了全部 70 个。
  - 替代品是 ed2k 的"重新下载升级"删除了 **7 个目录**：ABF-120 有码-无字、SSIS-349 无码破解-无字，以及 MXGS-346 / RKI-736 / SSNI-319 / IPTD-607 / REAL-799 的有码-无字。

- **第一批回填（2026-11-21）跳过了 300 部中的 191 部：**它们的 MovieHistory 行 `VideoCode` 为空（见"VideoCode 为空"修复），而当时 `--href-file` 要求必须有番号。修复后从 `backfill_after_id=0` 重新跑回填批次；这一批已恢复的 109 部现在有 TorrentHistory 记录，不会再被导出。
- 爬虫时的去重不再跨家族删除。过去作为错误 "Sensor upgrade" 规则副作用顺带完成的清理，现在只由每周的目录去重完成。
- 选种从"最新"改为"画质最好"。重新下载的阈值比较的是旧规则下记录在历史里的体积。

## 后续工作

- [ ] 从 Google Drive 回收站恢复被删的 121 个目录（用户进行中），之后重新同步 D1 中的 `RcloneInventory` / `DedupRecords`。
- [ ] 恢复 Daily #393 因 ed2k 替代品而删除的 7 个目录。
- [x] 解析器过滤合并后，按以下顺序恢复受 ed2k 影响的类别。每一步都要在没有抓取任务运行时执行：没有正在运行的 `DailyIngestion` / `AdHocIngestion`，也没有停留在 `in_progress` 或 `finalizing` 的会话。
  - 2026-11-21 完成（删除 D1 记录后的 `DailyIngestion` run 44874803318）：70 部中有 66 部选到真正的磁链（63 个无字、3 个破解无字）。
  - qBittorrent 全部接受这 66 个，没有被拒的添加。另外 4 部的类别在历史中已齐全。
  1. **先导出**受影响的影片，再做任何删除。回填批次只选择完全没有 TorrentHistory 记录的影片，所以还留有其他记录的影片否则永远不会被重新访问。
     ```sql
     SELECT DISTINCT m.Href, m.VideoCode
     FROM MovieHistory m JOIN TorrentHistory t ON t.MovieHistoryId = m.Id
     WHERE t.MagnetUri LIKE 'ed2k:%';
     ```
  2. 对 `javdb-history` 执行 `2026_11_20_delete_ed2k_torrent_history.sql`。
  3. 把导出结果写成 `<href>\t<video_code>` 格式的行，运行 `python3 -m apps.cli.spider --href-file <文件>`，再照常上传。在 GitHub Actions 中，可手动触发 `DailyIngestion`，把这些成对条目填入 `href_list`，并设 `enable_dedup=false`、`enable_redownload=false`。这样会从真正的磁链里重新选出被清掉的类别。这一步不要开去重：目的只是恢复被清掉的类别，而不是替换已有目录。
  4. 检查这次运行的上传器日志中的 `Failed to add torrent` / `Error adding torrent` 行。上传器会撤下被拒绝添加的待提交行（见下文对应事项）；自 BFR-052 后续修复起，撤下失败的行会交给 session 提交重试，重试仍失败则拒绝提交。只有在这些改动之前的运行中，被拒绝的磁链才会被记为已下载并阻止该类别重试，需按下列步骤清理。
     - 日志行只有标题 `<video_code> [<label>]`。磁链从这次运行写出的 CSV 中取：找到该 `video_code` 的行，标签 `Hacked+Subtitle` / `Hacked-NoSubtitle` / `Subtitle` / `NoSubtitle` 分别对应列 `hacked_subtitle` / `hacked_no_subtitle` / `subtitle` / `no_subtitle`。
     - 只删除这一行：`DELETE FROM TorrentHistory WHERE MagnetUri = '<CSV 中的磁链>';`。
     - 对这些影片重复第 3–4 步，直到某次运行的日志中不再有被拒绝的添加。重试后仍被拒绝的影片记入本 BFR 中明确的未恢复清单，不要无限重试。
     - 最后把运行日志与导出清单对照：每部影片都应被处理、带原因被跳过，或在未恢复清单中。
- [x] 让去重删除等到替代种子真正被 qBittorrent 接受之后再执行（#331：只有 `AcquisitionOutcome` 显示 qB 在检测之后已接受替代种子，执行器才会删除爬虫产生的去重记录）。
- [x] 只为 qBittorrent 已接受的种子提交 `TorrentHistory`：添加循环结束后，上传器会删除本会话中整轮都未被接受的磁链对应的 `PendingTorrentHistoryWrites` 行，提交时就不会再把它记为已下载。撤下失败（`Could not unstage history`）的行会写入 `reports/D1/unstage_retry/<session_id>.json`，由 session 提交在 drain 之前重试；重试仍失败时提交会失败，而不会把该磁链记为已下载（BFR-052）。
- [x] 运行回填批次（`DailyIngestion`，`backfill_after_id=0`，每批 300 部），直到摘要显示已无剩余。
  - 2026-11-21 完成，共 8 次运行。第一次只读入了 300 部中的 109 部（`VideoCode` 为空，见副作用）。
  - 修复"VideoCode 为空"后，从 `backfill_after_id=0` 跑了 7 批，覆盖其余 1,845 部。
  - 共添加 2,354 个种子，没有被拒的；每次会话提交都成功。
  - D1 中 2026-09-07 以来剩下：29 部没有 TorrentHistory（历史中已有对应类别，或 rclone 两个家族都已有中字），`VideoCode` 为空的行为 0。
- [x] 当一次运行找到了影片却提取到 0 个种子时告警，而不是报告成功：爬虫在解析至少 10 个详情页且没有任何页面有磁链时，以非零状态退出。
- [x] 配置 `SENTINEL_CANARY_ANCHORS`，让网站结构监测能发现页面结构变化。
  - 2026-11-21 关闭，已由 #334 覆盖：每日任务在解析了至少 10 个详情页却没有任何磁链行时，自己就会失败。
  - 单配锚点也没用。`SiteContractSentinel.yml` 的定时任务是关着的（最后一次运行是 2026-08-08）；而且改版期间索引页解析一直正常，它的索引页检查也不会报警。
- [ ] 修正 `CAPTCHA_MODEL`：服务端返回 `Model qwen-vl-ocr does not exist`。
  - 低优先级：本地 ddddocr 识别器（#325）负责识别验证码。只有 ddddocr 未安装或给不出 5 位答案时才会调用该模型；在 `VAR_CAPTCHA_MODEL` 设为服务端支持的模型之前，这条兜底路径仍会失败。
- [ ] 排查为什么 13 个代理中有 12 个在登录提交时被 Cloudflare 403（只有 Milan-ARM1 能通过）。
  - `ProxyLoginProbe` run 44914004883（2026-11-21）用新登录流程确认：只有 Milan-ARM1 能登录。
  - 11 个代理：登录页 GET 返回 200，但 `/auth/signin` POST 返回 403，带 `cf-mitigated: challenge`，即 Cloudflare 对这些 IP 的 POST 真的发起了托管质询。
  - USWest-OR-Node1 没走到 POST：ddddocr 没给出一致答案，AI 兜底又失败了（见 `CAPTCHA_MODEL` 那一项）。
  - 目前每次重新登录都走持有会话的 Milan-ARM1，所以抓取正常；但登录只依赖这一个代理，是单点。
  - #341 在 POST 被质询时，用该代理 bypass 服务（`/cookies?url=`）给的 `cf_clearance` 和 User-Agent 重试一次。`ProxyLoginProbe` run 44921421071 测了 3 个代理：
  - USWest-OR-Node2 靠这次重试登录成功；USEast-VA-Node1 拿到了放行 cookie，但重试的 POST 仍被质询；France 的 bypass 服务在 `/cookies` 上返回 HTTP 500。
  - 登录不再只能走 Milan-ARM1。待办：对全部代理跑一次探测，看重试后哪些能通过；排查返回 500 的主机上的 `/cookies` 端点。
