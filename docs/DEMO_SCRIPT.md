# CreepGuard · 03:00 决赛录制分镜

#嘉立创EDA AI生态热身赛

**开场直接放大一条路径。** 全片以同一个问题串联画面。槽开好了，位置偏了 0.20 mm，爬电距离还够吗？

画面右上角常驻证据标签。真实板使用[既有软件 E3 记录](../ACCEPTANCE.md)，现场操作标「本次演示」，合成板与 Pages 标 `SYNTHETIC(E1/E2)`。客户端画面须来自实际录屏，缺实录时展示已有记录并标明来源。保留失败状态和退出码，等待段剪辑标「快进」，遮住令牌与本机路径。

剪辑时保留两种读数的精度说明。XDS110 原位最坏区间 [8.1748, 8.1794] mm 在开场字幕中四舍五入到三位小数，报告向外取整为 [8174, 8180] µm。

## 00:00–00:25　原位通过，偏移失效

| 时间 | 画面与字幕 | 旁白 |
| --- | --- | --- |
| 00:00–00:07 | **XDS110 · 工况 A · 局部网络对**。L1 上叠化开槽前后的路径。`EXT_3V3 ↔ XDS_VCC`，名义 **6.382 → 8.312~8.319 mm**，最坏槽宽 **8.175~8.179 mm PASS**。保留 8.00 mm 要求线。 | “这条隔离槽，把沿面距离从六点三八拉到八点三一毫米。缩宽后也通过。” |
| 00:07–00:14 | 按住原位画面，叠加 `--offset-stress 0.20`。放大 `max_margin` 的 **`axial+` → [7.931, 7.935] mm FAIL**，圈出变短的绕行端。 | “可槽沿长轴偏零点二毫米，最短路径就跌到七点九三，低于要求。” |
| 00:14–00:20 | 切到 `balanced`。两行并排显示 **缩短 3.87 mm (-11.53%)**、**少切 6.20 mm² (-11.65%)**。原位最小裕量同为 +0.1748 mm。轴向正负均失效。 | “均衡方案少切近百分之十二，原位裕量没丢，但偏移风险还在。” |
| 00:20–00:25 | **同板 · 工况 B · 完整隔离带**。高亮 `5V ↔ AGND`，空气仅 **0.940 mm**，`REFUSED / CLEARANCE_FAIL`。 | “这对空气间隙只有零点九四毫米。开槽补不了，拒改。” |

## 00:25–00:55　在嘉立创 EDA 专业版定位，再核对制造文件

| 时间 | 画面与字幕 | 旁白 |
| --- | --- | --- |
| 00:25–00:36 | 打开 `.eext` 伴生面板，连接本机只读服务并核对 PCB。展开 `max_margin` / `balanced` / `min_cut`，输入 `0.20`，预演后指向红色 FAIL、失效方向和首选方案。 | “直接在专业版切换最大裕量、均衡减槽和最小切削。输入偏移，看哪个方向失败，哪一项裕量先用完。” |
| 00:36–00:44 | 点「高亮双路径」和「预览候选槽」。清除标记，切换到已匹配半桥板的服务。点「检查覆铜/板框就绪」和「定位修复清单坐标」，框出 `MISSING_POURED_CACHE`。 | “先核对板号，再定位路径、槽和缺缓存的覆铜。面板只读，工程没有变化。” |
| 00:44–00:55 | 切回 **XDS110 已写回副本的 E3 记录**。重开 `layer12Count=1`，`verify --fab` 核对 GKO 槽宽 **1.60000 mm**。放大 `format.validate 323→323`、`checkDetailed passed/0 → passed/0`，最后 `RESTORED · EXACT_MATCH=True`。 | “制造轮廓里确实有这条一点六毫米的槽。格式问题没有新增，重开后原生检查零回归，回滚逐字节一致。” |

## 00:55–01:18　先补输入，再起草规则

| 时间 | 画面与字幕 | 旁白 |
| --- | --- | --- |
| 00:55–01:07 | **IPT60R028G7 半桥模块**。`e485 L2 AGND` 缺缓存。并排展示 `creepguard prepare --rebuild-pours` 副本流程和既有实机保存记录。磁盘重读 **16/17 → 17/17**，缺失数 1 → 0。 | “半桥板缺一块覆铜缓存。只在新副本重建，保存后重读磁盘，十七块才算齐。输入就绪，还得重新量距离。” |
| 01:07–01:18 | **差分采样.eprj3**。`creepguard init` 输出中框选 U1 NSM2015、`ISOLATED_SENSOR`、`UNDERBODY_FORBIDDEN` 和 **`spec_confirmed = false`**。另保留 `MISSING_OUTLINE`。 | “隔离电流传感器的两侧网络可以自动分组。器件体下默认禁槽，要求留给工程师签核，缺板框照样拦截。” |

