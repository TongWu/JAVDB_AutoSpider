# BFR-041：Rust UTF-8 字节截断触发 panic

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** High (P1)
**审计项：** B05
**影响位置：** [javdb/rust_core/src/scraper/common.rs:193](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/javdb/rust_core/src/scraper/common.rs#L193)
**跟踪 Issue：** [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287)
**英文版本：** [English](BFR-041-rust-utf8-prefix-panic.md)

## 症状

有效多字节字符跨越 3000、5000、50000 字节边界时，四个原生调用触发 PyO3 PanicException。该异常继承 BaseException 而非 Exception；ASCII 对照通过。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
