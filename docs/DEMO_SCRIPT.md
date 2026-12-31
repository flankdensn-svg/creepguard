# CreepGuard 评委演示分镜 · 03:00

#嘉立创EDA AI生态热身赛

全程角标标明 **SYNTHETIC(E1/E2) · 工程副本**。开场用继电器板 HTML 的两条路径作预告。下表中的数值来自[既有验收记录](../ACCEPTANCE.md)，实录以当次输出为准。保留终端退出码，剪掉等待时标注快进。不要制作原生 DRC 通过截图。

## 时间轴

| 时间 | 画面与操作 | 旁白 |
| --- | --- | --- |
| 00:00–00:15 | 定格字卡 **同面 DRC 零报错 ≠ 强弱电不打火，且爬电与空气间隙必须分开算**。叠加“原理示意，未做实机 DRC”。切换不开槽和候选槽，沿面实线绕行，蓝色空气虚线保持原位。 | “同面 DRC 零报错，就能保证强弱电不打火吗？看这条槽。沿着板面要绕路，空气却能直接跨过去。两条距离必须分开算。” |
| 00:15–00:32 | **relay_220v_control**。运行 A，放大 `1 FAIL / 11 PASS`、`AC_L ↔ GND`、`J1.pad1 ↔ J2.pad1` 与 `CREEPAGE_FAIL`。 | “十二对里，问题落在这两个焊盘。都是 4.2 毫米，空气要求 4，够了。原生爬电规则原值 25 换算成 6.35 毫米，沿面还差 2.15。” |
| 00:32–00:48 | 运行 B，圈出 `PLANNED`、Top-3 的裕量、面积和 `#1 selected`，指向 `width=1.200 mm` 与 `绕槽=new-1`。 | “先看三个候选方案。第一名只开一条槽，名义和最坏沿面都能过。现在还是预演，工程没有改动。” |
| 00:48–01:15 | 打开 B 的 HTML。点“仅违例”选关键对，开毫米网格、滚轮缩放看动态比例尺。点“不开槽基线”→“候选槽模拟”，拖动 **37 档**滑杆，停在 1.05，再到 1.20 mm，切换“最坏加工公差”。点“导出 JSON 证明摘要”。 | “从 0.60 到 2.40，每档 0.05 毫米。看 1.05 这一档，减去公差只剩 0.85，低于一毫米门槛。拉到 1.20，最坏还有 1.00。沿面走法变了，空气一直是 4.2。滑杆只做模拟。” |
| 01:15–01:39 | 运行 C，镜头依次停在 `APPLIED`、回执、`12 PASS` 和实际槽 ID。单独确认撤销后运行 D，对齐前后哈希和 `RESTORED`。 | “确认方案后只写副本。重新读板，最坏沿面约 6.91 毫米，空气仍是 4.2。现在按回执回滚，PCB 哈希回到起点。” |
| 01:39–02:05 | **acdc_flyback_psu**。运行 E。HTML 选 T1 的 `BUS_P ↔ SEC_P` 对比当前板名义与最坏，显示 `TOLERANCE_MARGIN_WARNING`。切到 CY1 的 `PRI_RET ↔ SEC_RET`，放大终端拒改和移件建议。 | “这块板有两件事。变压器的 1.05 毫米槽有公差风险。再看另一对，沿面足够，空气只有 3 毫米，要求 4。工具拒绝开槽，建议把这一侧至少移开 1 毫米。” |
| 02:05–02:32 | **poe_bms_driver**。运行 F，点 `POE_TX ↔ BMS_RX`，显示“窄槽桥接”、`UNKNOWN_DOMAIN`。再展示未签核配置和 `REFUSED / SPEC_UNCONFIRMED`、退出 `2`。 | “0.95 毫米的槽按桥接处理，两种沿面路径都穿过去。还有一个测试点没定域。切到单独的未签核用例，即使域已给出，依据仍是待确认，工具继续拒写。” |
| 02:32–03:00 | 运行 G。展示 `JLCEDA Pro V4.1.148` 下 **`XDS110_高速隔离版` 真板自动开槽写回 → 重开槽保留 → `GKO` Gerber 精确验槽 → `checkDetailed` 零回归 → 逐字节回滚**，同屏展示 `IPT60R`（`failed/39`）与 `辅助电源`（`failed/38`）诚实拒改表。最后 6 秒停在 **E3 实机 3 / 3 已验 · 含真板开槽闭环 · 无实物打样（非 E4）**。 | “我们在嘉立创专业版 V4.1.148 上实测了三块真实开源隔离板：XDS110 成功自动开槽、重开保留、导出真实 GKO 铣槽并逐字节回滚，另外两块因缺缓存/板框诚实拒改。目前属于 E3 软件与制造文件实测，不含实物打样耐压。” |

