# CreepGuard 评委演示分镜 · 03:00

#嘉立创EDA AI生态热身赛

开场直接播放 **XDS110_高速隔离版 · 软件 E3** 已有记录。把原始测量、写回后报告与同板拒改放在同一画面，切到合成案例时更换角标。数字来自[验收记录](../ACCEPTANCE.md)，现场复算以当次输出为准。保留退出码，剪辑等待时间时标明快进。

## 时间轴

| 时间 | 画面与操作 | 旁白 |
| --- | --- | --- |
| 00:00–00:09 | **XDS110 · 工况 A**。放大 U43 旁的 L1 沿面路径，自动开槽前后叠化，标出 **6.382 → 8.312~8.319 mm**。闪现 `APPLIED → PASS → RESTORED` 和逐字节回滚结果。 | “这块 XDS110 自动开了一条槽，沿面从 6.38 增至 8.31 毫米。复验通过，回滚后文件逐字节一致。” |
| 00:09–00:15 | **同板 · 工况 B**。切到 U45 和 U43 的完整隔离带，圈出 `5V ↔ AGND`、**0.940 mm** 与 `REFUSED / CLEARANCE_FAIL`。 | “同一块板，另一对空气间隙只有 0.94 毫米。开槽补不了，所以拒改。” |
| 00:15–00:38 | 展开工况 A 的 `PARTIAL_BARRIER_SCOPE` 和未覆盖的 U45。放大 U42、U43 的体下通道和 U45 的凸包。展示名义槽宽 1.600 mm、最坏宽 1.400 mm，最坏沿面 8.174~8.180 mm。 | “刚才通过的是 EXT_3V3 和 XDS_VCC。两颗数字隔离器允许搜索体下通道，隔离电源仍受保护。局部网络对通过不代表完整隔离带通过，封装本体还要查器件手册。” |
| 00:38–00:55 | 展示外部 E3 记录里的重开保槽、`format.validate 323 → 323`、`checkDetailed` 零回归及 GKO 槽宽。右侧保留 `NATIVE_RULES_NOT_COMPARABLE`。 | “重开后槽还在，格式检查没有新增错误，导出的轮廓文件里量到 1.6 毫米。三块工程都没有原生爬电规则，不能据此判定同规通过。” |
| 00:55–01:12 | 放大半桥板缺失的覆铜 ID、网络和包围盒，再切到 50W 板的未闭合端点和复验命令。 | “缺缓存就定位到具体覆铜，板框没有闭合就列出异常端点。先在副本里修好，再按清单复查。” |
| 01:12–01:31 | 切换角标 **SYNTHETIC(E1/E2) · 工程副本**。运行 A 的两条命令，先看免 TOML 快检的区间与退出 2，再看签核配置中的 `1 FAIL / 11 PASS` 和 `J1.pad1 ↔ J2.pad1`。 | “没有签核也能量距离。换成有依据的配置，空气 4.2 毫米够了，但沿面要求 6.35 毫米，还差 2.15。” |
| 01:31–02:00 | 运行 B，看 Top-3 预演与 `width=1.200 mm`。打开 HTML 的“仅违例”，切换不开槽和候选槽。将 37 档滑杆从 1.05 拖到 1.20 mm，切换最坏公差，导出 JSON 摘要。 | “1.05 毫米减去公差只剩 0.85，低于计槽门槛。调到 1.20，最坏还有 1.00。沿面实线绕开槽口，空气虚线保持原位。滑杆只做模拟。” |
| 02:00–02:22 | 在合成副本运行 C 和 D，显示回执、12 对通过和回滚前后哈希。 | “复验从文件重新读槽，最坏沿面约 6.91 毫米，空气仍是 4.2。用回执撤销后，文件哈希回到起点。” |
| 02:22–02:43 | 运行 E、F。分别显示 CY1 移件建议、PoE 窄槽桥接、`UNKNOWN_DOMAIN` 和 `SPEC_UNCONFIRMED`。 | “空气不足的这对至少要移开一毫米。另一块板留有未知网络，配置没有签核时也会拒写。” |
| 02:43–03:00 | 运行 G，分列 3 / 3 外部 E3 记录、本次本地复验和原生客户端状态，最后定格 XDS110 的成功与拒改两列。 | “开槽能延长板面路径。看结论时，一起核对测了哪些网络、用的什么规则、哪些证据还缺失。” |

字幕注明 `TRuleContext.CREEPAGE` 每单位 10 mil = 0.254 mm，PCB 坐标每单位 1 mil。证据范围限软件 E3 和合成 E1/E2。

## PowerShell 提词卡

实机同板复验需嘉立创 EDA 专业版 **`V4.1.93+`**。`V4.1.70+` 仅保证内置 CLI，`V4.1.79+` 提供工程和文档就绪接口，`V4.1.93+` 提供 `checkDetailed`。缺少所需接口时展示原生 `UNMEASURED`。

开场素材取自已有 E3 记录。需要复算几何时，提前执行下列命令。临时副本在脚本退出时清理，脚本不重新采集 DRC 或 Gerber。

```powershell
python benchmarks/verify_all.py --real-eprj3-dir "<外部转存目录>" --json
$LASTEXITCODE
```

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

# A · 先只读快检，再按签核配置查板
python -m creepguard.cli inspect $p --pair AC_L GND --pd PD2 --format text
$LASTEXITCODE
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

[离线总览脚本](../benchmarks/verify_all.py)区分外部 GPL-3.0 工程实机记录、`.epro2` 解析回归和合成用例。未提供外部目录时显示 `EXTERNAL_NOT_PROVIDED`。保留本次探测输出，只有实际完成同板检查后才展示对应的 DRC 结果。
