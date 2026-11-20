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
| 回填 | 本 BFR 所在 PR | `apps.cli.ops.backfill_hrefs` + spider `--href-file` + `DailyIngestion` 的 `backfill_*` 输入 |

## 副作用

- 爬虫时的去重不再跨家族删除。过去作为错误 "Sensor upgrade" 规则副作用顺带完成的清理，现在只由每周的目录去重完成。
- 选种从"最新"改为"画质最好"。重新下载的阈值比较的是旧规则下记录在历史里的体积。

## 后续工作

- [ ] 从 Google Drive 回收站恢复被删的 121 个目录（用户进行中），之后重新同步 D1 中的 `RcloneInventory` / `DedupRecords`。
- [ ] 运行回填批次（`DailyIngestion`，`backfill_after_id=0`，每批 300 部），直到摘要显示已无剩余。
- [ ] 当一次运行找到了影片却提取到 0 个种子时告警，而不是报告成功。
- [ ] 配置 `SENTINEL_CANARY_ANCHORS`，让网站结构监测能发现页面结构变化。
- [ ] 修正 `CAPTCHA_MODEL`：服务端返回 `Model qwen-vl-ocr does not exist`。
- [ ] 排查为什么 13 个代理中有 12 个在登录提交时被 Cloudflare 403（只有 Milan-ARM1 能通过）。
