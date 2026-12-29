# CreepGuard 1.0.0 · M7 验收记录

#嘉立创EDA AI生态热身赛

**合成闭环已通过，G4 真实隔离工程仍为 0 / 3。** 本机未探测到 `lceda-pro`，实机原生 DRC 对照为 **`UNMEASURED / CLI_NOT_INSTALLED`**。合成板的几何结果只适用于给定的测试条件。

## 验收范围

| 目标 | 本次证据 | 结论 |
| --- | --- | --- |
| G1 工程与规则读取 | 3 份 `.epro2` 离线校验。3 套合成 `.eprj3` 读取原理图、封装、焊盘网络和隔离关系。继电器板从 `RULE_SELECTOR` 关联 `RULE.CREEPAGE` | 合成解析与单位断言通过。真实工程本轮只核对原包身份 |
| G2 双距独立判定 | 继电器板 12 个跨域网络对，反激板 2 对，PoE 板 1 对。分别检查空气、名义沿面和最坏沿面 | E1/E2 目标断言通过，含窄槽桥接与仅空气不足 |
| G3 修复、拒改与回滚 | 预演不写盘，写回后重读槽、核对回执及备份，复算后逐字节回滚。两套反例均拒写 | E1/E2 闭环通过 |
| G4 复验与交付 | 37 档 HTML 数据、缺客户端的严格复验返回码已测。合格真实隔离 `.eprj3` 尚缺 3 套，原生同板对照和制造文件未测 | **未达标** |

## 执行记录

本次在 Windows、Python 3.11 环境按 V2 权限执行。命令从仓库根目录运行。

```powershell
python benchmarks/synthetic/generate_synthetic.py
$env:PYTHONPATH = "src"
pytest -q tests/test_m7_e2e_benchmarks.py tests/test_cli_skeleton.py
```

1. 生成器退出 `0`，写出下列三套合成工程。
2. 首次定向 pytest 退出 `1`，5 项通过，3 项在创建 `tmp_path` 时遇到 `WinError 5`，未进入板级用例。
3. 为同一组测试指定全新的临时目录后重跑，退出 `0`，**8 passed in 9.86s**，无跳过。两次均禁用 pytest 缓存和 Python 字节码写入。最终运行通过 `test_real_verify_only` 在进程内以 `__main__` 和参数 `--verify-only` 执行 `benchmarks/real_projects/fetch_real.py`，退出 `0`。未另起第四次执行。

[验收测试](tests/test_m7_e2e_benchmarks.py)调用 `creepguard.cli.main`，逐步比对返回码和 JSON。写入、回执、备份和 HTML 均位于 pytest 临时目录，只在工程副本上操作。[版本和入口测试](tests/test_cli_skeleton.py)另核对模块帮助、参数错误码和两个版本声明。

## REAL_OPENSOURCE · 仅解析回归

[MANIFEST.json](benchmarks/real_projects/MANIFEST.json)中的 URL、许可和隔离筛查来自任务给定记录。下表为本轮只读缓存实测。三个原包均为 `PARSER_REGRESSION`，均无严格隔离器证据，均不计入 G4。

| 文件 | 许可 | 字节数 | SHA-256 匹配值 |
| --- | --- | ---: | --- |
| `DSP_C2000.epro2` | GPL-3.0 | 3,041,765 | `41e26a5220972bcbb4c3070cff504d89953375995a5cbab1005d6a0179560a4c` |
| `Loop0.epro2` | CERN-OHL-S-2.0 | 2,312,466 | `5901b18f3ba114c56fbe837918f7024895791dc4bb93ba75edfe4e4f5d864e20` |
| `DigitalCurrentPower.epro2` | MIT | 1,656,039 | `95c84b3a6f76d2b5e8b9bc7c839406ed3d18627d1d39e1bd19c1d6fc9809112b` |

下载地址指向分支。上游提交号未提供，清单以字节数和内容哈希锁定。未重新核验上游许可、板号或原理图，未运行真实工程解析回归。`sayhellotojungle/openups` 因 `LICENSE_UNVERIFIED` 排除。另三项 V2 `.epro` 须经客户端另存为原生 `.eprj3`，再核对来源、许可和隔离证据。

## SYNTHETIC(E1/E2) · 三套合成工程

下表记录各工程 `pcb/main.epcb2` 的输入 SHA-256，板号见链接中的 `BENCHMARK_META.json`。工程树、PCB 文件与配置分别计算哈希。

| 工程 | PCB 输入 SHA-256 |
| --- | --- |
| [relay_220v_control](benchmarks/synthetic/relay_220v_control/BENCHMARK_META.json) | `c1b61518ba67da15574824b731a72a17ac20d7a77208d0fbd862a3124995f6a3` |
| [acdc_flyback_psu](benchmarks/synthetic/acdc_flyback_psu/BENCHMARK_META.json) | `16cb8dec03127bdcb25cb9987f309e58c2942bc056e1081e632e0e1956647902` |
| [poe_bms_driver](benchmarks/synthetic/poe_bms_driver/BENCHMARK_META.json) | `abe47d42f2c47ce43d97605454bccad64b7e8d8c12f74d64519538af146d0304` |

