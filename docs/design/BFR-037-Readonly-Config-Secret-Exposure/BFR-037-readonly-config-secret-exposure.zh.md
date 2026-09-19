# BFR-037：只读配置接口泄露敏感字段

**状态：** Open — 编号已预留，尚未修复
**日期：** 2026-09-19
**严重性：** High (P1)
**审计项：** B01
**影响位置：** [apps/api/services/context.py:37](https://github.com/TongWu/JAVDB_AutoSpider_CICD/blob/2e4c96718017474d64c957466afec57fd716d32c/apps/api/services/context.py#L37)
**跟踪 Issue：** [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283)
**英文版本：** [English](BFR-037-readonly-config-secret-exposure.md)

## 症状

默认配置响应的敏感字段集合遗漏 12 个配置项。隔离 HTTP 复现中，只读用户得到合成敏感值，并可用合成签名密钥生成被接受的管理员 token。条件是 Python API 返回的配置中含有受影响值；未读取真实密钥。

## 根因

Issue 记录了提交 `2e4c96718017474d64c957466afec57fd716d32c` 上的根因、源码固定链接、复现步骤与证据边界。本文件用于预留 BFR 编号，尚不是完成后的修复复盘。

## 修复

尚未实施。修复范围与验收标准见跟踪 Issue。

## 副作用

尚未评估；本次编号预留未实施修复。

## 后续工作

- [ ] 按 [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283) 实施并验证限定范围内的修复。
- [ ] 将双语占位文档补全为根因与修复记录，链接修复 PR 并更新状态。
