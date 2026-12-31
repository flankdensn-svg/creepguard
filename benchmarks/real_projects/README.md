# REAL_OPENSOURCE · 真实原包索引

[清单](MANIFEST.json)将两组证据分开记录。

- `projects` 中的 3 份 `.epro2` 只用于 `PARSER_REGRESSION`。上游提交号未提供，按 SHA-256 和字节数锁定内容，不计入 G4。
- `goal4_real_isolated_eprj3` 对应 **3 / 3** 份外部 GPL-3.0 隔离工程。V2 `.epro` 经嘉立创 EDA 专业版 V4.1.148 转存为 `.eprj3`，已有软件 E3 实机记录。XDS110 有局部开槽与完整带拒改两个工况，半桥和 50W 辅助电源均拒改。原件、转存工程、Gerber 及证据产物留在仓库外，不提交到本 MIT 仓库。

在仓库根目录运行 `python benchmarks/verify_all.py --real-eprj3-dir "<外部转存目录>" --json`。脚本按板 UUID 核对工程，仅在仓库外的临时副本中写入并回滚 XDS110，另两板只读复核修复清单。省略目录时 `goal4_local_verification` 为 `EXTERNAL_NOT_PROVIDED`。本地复算不重新运行客户端 DRC。

在仓库根目录运行 `python benchmarks/real_projects/fetch_real.py --verify-only` 可离线核对已忽略的 `cache/`，不创建目录或写文件。去掉 `--verify-only` 才会下载缺失项。已有文件失配时退出 `1`，保留现场。禁止提交原包、改扩展名或用槽数推断存在隔离案例。

缓存核验只证明文件与清单一致。实际解析回归用例见 [test_m2_parser.py](../../tests/test_m2_parser.py)，M7 验收范围见 [ACCEPTANCE.md](../../ACCEPTANCE.md)。
