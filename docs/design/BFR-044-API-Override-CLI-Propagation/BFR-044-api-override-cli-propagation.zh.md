# BFR-044：API 保存的配置覆盖未传递给 CLI 子进程

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B08
**影响位置：** [apps/api/services/config_service.py:247](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/apps/api/services/config_service.py#L247)
**跟踪 Issue：** [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290)
**英文版本：** [English](BFR-044-api-override-cli-propagation.md)

## 症状

API 保存覆盖配置后返回成功并显示新值，但中心 accessor 和隔离的真实 Python 子进程仍读 config.py 的旧值。任务启动参数未传递合并配置；证据限定于 Python 本地执行。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
