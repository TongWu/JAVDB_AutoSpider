# ADR-059：原生解析器 Unicode 与属性测试语料

**状态：** Accepted — 已授权实施
**日期：** 2026-09-22
**审计建议：** E02
**跟踪 Issue：** [#298](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/298)
**D1 写入分类：** n/a — 测试输入及产物仅存在于本地/CI，不执行存储写入
**关联实施计划：** [IMP-ADR059-01](IMP-ADR059-01-native-parser-property-corpus.md)
**关联修复：** [BFR-041](../_archive/BFR-041-Rust-UTF8-Prefix-Panic/BFR-041-rust-utf8-prefix-panic.zh.md) / [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287)
**英文版本：** [English](ADR-059-native-parser-property-corpus.md)

## 背景

生产解析器是编译后的 PyO3 扩展 `javdb.rust_core`。现有 fixture 覆盖了示例，
而 ADR-041 已明确将纯 Python 镜像降级为尽力而为、仅受结构契约约束的回退。
两者都没有系统地在解析器字节前缀边界附近生成有效 Unicode 与 HTML。

审计项 B05 发现在多字节码点跨越 3,000、5,000 或 50,000 字节偏移时，
原生扩展会发生四种可复现 panic。输入是有效 Unicode；ASCII 对照可正常返回。
BFR-041 负责生产修复，本 ADR 负责持久测试档案，在修复落地后防止同类原生边界
故障再次出现。

语料必须证明实际执行了编译扩展。仅导入 `javdb.parsing` 不足以证明这一点，
因为该 facade 可能静默选择尽力而为的 Python 回退。名为 `javdb.rust_core` 的
Python mock 同样不属于原生覆盖。因此，没有 wheel 身份信息的通过结果无效。

## 决策

在 Python/PyO3 边界采用确定性的 Hypothesis 属性语料。测试直接导入
`javdb.rust_core`，在收集前验证原生来源，调用其公开解析入口，并只断言无 panic
与公开结果结构不变量，绝不比较 Python 与 Rust 的值。

### D1. 测试部署边界，而不只测试 Rust 内部

语料调用以下已编译公开入口：

- `detect_page_type`
- `parse_index_page`
- `parse_detail_page`
- `parse_category_page`
- `parse_top_page`
- `parse_tag_page`

该边界覆盖 Python 字符串转换、PyO3 参数处理、Rust 解析以及 PyO3 结果转换。
Rust 单元测试仍然有价值，但不能替代该契约。

### D2. 生成有效且有界的输入族

Hypothesis 从以下输入族组合有效 Python `str`：

- 将二、三、四字节 Unicode 码点放在 3,000、5,000 和 50,000 字节检查边界
  之前、跨越边界或之后；
- 对代表性的索引、详情、分类、榜单与标签 HTML 片段生成截断但字符串仍有效的前缀；
- 百分号编码 URL 与 HTML 实体编码属性值；
- 缺失节点以及重复的影片、元数据、标签、演员和磁力节点；
- 相同尺寸和结构位置上的纯 ASCII 对照。

输入保持确定性且不含凭据，不使用抓取或线上站点数据。除生成案例外，四个 B05
最小跨界案例会作为永久显式样例保存，因此清理 Hypothesis 缓存不会删除原始回归。

### D3. 只断言安全与公开结构

每个生成输入都必须在无原生 panic 的情况下返回。结果必须公开调用方依赖的类型
和属性：检测器返回字符串；页面结果公开布尔、字符串以及列表/字典集合；条目公开
文档约定的字符串/列表字段；详情结果保留公开 legacy 访问器与有类型的集合字段。

语料不断言与纯 Python 回退的语义相等、精确影片数量、提取文本、顺序或规范化。
这些断言会重新引入 ADR-041 已移除的值一致性维护契约。

### D4. 将原生来源设为硬门禁

运行任何属性前，测试驱动器必须：

1. 要求构建/安装步骤提供 wheel 路径与预期 SHA-256；
2. 重新计算并匹配 wheel 摘要；
3. 直接导入 `javdb.rust_core`；
4. 要求已加载模块使用 `importlib.machinery.ExtensionFileLoader` 与平台扩展后缀；
5. 将已加载扩展的 SHA-256 与 wheel 中的原生载荷逐字节摘要比对，并验证六个入口是绑定到该模块的原生函数；
6. 输出机器可读的 wheel 路径、wheel SHA-256、扩展路径、加载器类型、profile、
   seed 与 Hypothesis 版本。

缺少 wheel、Python 回退、源代码模块和 mock 都必须在语料执行前失败。CI 以显式
负向门禁证明未安装扩展的回退环境与注入的 Python mock 都会被拒绝。

### D5. 使用可回放 profile 并保留缩减产物

拉取请求 profile 使用固定 seed 与有界样例数，目标是在自托管 ARM64 runner 上
约 30 秒完成。定时 profile 使用同一确定性生成器与更大样例数，目标约五分钟完成。
两者都禁用单样例时间截止，避免 runner 负载把正确解析变成不稳定失败。

Hypothesis 缩减保持启用，关闭多缺陷并行报告以保留单个可解释的最小失败。
固定 seed 会禁用 Hypothesis 样例数据库，因此不依赖该数据库：驱动器保留精确
UTF-8 失败输入 JSON、最终缩减重放产生的输入、pytest 日志中的重放 blob 及元数据。
使用 `--replay` 可直接重放 JSON；也可用相同源码、依赖版本、profile 和 seed
重新生成语料。`print_blob=True` 保留版本绑定的重放信息；永久回归提升为显式样例。
PyO3 PanicException 转换为带原始原因的断言失败，使 Hypothesis 能够缩减；进程
崩溃或 CI 超时仍然判定失败，但无法承诺缩减。
测试通过 `--confcutdir` 与项目级自动 fixture 隔离，并在同一进程中校验和调用原生模块。

预算只约束测试执行，不包含 wheel 编译或依赖安装。测试输出测得时长，runner 性能
变化时可有意识地调整样例数。

### D6. 保持 BFR-041 的独立所有权

ADR-059 不关闭 #287，也不把 BFR-041 标记为已修复。其精确边界样例在易受攻击的
原生源码上预期为 RED，只有包含 BFR-041 修复时才为 GREEN。交付必须在该修复进入
`main` 后进行，或在包含独立评审 BFR 变更的候选版本上验证。源码有效的 RED/GREEN
记录必须说明两侧使用的精确源码提交与 wheel 摘要。

## 考虑过的替代方案

### 仅使用 Rust `proptest` 语料

不作为主 profile。它速度快且接近实现，但会绕过生产 Python 调用方使用的 PyO3
转换和加载器边界，也不能证明 CI 安装了预期 wheel。

### 仅使用示例 fixture

不采用。固定回归对 B05 很必要，但仅靠样例无法系统改变 Unicode 宽度、字节位置、
截断、编码和节点数量，也不能对新故障进行缩减。

### Python/Rust 差分测试

不采用。ADR-041 将回退定义为尽力而为；值相等不是公开契约。差分断言会重建
ADR-041 有意删除的维护锁步。

## 影响

### 正面影响

- 通过实际 Python API 执行生产编译解析器路径。
- 边界故障具备确定性、可缩减、可回放能力，并可归因到精确 wheel。
- 已知 B05 案例永久可见，生成案例继续探索邻近有效输入。
- 回退或 mock 替换无法产生虚假的绿色结果。

### 负面影响

- 贡献者需要编译 wheel 才能在本地运行该 profile。
- 除 wheel 设置时间外，定时 profile 还消耗约五分钟 runner 测试时间。
- Hypothesis 与失败产物增加一个测试依赖和 CI 配置。

### 风险与缓解

- **运行时漂移：** 记录实际耗时；只调整样例数，保留相同生成器与不变量。
- **CI 失败不可回放：** 一并发布 seed、profile、依赖版本、wheel 身份与
  精确失败输入和重放日志。
- **虚假原生声明：** wheel 来源缺失/不匹配、非扩展加载器、源代码 mock 和
  facade/回退导入均直接失败。
- **陈旧构建缓存：** wheel 缓存键绑定 Rust 源码/清单、maturin 元数据与包布局输入，
  以及 composite 构建配方；绑定范围扩大时递增键版本，并以单元测试固定该契约。
- **与 BFR-041 范围冲突：** 其源码修复、BFR 状态和 Issue 关闭仍归 #287；
  ADR-059 只交付独立持久语料。

## 实施路线

| 阶段 | IMP | 交付 | 延后 |
| --- | --- | --- | --- |
| Phase 1 — 原生语料 | [IMP-ADR059-01](IMP-ADR059-01-native-parser-property-corpus.md) | Hypothesis 依赖；来源门禁与元数据报告；显式 B05 样例；生成式公开结构语料；PR 与定时 CI profile；回退/mock 负向门禁；双语回放手册 | 超出公开结构的解析器语义属性；线上站点语料；Python/Rust 值一致性 |

## 参考

- [Issue #298](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/298)
- [BFR-041](../_archive/BFR-041-Rust-UTF8-Prefix-Panic/BFR-041-rust-utf8-prefix-panic.zh.md)
- [ADR-041 — Rust 核心回退策略](../_archive/ADR-041-Rust-Fallback-Policy/ADR-041-rust-fallback-policy.zh.md)
- [ADR-037 — 确定性流水线测试驱动器](../_archive/ADR-037-Pipeline-Test-Harness/ADR-037-deterministic-pipeline-test-harness.zh.md)

## 状态记录

- 2026-09-19：从审计建议 E02 预留编号；未接受任何设计。
- 2026-09-22：接受确定性 Python/PyO3 边界语料、原生来源门禁、回放/产物契约，
  以及有界的 PR/定时 profile。
- 2026-09-22：已在 Issue 分支实现已接受的语料、专用 CI 与双语回放指南。
  在集成前，ADR 状态仍保持 Accepted。
- 2026-09-22：审查发现仅有 payload 来源校验仍可能接受自洽的陈旧 wheel，
  因而将缓存键绑定到 maturin 元数据、包布局和 composite 构建配方。
