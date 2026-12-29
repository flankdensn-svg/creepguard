# CreepGuard v1.0.0 目标验收表

当前为 M1 开发基线（`0.1.0`），G1–G4 全部为 **PLANNED**，待 M2–M7 逐项实测回填。[执行蓝图](docs/EXECUTION_PLAN.md)按里程碑列出门禁，尚未单列 G1–G4 的定义。下表按验收目标暂分四组，命令是后续验证计划，尖括号表示待选输入。M1 帮助和参数测试不能作为板级验收证据。

| 目标 | 里程碑 | 计划验证命令 | 验收条件与待留存证据 | 状态 |
| --- | --- | --- | --- | --- |
| G1 工程读取与规则还原 | M2–M3、M7 | `pytest -q`、`creepguard inspect <工程>` | 对照 `.eprj3` 与 `.epro2` 读入结果，记录源哈希、日志归并、隔离域和按 `ruleOrder` 选出的原生 `CREEPAGE` 规则。独立验证 `rule_mm(10) = 2.54` 与 `pcb_mm(10) = 0.254`。 | PLANNED |
| G2 双距独立计算与判定 | M3–M4、M7 | `pytest -q tests/test_geodesic.py`、`creepguard inspect <工程>` | 三个解析真值均落入各自的 `[L, U]`，且 `U-L < 0.05 mm`。记录名义与公差状态下的双距、阈值及各自判定，覆盖窄槽失效和开槽后 Clearance 仍失败的反例。 | PLANNED |
| G3 修复、拒改与回滚 | M5–M7 | `creepguard fix <工程>`、`creepguard fix --apply <工程>`、`creepguard rollback <回执>` | 默认预演不写盘。写回前须获明确授权，整批方案在名义与公差状态下的两项距离均须通过。核对锁、双哈希、备份与回执，回滚后哈希应还原。未知域、缺铺铜缓存、规则未核验、间隙失败时拒写，文件过期时以 `STALE_FILE` 拒绝覆盖。 | PLANNED |
| G4 复验与交付 | M5–M7 | `pytest -q tests/test_cli_mcp_html.py`、`creepguard doctor`、`creepguard verify --require-native-drc <工程>`、`creepguard report <回执>` | 保存同板同规则的原生 DRC 前后差异、退出码与 JSON。核对离线报告 37 档双距重算和 MCP 写入授权，复跑下述全流程。 | PLANNED |

M7 计划在获授权的测试副本上依次执行 `inspect → fix --apply → verify → report → rollback`，并运行 `pytest -q`。回填时逐项记录输入标识与 SHA-256、版本、实际命令、退出码、结果和证据路径。

## 样本与证据分列

| 来源 | 计划样本与用途 | 证据要求 | 状态 |
| --- | --- | --- | --- |
| `REAL_OPENSOURCE` | 待核验的 `DSP_C2000`、`Loop0` 等真实工程，逐板记录可修、拒改及复验结果 | 核实来源 URL、提交版本、许可依据、板号及 SHA-256，关联实际输入、回执与复验记录。 | PLANNED |
| `SYNTHETIC(E1/E2)` | 至少三套构造的强弱电样例和已知错误反例，用于解析真值、工艺边界与拒改测试 | 标注构造方式、E1/E2 等级、预期值与实测值。单独统计，不计入真实开源板结果。 | PLANNED |

## 缺失证据的处理

- 缺少 `lceda-pro` 客户端时，要求原生 DRC 的 `verify --require-native-drc` 或 `--native-compare` 必须返回 `2`，标注 `UNMEASURED / CLI_NOT_INSTALLED`，JSON 保留已知几何 `FAIL`。模拟差异测试不能替代实时 DRC 对照。
- 标准条目未经原版正文逐行核对时，记录 `RULE_UNVERIFIED → UNMEASURED`，禁止写回。任一距离的合格结果都不能替代另一距离的独立判定。
