# BFR-042：测试选择器纳入有行为含义的字符串变更

**状态：** Fixed
**日期：** 2026-09-19
**修复日期：** 2026-09-21
**严重性：** Medium (P2)
**审计项：** B06
**影响位置：** `scripts/ci/select_tests.py`
**跟踪 Issue：** [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288)
**英文版本：** [English](BFR-042-ci-semantic-string-selection.md)

## 症状

在具有 Git 基线的选择性 PR 或功能分支 push 中，运行时字符串字面量的变更可能让
Python 源文件完全退出影响分析。例如，状态比较从 `"committed"` 改为 `"failed"`
后，选择器会漏选导入该模块的测试和匹配的领域保护测试。

## 根因

`_StringConstantStripper` 在比较基线和工作树 AST 签名之前，把每个字符串类型的
`ast.Constant` 都替换成同一个哨兵值。因此状态值、SQL 语句、正则表达式、URL、
错误消息和配置键会被判定为无差异。随后选择器在反向依赖遍历和 `IMPACT_RULES`
之前应用 `docstring_only` 分类，导致这些保护机制永远看不到已变更路径。

## 修复

以 `_DocstringStripper` 替代宽泛的字符串归一化器。它只移除模块、类、同步函数和
异步函数体中的第一个字符串表达式——这是 Python 识别为文档字符串的 AST 位置——
并在签名中保留所有运行时字符串常量。因此，有语义的纯字符串变更仍会留在 `changed`
中，进入导入图遍历和适用的领域影响规则；真正只改文档字符串的变更仍可避免不必要的
完整测试。

## 验证

`tests/unit/test_select_tests.py` 现在验证：

- 模块、类和函数文档字符串的独立变更仍符合这个狭义优化；
- 状态比较、SQL、正则和配置键变更不会归类为 docstring-only；以及
- 每一类语义变更都会选中导入测试，并进入 `db-d1-rollback` 领域规则。

修复后，聚焦的选择器测试套件通过。回归测试使用临时源码树，且只 mock `git show`
取得基线 blob 的操作；选择器的 AST、导入图和领域规则行为均为真实执行。

## 副作用

以前被误认为只改文档字符串的字符串变更，现在可能会选择更多测试；这是预期的保守
CI 行为。不会改变生产运行时、数据库 schema、工作流配置或外部服务行为。

## 后续工作

- [x] 实施并验证 [#288](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/288) 跟踪的限定修复。
- [x] 将预留文档替换为完整的双语根因与修复记录。
- [x] **PR 创建后的后续工作：** 修复 PR [#309](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/309)。