## 01:18–02:15　用合成板复现，再让观众动手

| 时间 | 画面与字幕 | 旁白 |
| --- | --- | --- |
| 01:18–01:31 | 换角标 **SYNTHETIC(E1/E2)**。在继电器副本运行 `inspect --pair`，读出 4.200 mm、`UNMEASURED / 2`。再按已签核合成配置检查，显示 1 FAIL / 11 PASS。 | “没有配置也能量，但没有依据就不能判过。换成这组测试规则，空气要求四毫米，沿面要求六点三五。现在只差沿面。” |
| 01:31–01:43 | `fix --dry-run --profile max_margin --offset-stress 0.20`。展开 Top-3，指向首选 1.200 mm 槽、原板 `geometry_before=FAIL` 和四向结果。 | “先看预演。首选槽宽一点二毫米，缩宽后还剩一毫米，刚好达到计槽门槛。预演成功时，原板的违例还在。” |
| 01:43–01:54 | 在获授权的合成副本上 `fix --apply → verify → rollback`。显示 12 对通过、最坏沿面约 6.91 mm、空气仍为 4.20 mm 和文件哈希相等。 | “复验从磁盘重新读槽。十二对都通过，空气距离没变。再用这次的回执回滚，核对哈希。” |
| 01:54–02:03 | 打开 [GitHub Pages 五个演示](index.html)。扫过继电器、反激拒改和 PoE/BMS，点 [公差塌缩](demo/tolerance_collapse.html)。锁定 1.05 → 0.85 mm，8.079 → 6.000 mm。 | “五个例子免安装。第一个把槽缩到门槛以下，沿面不再绕槽，距离回到六毫米。” |
| 02:03–02:15 | 打开[偏移敏感性](demo/offset_sensitivity.html)。点居中和 ±0.20 mm。最坏槽宽 **[8.180, 8.204] PASS → [7.932, 7.951] FAIL**。指向连续保守下界约 7.915 mm，再扫过方焊盘三策略表。 | “这次槽宽够，位置却偏了。看最短路径换到近端。十三档能看到失效，连续位置误差另用保守核心计算。” |

## 02:15–03:00　速度、证据与边界

| 时间 | 画面与字幕 | 旁白 |
| --- | --- | --- |
| 02:15–02:27 | 切回 **XDS110 · 既有计时**。放大 `max_margin` 精确测地线搜索 **193.87 s → 27.06 s，7.16×**。三档优化前后各自 `planId` 相同。切到本次 `pytest -q` 末行，字幕 **473+ 项回归测试**。 | “同一块板，最大裕量预演从一百九十四秒降到二十七秒。三种策略各自的方案标识都没变。这里是本次测试结果。” |
| 02:27–02:38 | 并列 `verify_all.py` 本次结果与三板历史记录。突出 `RULE.CREEPAGE=0`、`NATIVE_RULES_NOT_COMPARABLE`、`PARTIAL_BARRIER_SCOPE`。 | “三块原板都没配置原生爬电规则，零回归不能证明同规通过。局部网络对通过，也不能替整条隔离带背书。” |
| 02:38–02:52 | 定格四向探针、封装边界、证据等级三栏。字幕「离散四向 ≠ 连续全局最坏证明」「减槽 ≠ 机械刚度认证」「软件 E3 · 无实物 E4 / IEC 认证」。 | “四向压测只能发现风险，不能证明连续全方向最坏值。少切削不证明刚度。封装本体另查手册，软件验证也不能代替实物试验和安规认证。” |
| 02:52–03:00 | 回到偏移演示，定格 `+0.20 mm FAIL` 与展台入口。片尾 **#嘉立创EDA AI生态热身赛**。 | “打开第五个演示，亲手移这零点二毫米。再回到你的板上，看看最短路径在哪里。” |

## PowerShell 提词卡

从仓库根目录执行。先完成耗时的构建和预演，剪辑时保留参数、板名和真实结果。`V4.1.70+` 仅保证内置 CLI，`V4.1.79+` 提供就绪接口，`V4.1.93+` 提供 `checkDetailed`，副本覆铜重建需要 `V4.1.103+`。缺接口、缺会话或板号不匹配时保留实际 `UNMEASURED`。