字幕小字写明 `TRuleContext.CREEPAGE` 独立换算，1 单位 = 10 mil = 0.254 mm。PCB 坐标每单位 1 mil。开场零报错是假设，整段演示区分真实开源 `E3` 与合成 `E1/E2`。三块真实隔离 `.eprj3` 已完成 **`3 / 3`** 实机对照（原生 `RULE.CREEPAGE` 为 `0`，仍注明 `NATIVE_RULES_NOT_COMPARABLE`）。

## PowerShell 提词卡

录制 G 段时，实机同板复验需嘉立创 EDA 专业版 **`V4.1.93+`**。`V4.1.70+` 仅保证内置 CLI，`V4.1.79+` 提供工程和文档就绪接口，`V4.1.93+` 提供 `checkDetailed`。缺少所需接口时展示原生 `UNMEASURED`。

在仓库根目录执行。准备全新副本。拒改镜头用预演，避免试写。预先打开 HTML 可缩短录屏等待，画面保留生成命令与板名。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
$demo = Join-Path ([IO.Path]::GetTempPath()) ("cg-demo-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $demo | Out-Null
foreach ($name in "relay_220v_control","acdc_flyback_psu","poe_bms_driver") {
    Copy-Item -LiteralPath (Join-Path "benchmarks/synthetic" $name) -Destination $demo -Recurse
}
$p = Join-Path $demo "relay_220v_control"
$f = Join-Path $demo "acdc_flyback_psu"
$d = Join-Path $demo "poe_bms_driver"
$r = Join-Path $demo "receipt.json"
$pcb = Join-Path $p "pcb/main.epcb2"
$original = (Get-FileHash -Algorithm SHA256 -LiteralPath $pcb).Hash

# A · 查板
python -m creepguard.cli inspect $p --format text
$LASTEXITCODE

# B · 预演，按候选槽生成写前报告
python -m creepguard.cli fix $p --dry-run --format text
python -m creepguard.cli report $p --slot-index 0 --out (Join-Path $demo "relay.html")
$LASTEXITCODE
```

写前报告预期 `rows=37` 且退出 `1`，反映当前板仍有违例。浏览器打开 `$demo` 中的 `relay.html`。**拖动不会选择写入方案**。核对预演首选方案，取得本次副本写入授权后执行 C。

```powershell
# C · 写回和离线复验
python -m creepguard.cli fix $p --apply --receipt $r --out-dir (Join-Path $demo "backup")
if ($LASTEXITCODE -ne 0) { throw "核查回执与状态，禁止重复写入" }
python -m creepguard.cli verify $p --receipt $r --format text
$LASTEXITCODE
```

单独取得回滚授权后执行 D。任何失败都保留现场，按当次结果讲解。

```powershell
# D · 回滚
python -m creepguard.cli rollback $p --receipt $r
$LASTEXITCODE
$original
(Get-FileHash -Algorithm SHA256 -LiteralPath $pcb).Hash

# E · T1 公差告警与 CY1 的 CLEARANCE_FAIL 分开拍
python -m creepguard.cli inspect $f --format text
python -m creepguard.cli report $f --out (Join-Path $demo "flyback.html")
python -m creepguard.cli fix $f --dry-run --format text
$LASTEXITCODE

# F · 默认配置和未签核变体分别拍
python -m creepguard.cli inspect $d --format text
python -m creepguard.cli report $d --out (Join-Path $demo "poe.html")
python -m creepguard.cli fix $d --dry-run --format text
$unconfirmed = Join-Path $d "creepguard_unconfirmed.toml"
Get-Content -LiteralPath $unconfirmed -Encoding UTF8 -Tail 4
python -m creepguard.cli fix $d --dry-run --config $unconfirmed --format text
$LASTEXITCODE

# G · 缺客户端时演示严格复验，保留回滚后的几何 FAIL
python -m creepguard.cli doctor --json
$LASTEXITCODE
python -m creepguard.cli verify $p --require-native-drc --format text
$LASTEXITCODE
python benchmarks/verify_all.py
$LASTEXITCODE
```

[离线总览脚本](../benchmarks/verify_all.py)分列 **REAL_OPENSOURCE (.epro2, PARSER_REGRESSION)** 缓存完整性和 **SYNTHETIC(E1/E2)** 副本演练。缺缓存为 `UNMEASURED`。脚本退出 `0` 也不代表客户端 DRC 已测。若客户端已可用，严格复验需要正确的活动会话，按实机指南另行操作。
