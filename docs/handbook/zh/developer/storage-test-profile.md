# 贴近生产存储语义的测试配置

离线 [ADR-058](../../../design/ADR-058-Production-Storage-Test-Profile/ADR-058-production-storage-test-profile.zh.md) 配置覆盖共享单元测试 SQLite 夹具无法表达的存储行为。它在三个物理独立的临时数据库中使用模拟数据，以 D1 迁移为结构权威。不需要凭据、生产数据库、Rust 扩展或网络。首先安装 `requirements.txt` 中的常规开发依赖。

## 本地运行

```bash
# 快速契约、真实生产调用与已知缺陷探针
python -m pytest tests/storage_profile -m 'not storage_extended' -ra

# 更大的确定性批次与故障矩阵
python -m pytest tests/storage_profile -m storage_extended -ra

# 展示三个已跟踪生产缺陷的原始不变量失败
python -m pytest tests/storage_profile/test_audit_scenarios.py --runxfail -ra
```

默认 pytest 选项排除 `storage_extended`；显式 `-m storage_extended` 覆盖该选择。已有单元测试夹具保持不变。`.github/workflows/storage-profile.yml` 在相关 PR/push 上运行快速场景，测试步骤限时三分钟；每周及手动派发运行扩展场景，限时十分钟。依赖安装在十五分钟的任务总时限内单独预留预算。这些是上限，不是 runner 总延迟保证。发布到公共镜像时，`.publish-config.yml` 会移除每周计划；手动和相关 PR/push 检查仍然可用。

## 支持的语义

| 接口 | 行为 |
| --- | --- |
| 路由 | 显式 history/reports/operations 名称、物理分库；未知数据库或缺失表失败 |
| 单个请求 | 确认前持久化，另一个连接可读；调用方 rollback 无法撤销 |
| 批次 | 单库、单块内原子执行；每块上限可设为 1..50（默认 50）；后续块失败不撤销已完成块 |
| 结果 | 生产 D1Cursor 字典行、changes/last-row-id 元数据；空查询不返回行 |
| 故障 | 一次性执行前和持久化后回调，按逻辑库和 SQL 片段过滤 |
| 调度 | 调用方命名控制点、有界 Events/Barriers；不靠 sleep 制造竞态 |

拒绝显式事务/ATTACH SQL 和可写 PRAGMA。`commit()` 和 `rollback()` 不提供更大范围的事务。未支持的策略/缓冲参数明确失败。替身只是测试依赖，不能选为生产后端。

## 结构权威与扩展

`tests/storage_profile/schema.py` 是覆盖清单。它从维护中的 D1 `2026_05_13_session_id_to_text_{history,reports,operations}.sql` 提取指定 CREATE TABLE/INDEX，将重建目标改为最终表名，忽略历史 DML 和退役审计表，然后原样执行 reports 事件主干、CommittedAt 和 BFR-047 摘要幂等迁移。不包含从 SQLite 初始化复制的列定义。

支持范围包括 history/pending 表；ReportSessions、ReportMovies 和会话统计；DedupRecords、PikpakHistory 和 InventoryAlignNoExactMatch；PipelineEvent、EventConsumerCursor、RunEventSummary 和 RunEventSummaryAppliedEvent。这不是完整生产结构或历史升级演练。测试新仓库前，先将表和影响它的后续迁移纳入清单，并保留对应结构断言。不要通过复制本地 SQLite 初始化补列。

## 编写故障场景

```python
from tests.storage_profile.controls import InjectedFailure


def fail_cursor(**context):
    raise InjectedFailure("cursor progress unavailable")


def test_projection_boundary(profile):
    profile.controls.once(
        "before_execute", fail_cursor,
        logical_db="reports", sql_contains="INSERT INTO EventConsumerCursor",
    )
    # 调用真实消费者/仓库，然后通过新连接断言已持久化的数据，
    # 不要只检查对 mock 的调用。
```

直接注入仓库时使用 `profile` 夹具；需要真实 `get_db` 路由和上下文管理时使用 `routed_profile`，仅替换 D1 连接构造。可在文件操作接缝安装 `profile.controls.hit("before_rotation", logical_db="history")`，显式排列快照、追加和轮转顺序。B03 探针使用这种显式交错；适配器契约另用有界 Events 验证真实线程观察者。

## 已知缺陷与断言

| 探针 | 分类 | 期望不变量 |
| --- | --- | --- |
| B09 / [#291](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/291) | 权威 pending/会话状态 | 通过 history 删除 pending，更新 reports 会话 |
| B11 / [#293](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/293) | 增量投影 | 游标失败后重试，每个事件只计数一次 |
| B03 / [#285](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/285) | 守护权威提交的诊断日志 | 已完成追加在轮转后保留，真实恢复门卫继续阻塞 |

起始主线版本尚未修复这些缺陷：当时仅这三个探针采用关联 Issue 的严格 xfail 标记和专用不变量异常类型，`--runxfail` 可展示真实缺陷。初始化错误、超时和无关异常正常失败。未注入故障/交错的正向对照通过。对应生产修复落地后应移除标记：意外通过会让 CI 失败。如果修复改变接缝，按其同步契约调整调度，同时保留原始失败不变量和因果证据。三个缺陷现均已修复，因此所有探针都不再带标记，作为普通回归测试运行。B09 与 B11 的原始场景保持不变。B03 的调度已调整：轮转接缝处压缩器持有 outbox 锁时，另一线程的真实追加必须等待该锁；未串行化的接缝仍会复现追加丢失。不得添加宽泛 xfail 或将初始化错误视为已知缺陷。

## 能力边界

本配置不能证明 Cloudflare 服务行为、HTTP 重试、JSON 数值转换、生产结构一致性、传输时序或完整 D1AccessPort 缓冲/恢复策略。SQLite 仅在请求边界内提供 SQL 执行，不存在跨库事务。真实 D1 契约检查和备份恢复演练仍是独立工作。
