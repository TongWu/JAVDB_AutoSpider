# BFR-041：Rust UTF-8 字节截断触发 panic

**状态：** Fixed — [PR #305](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/305) 已开启
**日期：** 2026-09-19
**修复日期：** 2026-09-21
**严重性：** High (P1)
**审计项：** B05
**影响位置：** `javdb/rust_core/src/scraper/common.rs`、`javdb/rust_core/src/scraper/tag_parser.rs`、`javdb/rust_core/src/scraper/index_parser.rs`
**跟踪 Issue：** [#287](https://github.com/TongWu/JAVDB_AutoSpider_CICD/issues/287)
**英文版本：** [English](BFR-041-rust-utf8-prefix-panic.md)

## 症状

有效 HTML 中的多字节字符若从受限检查长度前一个字节开始，会触发 PyO3 `PanicException`。审计确认的原生路径为：`detect_page_type` 在 3000 和 50000 字节、`parse_tag_page` 在 3000 和 5000 字节；`parse_category_page` 会暴露检测器的 panic，而 `parse_top_page` 还有一个额外的不安全 5000 字节前缀。`PanicException` 继承自 `BaseException`，因此普通 Python `except Exception` 无法捕获。

## 根因

Rust 解析器直接使用了 `&html_content[..3000]` 一类字符串切片。Rust 字符串索引是字节偏移且必须落在 UTF-8 字符边界上；边界若落在中文或日文字符内部，就会在解析正常返回前触发 panic。

## 修复

新增 `bounded_prefix`：保留既有的字节上限，但在上限不是字符边界时回退到前一个 UTF-8 字符边界。该辅助函数现在覆盖两个检测器前缀、两个 tag URL 提取前缀以及 top 页面周期前缀；公开的 PyO3 入口和结果形状保持不变。这是仅针对原生安全性的修复：保持 ADR-041 的 Rust 优先、形状契约 fallback 策略，不恢复 Python/Rust 值一致性。

## 验证

- RED：在修复前编译的扩展上执行 `pytest tests/unit/test_rust_utf8_prefix_safety.py -q`，四个审计用例均以 `PanicException: byte index ... is not a char boundary` 失败；category 和 top 入口测试也分别复现对应路径。
- GREEN：执行 `maturin develop --release` 重建扩展，再执行 `pytest tests/unit/test_rust_utf8_prefix_safety.py tests/unit/test_rust_movie_index_entry.py tests/unit/test_fallback_shape.py -q`，19 项测试全部通过，其中包含两个伪造模块／原生身份负向控制。验证进程输出 `RUST_PARSERS_AVAILABLE=True` 和本工作树的 `javdb/rust_core/python/javdb/rust_core.abi3.so` 路径，证明运行的是编译扩展而不是 Python fallback。
- `cargo test --manifest-path javdb/rust_core/Cargo.toml` 通过 56 项 Rust 测试；`git diff --check` 无输出；解析器扫描未发现残留的直接 `&html_content[..3000|5000|50000]` 切片。

## 副作用

如果字节上限会切断多字节字符，检查范围现在会在该不完整字符之前结束；对于三字节 UTF-8 字符，最多会少检查两个字节。这是唯一有意的语义变化：它在不产生无效字符串切片的前提下保留有界检查；ASCII 和短输入对照保持既有结果。

## 后续工作

- [x] **修复 PR：** [#305](https://github.com/TongWu/JAVDB_AutoSpider_CICD/pull/305)。发布登记已完成，没有待完成的代码修复。
