# ADR-064: 用 aMule 处理 ed2k 链接

**状态 (Status):** Accepted
**日期 (Date):** 2026-12-24
**作者 (Author):** Ted
**关联实现计划 (Related Implementation Plans):** 无（改动较小，随本 ADR 一起交付）
**D1 写入类别 (D1 Write Class):** additive <!-- 只在现有 PikpakHistory 表新增行，不改表结构 -->

## 背景 (Context)

JavDB 上部分 LTX 资源只有 `ed2k://` 链接。2026-12-24 用 PikPak 离线下载试了四条，
只有 START-292 成功；SNIS-170、SNIS-208、SNIS-188 都报 “Task connection timeout”。
原因很可能是没有来源，但未证实。

运维者在家中 NAS 上运行 aMule 3.2.0。真正的 ed2k 客户端可以等待来源数天。它能否为
这些文件找到来源，目前还不知道。

## 决策 (Decision)

通过 HTTPS 调用 **amuleapi**（aMule 3.1 起自带的 REST 服务），把 ed2k 链接交给 aMule。

### 考虑过的方案 (Approaches Considered)

| 方案 | 未选原因 |
| --- | --- |
| **amuleapi（REST）**，选用 | 不适用。官方提供，返回 JSON，只需要 `requests` |
| 自己写 EC 客户端（4712 端口） | aMule 开发分支（3.3.0）把 EC 登录换成 SRP 并移除旧方式，升级后客户端会失效 |
| `amulecmd` | 每台 runner 都要安装与服务端匹配的版本，还要解析文本输出 |
| amuleweb（4711 端口） | 只有明文 HTTP 和 HTML 页面 |

### 设计决策 (Design Decisions)

D1. **控制端口绝不直接暴露。** aMule 3.0 及更早版本，EC 在加盐哈希登录之后的流量不加密；
3.1 起支持加密，但默认不强制。aMule 3.2.0 修复了一个漏洞：只要能连上 EC 端口，不用密码就能
让它崩溃。amuleapi 本身没有 TLS，所以放在 HTTPS 代理后面。`AMULE_API_URL` 必须是
`https://`（只有 localhost 可用 `http://`），并且不跟随重定向。

D2. **aMule 优先。** 对 ed2k 链接，aMule 是首选，PikPak 其次。被 aMule 拒绝（`rejected`）
或停滞的链接可以交给 PikPak。由调用方决定，本集成只负责报告。

D3. **状态复用 `PikpakHistory`。** 以小写 ed2k 哈希为键，状态为 `amule_submitted`、
`amule_success`、`amule_failed`：

- `TorrentName` 存番号，`MagnetUri` 存 ed2k 链接，`Category` 为 `aMule`，
  `DateTimeAddedToQb` 为提交时间。
- `DateTimeUploadedToPikpak` 留空，因此 PikPak 趋势图不变。
- 所有权账本只读取 `success`，所以 aMule 的文件不会被当成 PikPak 副本。

D4. **每个哈希只提交一次。** 最新一行为 `amule_submitted`、`amule_success`、`submitted`
或 `success`，或者 aMule 已有该文件时，不再发送。读不到历史记录时，什么都不发送。两个调用方同时提交时可能
都会发送，但 aMule 只保留一个下载：对已在队列中的链接，它会接受但不重复添加。

D5. **以 aMule 的报告为完成标准**：队列中为 `completed`，或共享文件不是 `incomplete`。
已提交但 aMule 不再列出的文件显示为 `missing`，不会重新提交。

D6. **停滞**指 14 天没有收到数据，只报告，不处理。aMule 没有给出时间时不标记。

D7. **不删除、不移动任何东西。** 客户端没有删除、暂停或修改设置的调用。下载完的文件留在
其 aMule 分类的目录（D9）。

除非使用 `--all`，`status` 只列出本项目的下载，因为其他下载的文件名会留在 Actions 日志中。

D8. **与种子流程隔离。** 不调用 qBittorrent，不写 `TorrentHistory`、`AcquisitionOutcome`
或 `DedupRecords`，因此提交 ed2k 链接不会让任何 GDrive 目录被放行删除。

D9. **在 aMule 中使用专用分类。** 链接放入 aMule 分类 `JavDB LTX`，每次提交时按名称查找。
分类由运维者创建并选择目录，客户端不会创建。没有该分类时，链接进入默认分类。读不到分类列表时，
不发送链接（`failed`）。

## 后果 (Consequences)

### 正面 (Positive)

- 没有新依赖，也不需要 D1 迁移。
- 同一套代码可在 GitHub 托管和自托管 runner 上运行。

### 负面 (Negative)

- PikPak 队列页面及其总数会包含 aMule 的记录。
- 只有 aMule 仍列出文件时才能记录 `amule_success`。如果文件在执行 `--save` 之前就被移出共享
  目录，记录会停在 `amule_submitted`。
- amuleapi 在 5 次登录失败后锁定该地址。经过代理后，所有访问者可能共用一个地址，陌生人因此
  可能让本项目被锁 5 分钟。Cloudflare Access 可以避免这一点，目前尚未支持。

## 实施路线图 (Implementation Roadmap)

| 阶段 | 交付内容 | 推迟内容 |
| --- | --- | --- |
| 1（本 ADR） | `submit_ed2k()`、`apps.cli.amule.submit`、`apps.cli.amule.status`、手动 workflow `AmuleLink.yml` | 不适用 |
| 2（[ADR-066](../ADR-066-LTX-Ed2k-Queue/ADR-066-ltx-ed2k-queue.zh.md)） | `LTX_ED2K_ENABLED` 打开时，每日任务调用 `submit_ed2k()`，由 PikPak 兜底。`status --save` 只在最新一行仍是 `amule_submitted` 时才追加 `amule_success`，两者在同一条语句中完成 | 打开开关；条件见 ADR-066 的"打开开关之前" |

## 参考 (References)

- [aMule 3.2.0 更新日志](https://github.com/amule-org/amule/blob/3.2.0/docs/CHANGELOG.md)
- [amuleapi REST 参考](https://github.com/amule-org/amule/blob/3.2.0/docs/api/REFERENCE.md)
- [amuleapi 快速上手](https://github.com/amule-org/amule/blob/3.2.0/docs/QUICKSTART-AMULEAPI.md)

## 状态日志 (Status Log)

- 2026-12-24：Accepted。`health` 和 `version` 已能通过 HTTPS 访问（aMule 3.2.0）。
  尚未提交任何链接。
- 2026-12-26：新增 D9。
