# BFR-039：恢复日志压缩丢失并发追加事件

**状态：** Fixed
**日期：** 2026-09-21
**严重性：** High (P1)
**审计项：** B03
**影响位置：** [javdb/storage/d1_recovery.py:546](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/storage/d1_recovery.py#L546)
**跟踪 Issue：** [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285)
**英文版本：** [English](BFR-039-recovery-compaction-append-loss.md)

## 症状

启用恢复 outbox 后，压缩读取快照与替换文件之间的并发追加会从活动日志和归档日志中消失。真实线程与文件的隔离复现随后通过了恢复提交检查；原始 D1-only 写入失败仍会返回失败。

## 根因

`compact_replayed` 读取活动 JSONL 快照、构建替换内容，然后替换活动文件；
`append_event` 则独立追加到同一路径。压缩器取得快照后才被确认的追加不会进入
替换后的活动日志，也不会进入已处理日志，因此 `assert_recovery_drained` 看不到该
ordering key 的 blocker。

该故障发生在同一 outbox 文件系统内，不需要两个 GitHub runner 共享日志。原始
D1-only 写入仍然失败；危险路径是 blocker 消失后的 recovery-tolerant Dual 执行。

## 修复

所有受支持的生产者和压缩器现在都在稳定的 `<outbox>.lock` sidecar 上获取同一个
排他 POSIX `flock`。压缩从快照开始、持久追加已处理记录到替换活动文件为止持续持锁；
追加会在返回成功前 flush 并 `fsync` JSONL 数据。即使压缩替换活动路径，稳定的
sidecar 仍保持锁定。模块仅在可用时导入 `fcntl`：Windows 上改用单字节 `msvcrt`
范围锁锁定同一 sidecar 并跳过目录 `fsync`；两种锁原语都不可用的平台会拒绝追加；
导入本模块的 D1 存储层在缺少 `fcntl` 时仍可正常加载。

回归套件通过确定性 barrier 在快照后暂停压缩器，并验证另一进程不能进入同一
outbox 临界区。它还验证活动文件替换中断时 queued payload 会保留，同时既有 FIFO、
dead-letter、已处理历史和畸形行覆盖仍全部通过。

## 副作用

该锁只串行化受支持的本地日志写入者；读取者继续看到完整的替换前或替换后视图。
如果已处理记录追加后、活动文件替换前发生中断，已处理历史可能有重复记录，但
pending active work 会被保留，且绝不会被报告为成功 replayed。

## 后续工作

- [x] 按 [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285) 实施并验证限定范围内的修复。
- [x] **PR 创建后的后续工作：** 修复 PR [#307](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/307)。