### A　开拍前准备

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
$demo = Join-Path ([IO.Path]::GetTempPath()) ("cg-demo-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $demo | Out-Null
$p = Join-Path $demo "relay"
Copy-Item -LiteralPath "benchmarks/synthetic/relay_220v_control" -Destination $p -Recurse
$r = Join-Path $demo "receipt.json"
$pcb = Join-Path $p "pcb/main.epcb2"
$original = (Get-FileHash -LiteralPath $pcb -Algorithm SHA256).Hash
python -m creepguard.cli doctor --json
python scripts/build_eext.py
python scripts/build_pages.py
```

### B　外部 E3 工程与只读面板

只在已有授权素材时执行。以下变量用实际路径替换，全部真实工程、签核配置、回执与制造文件均留在仓库外。`$x` 是工况 A 的开槽前副本，`$xc` 是该工况的签核配置。`$after`、`$receipt`、`$gko` 必须对应同一次写回且尚未回滚。完整带拒改用 `verify_all.py` 的工况 B 记录。

```powershell
$x = "<开槽前 XDS110_高速隔离版.eprj3>"
$xc = "<工况 A 配置.toml>"
$after = "<已写回 XDS110_高速隔离版.eprj3>"
$receipt = "<对应写回回执.json>"
$gko = "<对应的 Gerber_BoardOutlineLayer.GKO>"
$half = "<IPT60R028G7半桥模块.eprj3>"
$sensor = "<差分采样.eprj3>"
foreach ($profile in "max_margin","balanced","min_cut") {
    python -m creepguard.cli fix $x --board PCB1 --config $xc --dry-run --profile $profile --offset-stress 0.20 --format text
}
python -m creepguard.cli serve $x --board PCB1 --config $xc
# 在面板完成预演和定位。按 Ctrl+C 后再启动半桥服务，重新核对板号和令牌。
python -m creepguard.cli serve $half --board PCB9
```

停止服务后核对制造槽。单独的 GKO 不含钻孔镀层证据，`--fab` 不启动原生 DRC。只有匹配成功才展示实际宽度。

```powershell
$check = python -m creepguard.cli verify $after --receipt $receipt --config $xc --fab $gko | ConvertFrom-Json
$check.fab.status
$check.fab.matches | Where-Object { $_.status -eq "PASS" } | ForEach-Object {
    "GKO {0:F5} mm" -f $_.actual.width_mm
}
python -m creepguard.cli prepare $half --board PCB9 --format text
python -m creepguard.cli init $sensor --board PCB1 --format text
python -m creepguard.cli init $sensor --board PCB1 --out (Join-Path $demo "sensor-draft.toml")
```

**可选的副本重建镜头**　仅经授权在外部全新目录操作。客户端执行重建时须已激活该副本并匹配会话、路径和 UUID。无法满足时播放既有实机记录，保留当前未测状态。不得复用已存在的输出目录。核对磁盘重读的 `missing_pours_before`、`missing_pours_after` 和 `prepare_receipt.json`，不以 API 回调计数代替。

```powershell
$newCopy = Join-Path $demo "half-rebuilt"
python -m creepguard.cli prepare $half --board PCB9 --rebuild-pours --out-dir $newCopy --session "<副本会话 ID>"
$LASTEXITCODE
```

### C　合成继电器板

```powershell
python -m creepguard.cli inspect $p --pair AC_L GND --pd PD2 --format text
$LASTEXITCODE
python -m creepguard.cli inspect $p --format text
$LASTEXITCODE
python -m creepguard.cli fix $p --dry-run --profile max_margin --offset-stress 0.20 --format text
```

核对预演和本次合成副本的写入授权后执行。快检预期退出 2，带配置检查预期退出 1。`TRuleContext.CREEPAGE` 的长度单位为 10 mil，PCB 坐标单位为 1 mil。

```powershell
python -m creepguard.cli fix $p --apply --profile max_margin --receipt $r --out-dir (Join-Path $demo "backup")
if ($LASTEXITCODE -ne 0) { throw "保留现场并核查回执，禁止重复写入" }
python -m creepguard.cli verify $p --receipt $r --format text
if ($LASTEXITCODE -ne 0) { throw "保留复验结果与备份" }
```

取得单独回滚授权后使用原回执。

```powershell
python -m creepguard.cli rollback $p --receipt $r
if ($LASTEXITCODE -ne 0) { throw "停止并保留现场" }
$original -eq (Get-FileHash -LiteralPath $pcb -Algorithm SHA256).Hash
```

### D　收尾与证据核对

```powershell
pytest -q
python benchmarks/verify_all.py
$LASTEXITCODE
# 可选。外部转存工程与系统临时目录均应位于仓库外。
python benchmarks/verify_all.py --real-eprj3-dir "<外部转存目录>" --json
$LASTEXITCODE
```

[离线总览脚本](../benchmarks/verify_all.py)未传外部目录时显示 `EXTERNAL_NOT_PROVIDED`。提供目录后只在临时副本复算几何与事务行为，不重新采集 `checkDetailed`、`format.validate` 或 Gerber。原生结果和制造文件引用[既有记录](../ACCEPTANCE.md)。
