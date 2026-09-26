# BFR-037：只读配置接口泄露敏感字段

**状态：** Fixed
**日期：** 2026-09-21
**严重性：** High (P1)
**审计项：** B01
**影响位置：** `apps/api/services/context.py`、`apps/api/services/config_service.py`、`apps/api/infra/auth.py`
**跟踪 Issue：** [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283)
**英文版本：** [English](BFR-037-readonly-config-secret-exposure.md)

## 症状

Python API 默认的 `GET /api/config` 响应只对一个人工维护的小型字段集合脱敏。因此，readonly 调用者能取得 `QB_PASSWORD_ADHOC`、`TELEGRAM_BOT_TOKEN`、`OPS_DIAGNOSIS_API_KEY`、`QUALITY_PROBE_QB_PASSWORD`、`CLOUDFLARE_API_TOKEN`、`PROXY_COORDINATOR_TOKEN`、`API_SECRET_KEY`、`ADMIN_PASSWORD`、`ADMIN_PASSWORD_HASH`、`READONLY_PASSWORD`、`READONLY_PASSWORD_HASH` 和 `GH_ACTIONS_TOKEN` 的已配置值。若配置了 `API_SECRET_KEY`，该响应还会提供可签发被接受的 admin JWT 的材料；这要求受影响值存在于 `config.py` 或 override store 中，验证过程未读取任何真实密钥。

## 根因

`SENSITIVE_KEYS` 是一个不完整的人工维护集合。`CONFIG_META_FIELDS` 独立地由该集合得出 `sensitive` 标志，而 `mask_config()`、加密的 store 写入和脱敏占位符更新处理也都直接查询它。路由只对 `include_secrets=true` 设置了权限保护，所以默认和显式 false 路径会交给 `mask_config()`，从而泄露每个遗漏字段。

## 修复

新增 `SENSITIVE_CONFIG_KEYS` 作为 API 配置元数据的唯一事实来源，并在 `CONFIG_SCHEMA` 中保存派生出的 `sensitive` 标志。`CONFIG_META_FIELDS`、脱敏、加密 store 持久化及 `********` 占位符保留均从同一 schema 元数据解析敏感性。该来源包含当前所有已配置的凭据、token、密码哈希、签名密钥及包含凭据的结构化值（`PROXY_POOL`、`MEDIA_SERVERS` 与 `RCLONE_CONFIG_BASE64`）；代理 URL 保留既有的结构化脱敏。

HTTP 回归覆盖为 Issue #283 的每个字段注入合成值，并证明 readonly 的默认和 `include_secrets=false` 响应都会脱敏、不会泄露可用签名密钥、会保留非敏感值和结构化代理脱敏，同时显式 admin `include_secrets=true` 路径仍返回未脱敏数据。另有针对 store 写入的回归测试，证明脱敏后的 `API_SECRET_KEY` 占位符不能覆盖已保存的签名密钥。

**修复第 1 轮：**认证现在将 override store 读取委托给同一个可解密的配置 store 读取器，并提供显式 store-path 接缝供隔离测试使用。生产模式下的全新启动回归测试验证加密的 `API_SECRET_KEY`、admin 与 readonly 密码/哈希 override 在重启后仍可用；这保留了静态加密，同时不会破坏认证回退。

**修复第 2 轮：**将 `API_SECRET_KEY` 与 admin/readonly 密码哈希归为敏感字段后，格式错误的 `SECRETS_ENCRYPTION_KEY` 可能以每个进程独有、任何重启都无法读取的密钥加密它们（PR #306 评审 `discussion_r4064078658`）。已合并的 [PR #314](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/314) 改为失败关闭：格式错误的密钥会禁用加密，任何修改敏感字段的保存都会在触及 store 之前返回 HTTP 500。`PUT /api/config` 与改密接口都经由该路径持久化，回归测试证明在格式错误的密钥下每个认证字段都会被拒绝。

**修复第 3 轮：**对合并后代码的评审发现了两处遗漏（PR #306 评审 `discussion_r4109832539`、`discussion_r4109832544`）。单代理模式会把凭据写在 `PROXY_HTTP`/`PROXY_HTTPS` 的 userinfo 中，因此这两个字段现为敏感字段并显示为 `********`。将 `MEDIA_SERVERS` 归为敏感字段也曾把其 JSON 列表变成标量占位符（空列表变为 `""`）；现在它仍是列表，其中每个 `token` 显示为 `********`，回存的列表会按相同 `instance` 从已保存的服务器还原被遮蔽的 token，若不存在该服务器则以 `422` 失败。

**修复第 4 轮：**对该变更的评审又发现 `MEDIA_SERVERS` 往返中的三处遗漏（PR #306 评审 `discussion_r4109904309`、`discussion_r4109909530`、`discussion_r4109909527`、`discussion_r4109909525`）。被遮蔽的 token 原先按获取存储锁之前的读取结果还原，因此并发保存刚轮换的 token 可能被写回旧值；现在还原在同一个加锁的读改写周期内读取已保存列表。token 原先按 `instance` 匹配却不检查唯一性，重复项可能得到其他服务器的 token；现在提交重复的 `instance` 会以 `422` 失败，已保存 `instance` 不唯一时还原被遮蔽的值同样以 `422` 失败。`base_url` 仍可能把 userinfo 凭据暴露给 readonly 调用者；现在其 userinfo 显示为 `********@`，回存的 URL 仅在其余部分未改变时恢复凭据。

## 副作用

默认配置响应的结构不变，但新分类为敏感的非空字段现在返回 `********`。配置 `SECRETS_ENCRYPTION_KEY` 时，同一批新增字段写入 override store 时也会被加密，并由配置和认证读取器一致地解密；admin 保留显式的未脱敏读取路径。

## 后续工作

- [x] **PR 创建后续工作：** [PR #306](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/306)
- [x] 在格式错误的 `SECRETS_ENCRYPTION_KEY` 下拒绝持久化认证材料（PR #306 评审 `discussion_r4064078658`）。
- [x] 对单代理凭据脱敏，并使 `MEDIA_SERVERS` 保持可往返的列表（PR #306 评审 `discussion_r4109832539`、`discussion_r4109832544`）。
- [x] 在存储锁内还原被遮蔽的 `MEDIA_SERVERS` 凭据，拒绝有歧义的 instance，并遮蔽 `base_url` 的 userinfo（PR #306 评审 `discussion_r4109904309`、`discussion_r4109909530`、`discussion_r4109909527`、`discussion_r4109909525`）。
- [ ] **跨仓库后续工作：** 在 [#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283) 下检查并在适用时对齐 [`javdb-autospider-web`](https://github.com/tedwu/javdb-autospider-web) 中重叠的 auth/config 响应契约。该仓库不在本 checkout 范围内，本 BFR 不声称已修改它。
