# BFR-046：Docker 未持久化规范 reports 路径

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B10
**影响位置：** [docker/docker-compose.yml:23](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/docker/docker-compose.yml#L23)
**跟踪 Issue：** [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292)
**英文版本：** [English](BFR-046-docker-reports-persistence.md)

## 症状

静态配置核对发现五个规范 /app/reports 数据库与报告路径均不在 Compose 的挂载范围内，容器重建会丢失相应本地文件。未运行 Docker 重建测试；不涉及删除 D1 权威数据。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#292](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/292) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
