# 原生解析器属性测试语料

ADR-059 语料通过六个公开解析入口执行编译后的 `javdb.rust_core` PyO3 扩展。
它针对有效 Unicode 与有界 HTML 输入族检查无 panic 和公开结果结构契约，
不比较 Rust 与尽力而为 Python 回退的值。

## 构建并绑定 wheel

从待测源码构建唯一 wheel，强制安装该精确文件，并导出其身份：

```bash
mkdir -p .native-parser/wheels
python -m maturin build --release \
  --manifest-path javdb/rust_core/Cargo.toml \
  --out .native-parser/wheels
python -m pip install --force-reinstall --no-deps \
  .native-parser/wheels/javdb_rust_core-*.whl
export JAVDB_NATIVE_WHEEL_PATH="$PWD/$(find .native-parser/wheels -name '*.whl' -print -quit)"
export JAVDB_NATIVE_WHEEL_SHA256="$(python -c 'import hashlib, os, pathlib; print(hashlib.sha256(pathlib.Path(os.environ["JAVDB_NATIVE_WHEEL_PATH"]).read_bytes()).hexdigest())')"
```

驱动器会拒绝 wheel 缺失或摘要不符、回退/源码模块、伪造模块或可调用对象、
非扩展加载器、同版本陈旧安装，以及与具名 wheel 内原生载荷字节不一致的已安装扩展。
较长运行前可先只执行来源检查：

```bash
python scripts/ci/run_native_parser_property_corpus.py \
  --probe-only \
  --report .native-parser/probe/report.json
```

## 运行确定性 profile

默认 seed 为 `590298`。拉取请求 profile 每个输入族最多生成 500 个样例；
定时 profile 最多生成 5,000 个。两者都设置 `deadline=None`、启用缩减、
一次只报告一个缺陷，并让六个输入族覆盖全部六个入口。

```bash
python scripts/ci/run_native_parser_property_corpus.py \
  --profile pr \
  --seed 590298 \
  --report .native-parser/pr/report.json

python scripts/ci/run_native_parser_property_corpus.py \
  --profile scheduled \
  --seed 590298 \
  --report .native-parser/scheduled/report.json
```

驱动器会清除环境中的 pytest 选项、禁用插件自动加载，并使用
`--confcutdir=tests/native`，因此仓库级自动 fixture 无法改变原生语料。
普通 pytest 运行会排除 `native_property` marker；该 profile 由专用工作流负责。

## 保留证据与回放

固定 Hypothesis seed 会禁用其样例数据库。因此复现依赖保留的产物，而不是
`.hypothesis/examples`。失败时驱动器保留：

- `failing-input.json`，在缩减过程中持续覆盖，最终保留最后的最小 UTF-8 样例；
- `pytest.log`，包含 Hypothesis 6.168.0 输出的版本绑定
  `@reproduce_failure` blob；
- `junit.xml` 与 `report.json`，包含 wheel 和已安装扩展摘要、加载器、seed、
  profile、依赖版本、耗时、输入摘要及各入口调用数。

可针对任一明确绑定的 wheel 回放可移植 JSON 输入：

```bash
python scripts/ci/run_native_parser_property_corpus.py \
  --profile pr \
  --replay .native-parser/pr/failing-input.json \
  --report .native-parser/replay/report.json
```

Hypothesis 重放 blob 与固定的 Hypothesis 版本绑定，其优先级低于 JSON 回放。
应将 JSON、日志、元数据和 wheel 一并保留。当最小失败代表长期回归时，
在删除旧 CI 产物前将其提升为显式样例。

## CI 覆盖与限制

`.github/workflows/native-parser-property-corpus.yml` 对相关拉取请求与 main 推送
运行 PR profile，并通过每周定时或手动选择运行 scheduled profile。它先证明隔离的
无 wheel 环境与注入的源码/伪造模块会被拒绝，再执行正向原生探针；即使失败，
也会上传具名 wheel 与全部语料证据。

语料只接受有效 Python `str` 输入，覆盖 Unicode 字节边界、ASCII 对照、截断、
编码属性、缺失节点和重复节点。它不模糊测试任意字节，不抓取线上站点数据，
不证明提取语义正确，不要求精确数量/顺序/文本，不比较回退与 Rust，
也不保证在进程崩溃或 CI 超时后完成缩减。
