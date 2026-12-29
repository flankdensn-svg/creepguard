# REAL_OPENSOURCE · 真实原包索引

[清单](MANIFEST.json)仅将三份 `.epro2` 原包列为 `PARSER_REGRESSION`。许可和原理图筛查沿用任务提供的记录，上游提交号未提供。用 SHA-256 和字节数锁定内容。`.epro` 待转换项和许可未核实的排除项不参与下载。目标 4 的真实隔离 `.eprj3` 当前为 **0 / 3**。

在仓库根目录运行 `python benchmarks/real_projects/fetch_real.py --verify-only` 可离线核对已忽略的 `cache/`，不创建目录或写文件。去掉 `--verify-only` 才会下载缺失项。已有文件失配时退出 `1`，保留现场。禁止提交原包、改扩展名或用槽数推断存在隔离案例。

缓存核验只证明文件与清单一致。实际解析回归用例见 [test_m2_parser.py](../../tests/test_m2_parser.py)，M7 验收范围见 [ACCEPTANCE.md](../../ACCEPTANCE.md)。
