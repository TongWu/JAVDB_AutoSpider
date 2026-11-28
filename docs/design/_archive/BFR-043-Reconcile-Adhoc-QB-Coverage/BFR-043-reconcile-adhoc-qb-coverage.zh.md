# BFR-043：对账遗漏 ad hoc qB 实例

**状态：** Fixed — 已归档至 `docs/design/_archive/BFR-043-Reconcile-Adhoc-QB-Coverage/`；已发布到开放的 PR [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311)，等待审查与合并
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B07
**影响位置：** `javdb/ops/reconcile/service.py`、`javdb/infra/config_generator.py` 与 `.github/workflows/ReconcileLibrary.yml`
**跟踪 Issue：** [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289)
**修复 PR：** [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311)
**英文版本：** [English](BFR-043-reconcile-adhoc-qb-coverage.md)

## 症状

对账曾把全部活跃 AcquisitionOutcome 与主 qB 的单一快照比较，未读取独立 ad hoc 实例。模拟的 ad hoc 下载超过缺失阈值后被标记为 `failed`，且 `errors=[]`；复现和验证均未查询真实 qB。

## 根因

`AcquisitionOutcome` 存储 qB hash，但没有 qB 实例标识符。对账服务读取全部活跃记录后，只构造了一个主实例客户端，并把该单一快照当作全局完整快照。即使在主客户端读取两个分类，也无法覆盖独立的 `QB_URL_ADHOC` 端点；因此一个较旧但仍健康的 ad hoc 种子会进入缺失状态分支，并被标记为 `stalled` 或 `failed`。

初始修复已将可选 adhoc 端点接入工作流，但配置生成只根据 `QB_URL` 推导 `QB_ALLOW_INSECURE_HTTP`。因此，合法的 HTTPS 主实例加 HTTP 临时实例会生成仅允许安全协议的标志，并在采集前拒绝临时实例工厂。后续精确头部复审还发现三个边界遗漏：`ReconcileLibrary.yml` 未将显式仓库 `QB_ALLOW_INSECURE_HTTP` 或 `REQUEST_TIMEOUT` 值暴露给生成器，且主实例和 adhoc 工厂都未将生成的 `REQUEST_TIMEOUT` 传给 `QBittorrentClient`。策略遗漏会静默覆盖运维人员的仅安全协议选择；超时遗漏会令一个可达的 qB 请求不受约束，或将已配置的上限静默替换为默认值。

## 修复

服务现在从 `QB_URL_ADHOC` 返回带标签的主实例和可选 ad hoc 客户端工厂；可选 ad hoc 凭据为空时回退到主实例凭据。每个工厂的构造/登录以及后续 qB 读取均按实例隔离，因此一个失败会作为带实例标签的错误返回，而不会阻止成功实例推进记录。观测按分类和条目增量合并，两个实例共有的 hash 让 `completed` 优先于 `downloading`；只有所有适用的已配置实例/分类/条目读取均成功后才允许缺失状态推断，任何不完整读取后都不会把未观测记录标记为 `stalled` 或 `failed`。

对账工作流现将可选 ad hoc 输入及仓库 Variable `QB_VERIFY_TLS`、`QB_ALLOW_INSECURE_HTTP` 和 `REQUEST_TIMEOUT` 传给配置生成器。生成的配置仅在任一已配置 qB URL 显式使用纯 HTTP 时允许 HTTP，而显式 `QB_ALLOW_INSECURE_HTTP=False` 仍具有最高优先级；它也会默认保持 TLS 验证，并将显式 `QB_VERIFY_TLS=False` 传给两个 qB 客户端以支持自签名 HTTPS 端点。两个带标签的 qB 客户端工厂现在都传递 `REQUEST_TIMEOUT`，因此登录和种子列表请求会获得运维人员配置的上限（或工作流的 30 秒默认值）。这使 HTTPS 主实例与 HTTP 临时实例可以共存，而不会降低仅 HTTPS 部署的安全性，也不会令任一对账客户端失去超时上限。CLI 原本已通过 `ReconcileOptions` 传递默认分类；其运维文档现明确多实例覆盖、部分读取处理和对应退出码。无需变更 D1 schema 或所有权契约：`AcquisitionOutcome` 仍是 D1 canonical，所有权轮次仍只消费已经对账的 outcome 状态。

## 副作用

不可用的可选 ad hoc 端点现在会延迟缺失分类，而不是冒险写入错误的终态 `failed`。这是刻意保守的策略：CLI 会以记录的读取错误退出 `2`，运维人员可恢复覆盖后重试。两个实例共有的 hash 只计一次；`completed` 胜出，避免重复但较旧的 downloading 观测使 outcome 倒退。

## 后续工作

- [x] 按 [#289](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/289) 实施并验证限定范围内的修复。
- [x] 将双语占位文档补全为根因与修复记录。
- [x] 推送修复并链接开放的 PR [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311)。
- [ ] 在审查批准后合并 PR [#311](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/311)。
