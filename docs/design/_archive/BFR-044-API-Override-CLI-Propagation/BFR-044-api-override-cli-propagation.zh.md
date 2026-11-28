# BFR-044：API 保存的配置覆盖未传递给 CLI 子进程

**状态：** 已修复 — [PR #314](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/314) 候选已在本地验证；等待评审与合并
**日期：** 2026-09-19
**严重性：** Medium (P2)
**审计项：** B08
**影响位置：** `apps/api/services/config_service.py`、`apps/api/services/task_service.py`、`apps/api/services/system_service.py`、`javdb/infra/api_config_store.py`、`javdb/infra/config.py`、`javdb/spider/fetch/session.py`
**跟踪 Issue：** [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290)
**英文版本：** [English](BFR-044-api-override-cli-propagation.md)

## 症状

API 保存覆盖配置后会返回成功，且 API 配置读取到新的合成 `QB_URL`；但中心
accessor 和隔离的 Python 子进程仍读取旧的 `config.py` 值。 `_spawn_job` 也没有
提供配置来源契约。该问题仅针对 Python 本地执行，未证明独立 Worker 后端受影响。

## 根因

`update_config_payload()` 有意采用稀疏 store 写入，避免重新生成 `config.py`
并抹掉 `CONFIG_MAP` 之外的字段。API 的读取路径会合并该 store，但
`javdb.infra.config.cfg()` 只读取已导入的 `config.py`。每个启动的 CLI 都是新的
解释器，因此不能继承 API 进程注册的 provider 或其合并结果。

## 修复

- store 现采用带版本的显式覆盖封套（`version`、`overrides` 以及可选的
  `legacy`）。只有进程显式提供 `JAVDB_API_CONFIG_STORE_PATH` 时，`cfg()` 才会
  读取 `overrides` 并将其置于 `config.py` 之前。这把 store 优先级限制在 API
  启动的 Python 任务；API 认证和手工启动的 CLI 保持既有文档中的来源顺序。下一次
  稀疏写入会把无版本的密集旧文件确定性地隔离到 `legacy`；只有该请求显式变更的字段
  才会成为活动覆盖。这是对含义不明确的旧覆盖效果的保守放弃，而非丢弃已存值：旧条目
  仍被保留，但不再在子进程中静默遮蔽 `config.py`。已存在但不受支持的 `version`
  既不会被解释为旧版，也不会被重写：`build_api_child_env()` 会在 `Popen` 前抛出已脱敏的
  `UnsupportedStoreVersionError`，显式选择加入的子进程也会抛出相同错误，而不是回退到
  `config.py` 或默认值。写入同样会拒绝该文件并保持其字节不变。API 启动仅对 `legacy` 中已声明的
  认证键（`API_SECRET_KEY`、管理员/只读用户名、密码及密码哈希）保留只读回退；不会把
  它们或无关的密集值提升为子进程覆盖。这些受支持认证键的加密值使用与子进程配置相同的
  Fernet 密钥解密；无效密钥材料或密文会失败关闭。真正不存在的显式 store 仍按文档
  允许稀疏 store 回退；但一旦所选路径存在，操作系统读取失败、无效 JSON、顶层不是映射，
  或 version-1 中已出现的 `overrides` 或 `legacy` 成员不是映射，都属于损坏
  store：父进程与显式选择加入的子进程都会在读取 `config.py` 或默认值前抛出同一个
  已脱敏的稳定错误，且两个读取器均不改变其字节。
- `_spawn_job()`、公开 `POST /api/jobs/spider` 启动器及健康检查/login CLI 启动器只传递
  `JAVDB_API_CONFIG_STORE_PATH`，绝不传递合并配置或密钥值。 `save_store()` 原子写入该来源并设为仅所有者权限（`0600`）。一个仅所有者
  的跨进程锁覆盖配置更新、直接保存 cookie 与子进程刷新所执行的完整读-改-写事务，
  从而避免稀疏更新丢失。POSIX 使用 `flock`，Windows 使用 `msvcrt` 字节范围锁；
  两种原语都不可用的主机会失败关闭，避免丢失更新。跨进程回归会确认第二个写者在第一个写者持锁时尝试获取锁，
  且移除锁的消融会丢失更新。非空 `SECRETS_ENCRYPTION_KEY` 无效时，只会拒绝本请求新
  增或替换的敏感字段。进行无关的稀疏写入时，已有明文、旧版条目以及无法解密的加密值
  都会保留；不透明密文不会被丢弃或重新加密。加密分类取决于 `enc` 键是否存在，
  而不是其真值；因此格式错误的假值 payload 会在无关的稀疏写入中保持不透明和字节
  精确，不会被清洗成可读取值。
- API 启动的并行子进程刷新 JavDB 会话时，协调器通过两个写入入口持久化已接受的
  cookie：`persist_refreshed_cookie_to_config_file()` 经 `update_config_file()`
  原子更新 `config.py`，随后在设置了显式 store 路径时由
  `synchronize_explicit_session_cookie()` 更新显式 store。配置了
  `LOGIN_VERIFICATION_URLS` 时，只有固定页验证成功后 cookie 才被接受；验证失败会清除
  当前运行处理器，且绝不持久化被拒绝的 cookie，因此后续子进程无法在已修复的
  `config.py` 之前重新读取它。未配置验证页时，协调器沿用信任登录响应的兼容行为。`apps.cli.login` 不受协调器管理：即使以显式 store 路径启动，它也只更新
  `config.py` 并尽力发布登录状态，因此不会更新 store 中保存的 cookie。已路由的
  `POST /api/login/refresh` 会自行通过 `update_config_payload()` 写入 store。若允许的覆盖持久化尝试失败，成功登录会记录不含密钥的诊断，仍为当前
  运行安装并返回新 cookie，并保留既有的 `config.py` 更新/直接 cookie 回退。
- 子进程会在其进程生命周期内缓存首次成功解析的覆盖快照。因此关联的 `cfg()` 调用
  使用同一代 store；当没有应用层 provider 时，其 core runtime-config accessor 也使用
  同一快照，因此延迟 cookie 同步不会安装实时 provider 或混用之后 store 版本的网络设置；
  后续任务会启动新进程并读取之后的版本。
- 回归测试通过真实 API service 保存合成覆盖，并启动使用 `cfg()` 的新 Python
  子进程。它证明未来版本 store 会阻断父进程启动和真实子进程消费，既不暴露已存值也不修改
  源字节；真正无版本的密集 store 仍会安全隔离并回退到 `config.py`。它同时证明脱敏未变更的
  密钥不会持久化，未修改的字段和自定义的 `config.py` 字段仍可读取，有效加密密钥可让新子进程读取
  敏感值，不存在的 store 仍允许回退，而存在但截断、不可读或结构无效的 store 会阻断父进程启动和
  真实子进程消费，既不改动源字节也不泄露已存值。它还覆盖使用有效 Fernet 密钥的每种
  格式错误假值加密 payload，证明无关稀疏保存会不透明地保留该项，且下一个真实子进程仍
  会失败关闭；无效密钥会在确认前失败，且任务命令、环境及元数据不含已保存的密钥。

## 副作用

只有显式选择加入的子进程才会在同名 `config.py` 值之前看到 API 管理的值。这保留
API 认证的 `env > config.py > override store > default` 顺序；本修复不改变
D1/SQLite 路由、不重新生成 `config.py`、不改变 Worker 后端，也不修改 API 响应
脱敏。非空但无效的加密密钥现在会阻止敏感字段保存，不会确认子进程无法解密的值；
也不会令无关保存擦除现有不透明密文。缺失例外被刻意限制为所选 store 不存在；存在但
不可读、JSON 无效、非映射，或 version-1 结构无效的 store 永不回退到 `config.py` 或默认值。只要存在 `enc` 键，
即使 payload 为假值也绝不会被当作明文。
API 启动的子进程中由协调器管理的登录，只要 store 写入成功，就不再把过期 cookie 留在 store 中，从而不再在
下一个子进程里遮蔽已刷新的 `config.py` 值。store 写入失败时只记录错误，当前运行继续使用刷新后的 cookie；
之后的子进程仍可能先读到 store 中的过期 cookie，而不是已刷新的 `config.py` 值。

## 后续工作

- [x] 验证 [#290](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/290) 限定范围内 Python 修复的损坏/不可读 store 与假值 `enc` 修正。
- [x] 已发布修复至 [PR #314](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/314)；仍等待评审与合并。
- [ ] 如将独立 Worker 配置模型纳入范围，再协调其派发路径。

## 相关工作

[#283](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/283) / BFR-037
负责只读配置响应的脱敏。本修复刻意不扩展 `SENSITIVE_KEYS`、不修改
`mask_config()`、也不改变路由授权；后续整合 #283 补丁时应审查共享的
`config_service.py` 上下文，而不是盲目 cherry-pick。