### 继电器板 · PC817 与 SRD-05VDC

`AC_L ↔ GND` 的空气要求为 4.000 mm。合成沿面要求为 6.000 mm，原生规则原值 25 经 `rule_mm` 换算收紧到 6.350 mm。测试同时断言 `rule_mm(10) = 2.54 mm` 与 `pcb_mm(10) = 0.254 mm`。

| CLI 步骤 | 退出码 | 观测结果 |
| --- | ---: | --- |
| `inspect` | 1 | `CREEPAGE_FAIL`，名义与最坏沿面均失败，空气通过 |
| `fix --dry-run` | 0 | `PLANNED`，1 个候选槽，工程内容不变 |
| `fix --apply --receipt` | 0 | `APPLIED`，计划 ID 一致，追加 1 个 `FILL`，层 12、`SOLID`、数字 `groupId=0`、`zIndex=-1`。名义宽 1.20 mm，最坏宽 1.00 mm |
| `verify --receipt` | 0 | 12 对全部通过。关键对名义沿面 [7.111, 7.118] mm，最坏沿面 [6.910, 6.916] mm。空气前后均为 4.200 mm |
| `verify --receipt --require-native-drc` | 2 | 实际探测缺客户端，`CLI_NOT_INSTALLED`，`status=UNMEASURED`，`geometry_status=PASS` |
| `report --receipt --out` | 0 | `SYNTHETIC(E1/E2)`，`fixed=1`。核对全部 37 档宽度、双态数据、空气不变及 PCB 哈希 |
| `rollback --receipt` | 0 | `RESTORED`，PCB SHA-256 回到输入值，工程文件逐字节一致 |

本次写回后的 PCB SHA-256 为 `b15ab28eccdd749fcd33db812f0cf3747593a3329a2b6ffac9ed1e19285e0c54`。槽记录 ID 每次随机生成，复跑应与当次回执比对。几何区间由 CLI 的整数 µm 转为 mm，判定在舍入前完成。

### 反激板 · 两个独立反例

- `inspect` 退出 `1`。T1 的 `BUS_P ↔ SEC_P` 触发 `TOLERANCE_MARGIN_WARNING`。槽宽 1.05 mm 时沿面为 [8.405, 8.412] mm，最坏 0.85 mm 低于 1.00 mm 计槽门槛，沿面降至 4.200 mm，低于 6.000 mm。空气通过。
- CY1 的 `PRI_RET ↔ SEC_RET` 两态沿面均满足 2.500 mm 要求。空气为 3.000 mm，要求 4.000 mm。`fix --apply` 退出 `1`，`REFUSED / CLEARANCE_FAIL`，建议沿 [1, 0] 至少移开 1.000 mm。PCB 哈希及全部文件不变。

### PoE/BMS 板 · ISO7741

- 默认配置的 `inspect` 和 `fix --apply` 均退出 `1`。`AUX_SENSE` 触发 `UNKNOWN_DOMAIN`。`POE_TX ↔ BMS_RX` 的 0.95 mm 槽两态均被桥接，实际沿面路径穿过槽内，长度 4.200 mm，沿面失败、空气通过。
- `creepguard_unconfirmed.toml` 仅为隔离签核门禁而给测试点指定合成域，设置 `spec_confirmed=false` 和 `basis="待确认"`。`fix --apply --config` 退出 `2`，`REFUSED / SPEC_UNCONFIRMED`，同时报告 `RULE_UNVERIFIED`。两个拒写场景均无文件变化。

## 导师建议 06 · 同网络对、同阈值对照

`PYTHONPATH=src pytest -q tests/test_m5_plan_write_native.py` 定向复跑 **56 项通过**。离线 Stub 按无序网络对核对爬电阈值，允许绝对差 ≤ 1e-6 mm。6.0 mm 与 1.0 mm 失配时，即使 DRC 差异为空，仍返回 `RULE_MISMATCH` 并记录 `rule_diffs`。几何通过时总结果为 `UNMEASURED / 2`，已有几何失败时保留 `FAIL / 1`。原生规则经 `rule_mm` 换算一致且其余证据齐全时，Stub 对照通过。实机仍为 **`UNMEASURED / CLI_NOT_INSTALLED`**。

## 未测边界

本轮没有执行全量 pytest、独立 MCP 会话、浏览器交互、联网下载、安装流程、原版标准复核、原生格式验证、客户端 DRC 或制造文件复验。`spec_confirmed=true` 仅适用于合成用例中的测试约定。未核验标准条目仍按 `RULE_UNVERIFIED → UNMEASURED` 禁写。复现步骤见 [README](README.md)。
