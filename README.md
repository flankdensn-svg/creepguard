# CreepGuard 1.1.0 · PCB 爬电距离、电气间隙与自动开槽工具

#嘉立创EDA AI生态热身赛

CreepGuard 读取嘉立创 EDA 工程，分别检查**沿面爬电距离（Creepage）**和**空中电气间隙（Clearance）**。当空气间隙足够、沿面距离不足时，可预演开槽，在授权后写入工程副本，并用回执复验和回滚。空气路径可以跨过同面槽口，开槽无法补足过小的空气间隙。

**评委入口**　[三分钟演示分镜](docs/DEMO_SCRIPT.md) · [离线验收脚本](benchmarks/verify_all.py) · [验收记录](ACCEPTANCE.md) · [实机对照指南](docs/NATIVE_COMPARE_GUIDE.md) · [免安装交互展台](https://flankdensn-svg.github.io/creepguard/) · [社区实测台账](COMMUNITY.md) · [真实工程筛选台账](benchmarks/real_projects/SCREENING_LEDGER.md)

| 证据来源 | 已有证据与边界 |
| --- | --- |
| [REAL_OPENSOURCE (.epro2, PARSER_REGRESSION)](benchmarks/real_projects/MANIFEST.json) | 3 份真实开源归档仅作解析回归。M7 校验缓存大小和 SHA-256，I02–I03 核对有父记录的覆铜 |
| [SYNTHETIC(E1/E2)](benchmarks/synthetic/) | 3 套合成隔离工程。继电器板在副本上完成开槽、复验、报告和回滚，反激与 PoE/BMS 两板按预期拒写 |
| 实机原生 DRC 与 G4 | **已在 `JLCEDA Pro V4.1.148` 实机完成 3 / 3 块真实 GPL-3.0 隔离 `.eprj3` 对照（E3 级，非 E4 物理打样）**。`XDS110_高速隔离版` 已打通**真板自动开槽闭环**（`1.600 mm` 槽，`L1` 沿面 `6.382→8.312~8.319 mm` 名义 / `8.174~8.180 mm` 最坏 `PASS`，重开保留 `layer12Count=1`，`format.validate` `323→323 delta=0`，`checkDetailed()` 零回归，真实 `Gerber_BoardOutlineLayer.GKO` 精确验槽，逐字节回滚 `RESTORED`）；`XDS110` 完整带拒改反例（`CLEARANCE_FAIL`）、`IPT60R028G7半桥模块`（`failed/39`、`MISSING_POURED_CACHE`）与 `辅助电源`（`failed/38`、`MISSING_OUTLINE/MISSING_POURED_CACHE`）均诚实拒改且原件未变。三板原生 `RULE.CREEPAGE` 规则数为 `0`（`NATIVE_RULES_NOT_COMPARABLE`） |

**先试偏移，再看方案。** [第五个交互演示 · 槽位偏移敏感性](docs/demo/offset_sensitivity.html)用 13 档合成数据复现一个容易漏看的问题。名义槽宽下，槽沿长轴移动 0.20 mm 后仍通过。把加工缩宽也计入，爬电距离就从约 [8.180, 8.204] mm 降到 [7.932, 7.951] mm，低于 8.00 mm 要求。页面下方另用方焊盘比较三种策略。运行 `python scripts/build_pages.py` 可重建全部五个离线演示。

测试总数见[最新验收记录](ACCEPTANCE.md)。合成例限 E1/E2，真实工程的软件 E3 记录不含实物 E4 验证，不构成 IEC 安规认证。

## I01–I08 工程亮点

| 要核对的问题 | 已有回归证据 |
| --- | --- |
| 最近的两个导体在哪里 | I01 把最近点定位到焊盘，例如 `J1.pad1 ↔ J2.pad1`。I06 对圆焊盘（含通孔焊盘）按解析外缘精确求空气间隙，带孔圆焊盘的沿面接触区扣除钻孔 |
| 覆铜是否落在正确位置 | I02–I03 修正 `POURED.pourFill` 长度的十倍尺度差，有父记录的真实覆铜 **85/85** 对齐（25 + 42 + 18）。越出父 `POUR` 或板框容差时以 `POURED_OUT_OF_PARENT` 拒写 |
| 规则能否安全选定 | I04 三态规则选择器区分匹配、不匹配、未知。未知作用域可能优先或并列时，以 `RULE_SELECTOR_UNRESOLVED` 拒写 |
| 为什么选这条槽 | I05 比较 Top-3 候选方案的最坏裕量、槽数、面积和铜边余量。`detoured_slot_ids` 只归因于实际转折绕行的槽。I06 在继电器板单次规划中缓存 Clearance，求解调用 **588→12**，计划和反事实结果一致 |
| 评委如何复核 | I07 离线 HTML 支持网络对导航、仅违例筛选、毫米网格、动态比例尺和离线 JSON 证明摘要导出 |
| 回执副本发生冲突怎么办 | I08 用 `os.link` 独占发布回执副本，保留先创建的文件。写回和回滚在锁内核查，替换前再验临时文件 |

## 安装与环境

需要 Python ≥ 3.11、`shapely>=2.0`、`networkx>=3.0`。开发测试另需 `pytest>=8.0`。在仓库根目录使用已具备依赖的环境即可运行源码。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -m creepguard.cli --help
python -m creepguard.cli doctor --json
```

Linux / macOS 可用 `export PYTHONPATH="$PWD/src"`。若希望在虚拟环境中安装命令行入口，可运行以下命令。开发安装可把 `.` 换成 `".[dev]"`。

```sh
python -m pip install -e .
creepguard --help
```

安装后可将下文的 `python -m creepguard.cli` 换成 `creepguard`。`doctor --json` 的 `checks` 列出解释器、依赖、Schema 冲突和客户端探测结果。缺客户端时预期退出 `2`，离线几何检查仍可使用。安装与 MCP 示例按当前接口编写，本轮未执行。

报告从源码运行时优先读取 [仓库清单](benchmarks/real_projects/MANIFEST.json)。普通安装后在仓外运行时，报告通过 `importlib.resources` 读取随包发布的同一份清单。安装包不含原工程、缓存或基准脚本。`benchmarks/real_projects/fetch_real.py` 和 `benchmarks/verify_all.py` 均需在源码仓库根目录运行。

## 从新工程开始 · `creepguard init` 和 `creepguard prepare`

先看隔离器件和待核对的网络分组，再检查板框与覆铜。以下命令使用仓库内的合成工程，草稿单独保存到新文件。

```powershell
$sample = "benchmarks/synthetic/relay_220v_control"
python -m creepguard.cli init $sample --format text
$draft = Join-Path ([IO.Path]::GetTempPath()) ("creepguard-" + [guid]::NewGuid() + ".toml")
python -m creepguard.cli init $sample --out $draft
python -m creepguard.cli prepare $sample --format text
```

- `init` 按原理图和 PCB 网络生成 TOML 草稿，多板可加 `--board`。默认 JSON 返回 `DRAFT`、`config_toml` 和 `DRAFT_CONFIG_UNCONFIRMED`。仅 `--out` 会创建新文件，已有路径返回 `CONFIG_EXISTS`。各域初始为 `UNKNOWN`，每个配对始终以 `spec_confirmed = false` 起草，距离和依据须由责任人核实。草稿生成成功时几何仍为 `UNMEASURED`。
- `差分采样.eprj3` 中的 NSM2015 可识别为 `ISOLATED_SENSOR`，默认 `UNDERBODY_FORBIDDEN`。核对两侧引脚和器件手册，识别成功也不能豁免缺失板框或允许体下开槽。
- `prepare` 默认只读。`ready=true` 只表示板框与覆铜输入就绪。缺缓存时按 `missing_pours` 找到层、网络和包围盒。需要重建时，CLI 的 `--rebuild-pours` 仅操作源工程外的全新 `--out-dir` 副本，须核对副本的 `--session`、路径、板号和保存后磁盘内容。重建操作不通过面板提供。

## 在 PCB 画布上只读定位

在仓库根目录运行 `python scripts/build_eext.py`，即可生成 [CreepGuard 伴生扩展](extensions/creepguard-eext/README.md)。打包只用 Python 标准库，有 Node.js 时自动检查脚本语法。在嘉立创 EDA 专业版「扩展管理器」中导入 `dist/creepguard-companion-1.1.0.eext` 并启用，激活目标 PCB，选择「CreepGuard → 打开隔离检查面板...」。

- **离线导入**　选择 `prepare`、`inspect --out inspect.json`、`fix --dry-run` 的 UTF-8 JSON，或本地 HTML 报告导出的 `creepguard-evidence.json`。文件在面板内解析。缺少板 UUID 的旧报告可阅读，需重新导出才能打标。
- **本地服务**　运行 `creepguard serve <project> [--config <toml>] [--board <UUID或标题>] [--port 18765]`。以下源码示例只读取合成继电器板。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -m creepguard.cli serve benchmarks/synthetic/relay_220v_control
```

将启动行的 `url` 和 `token` 填入「本地只读服务」并连接校验。可运行整板检查、选中两网络实时快检或预演开槽。服务仅监听 `127.0.0.1`，默认每次启动更换令牌，按 Ctrl+C 关闭。请勿分享启动行。服务读取磁盘上的已保存内容，UUID 相同的副本也可能有不同几何。

| 面板操作 | 只读请求和结果 |
| --- | --- |
| 检查覆铜/板框就绪 | `POST /api/prepare` 只接受 `{}`。遇到 `MISSING_POURED_CACHE`，点击「定位修复清单坐标」跳转到缺缓存的覆铜包围盒 |
| 预演开槽方案 | `POST /api/plan-preview` 仅接受可选的 `profile`（默认 `max_margin`，可选 `balanced`、`min_cut`）和 `offset_stress`（正数，最多 5 mm）。例如 `{"profile":"min_cut","offset_stress":0.20}` |
| 方案对比与偏移预警 | `diff.alternatives` 按排名列出槽数、总长、面积、最小裕量和铜距裕量。输入偏移且有候选槽时，`sensitivity` 显示四向判定、失效方向、最坏区间与障碍码。留空跳过压测 |

核对 PCB 后，从网络对列表高亮空气与爬电路径，或定位候选槽和修复项。每次标记前都重新读取板 UUID，缺失或不一致时阻断。预演的 `PLANNED` 只描述方案，当前板状态见 `geometry_before`。服务要求 `X-CreepGuard-Token`，请求体上限 64 KiB，未知字段返回 HTTP 400。结果声明 `read_only=true`、`write_allowed=false`。扩展和服务不提供写回或回滚接口。写回仍须独立使用 CLI `fix --apply` 或 MCP `confirm_write=true`。

## 免 TOML 快检与可执行修复清单

`inspect --pair` 直接测量同一外层上的网络对，可重复指定。下面的命令可在源码仓库执行。

```powershell
python -m creepguard.cli inspect benchmarks/synthetic/relay_220v_control --pair AC_L GND --pair AC_N CTRL --pd PD2 --format text
```

JSON 给出空气与两态沿面的 `[L, U]` 和路径（µm）、最近导体 `source_a`、`source_b`。快检仅用 `--pd` 或配置的 `standard.pollution_degree` 解析计槽门槛，PD1 / PD2 / PD3 分别对应 0.25 / 1.00 / 1.50 mm。两者均省略时标记 `QUICK_AUDIT_DEFAULT_PD2`。即使工程已有签核值，快检的距离要求仍为 `null`，`write_allowed=false`，通常退出 `2`。确定的旁路短接仍退出 `1`。`fix` 不接受 `--pair`。

检查或预演被阻断时，查看 `remediation`、文本或 HTML 的“可执行修复清单”。按覆铜 ID、层和包围盒重建缓存，按异常端点闭合板框，或按最近点和距离缺口移件。开槽无法增大空气间隙。清单中的复验命令适用于 PowerShell。只有责任人核实两项要求值和依据后，才可在 TOML 中设置 `spec_confirmed = true` 并按配置复验。

### 体下开槽与隔离带范围

| `underbody_policy` | 默认处理 |
| --- | --- |
| `UNDERBODY_VERIFIED` | 已声明、具体型号且引脚完整的数字隔离器或光耦可搜索体下通道，仍保护铜、焊盘、孔和禁区 |
| `UNDERBODY_REVIEW_REQUIRED` | 仅匹配系列、引脚不全或自定义分组的器件保留凸包，待人工复核 |
| `UNDERBODY_FORBIDDEN` | 变压器、继电器、隔离电源、隔离传感器及 X/Y 电容均保留凸包 |

经器件与工艺核验后，可在 `[overrides.components.U43]` 下用 `underbody_slot = "VERIFIED"` 显式指定。也接受 `REVIEW_REQUIRED`、`FORBIDDEN` 和三种带 `UNDERBODY_` 前缀的写法。该设置只控制体下通道，不能解除其他门禁。

`PARTIAL_BARRIER_SCOPE` 会列出未覆盖的隔离边与网络对。**局部网络对通过不代表完整隔离带通过**。PCB 开槽仅延长板面沿面路径，无法增大隔离器件封装本体外侧爬电/电气间隙，须按具体型号的器件手册单独核验。

## 快速上手 · 在合成副本上走完闭环

以下 PowerShell 示例从仓库根目录执行。每次创建独立临时目录，保留输入、基线和回执。`inspect` 找到已知违例时退出 `1`，可用 `$LASTEXITCODE` 查看。

```powershell
$demo = Join-Path ([IO.Path]::GetTempPath()) ("cg-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $demo | Out-Null
$p = Join-Path $demo "relay"
$r = Join-Path $demo "receipt.json"
$before = Join-Path $demo "before.json"
$html = Join-Path $demo "report.html"
Copy-Item -Recurse -LiteralPath benchmarks/synthetic/relay_220v_control -Destination $p

python -m creepguard.cli inspect $p --format text
python -m creepguard.cli inspect $p --format json --out $before
python -m creepguard.cli fix $p --dry-run --format text
python -m creepguard.cli report $p --slot-index 0 --out (Join-Path $demo "preview.html")
```

`AC_L ↔ GND` 初距约 4.200 mm。空气要求 4.000 mm，沿面要求 6.350 mm，预期 `CREEPAGE_FAIL`。`fix` 默认预演。文本显示 `PLANNED`、`geometry_before=FAIL` 和三个候选方案，首选方案开一条槽。省略 `--format text` 可查看 JSON 的 `diff.alternatives`、`diff.slots`、双态结果和移除该槽的反事实结果。写前打开 `preview.html` 体验 37 档模拟，报告退出 `1` 反映原板仍有违例。

仅在确认本次方案和目标副本后执行下面的写回。`--receipt` 应指向新文件，`--out-dir` 保存备份与原始回执。

```powershell
python -m creepguard.cli fix $p --apply --receipt $r --out-dir (Join-Path $demo "backup")
if ($LASTEXITCODE -ne 0) { throw "检查写入状态和原始回执，勿重复写回" }
python -m creepguard.cli verify $p --receipt $r
python -m creepguard.cli report $p --receipt $r --slot-index 0 --out $html
```

| 步骤 | 预期 JSON 与退出码 |
| --- | --- |
| 写回 | `APPLIED`，退出 `0`，记录 `before_sha256`、`after_sha256` 与 `receipt`。实测追加 1 个 1.20 mm 的 `FILL(12, SOLID, groupId=0, zIndex=-1)` |
| 离线复验 | `geometry=PASS`，退出 `0`。12 个网络对双态双过。关键对名义沿面 7.111–7.118 mm，最坏沿面 6.910–6.916 mm，空气保持 4.200 mm |
| 要求原生 DRC | 缺客户端时退出 `2`，`status=UNMEASURED`、`drc.code=CLI_NOT_INSTALLED`。`geometry_status` 保留独立的几何结果 |
| 导出报告 | 本例退出 `0`，`rows=37`，`out` 为 HTML 文件路径。报告退出码反映当前板的几何状态 |

### 阅读离线 HTML

用 `python -m creepguard.cli report $p --receipt $r --native-manifest $m --out $html` 可展示已有的原生 DRC 记录。`$m` 指向同板 JSON，须含当前 `board_uuid` 和 PCB 文件的 `after_sha256` 或 `board_sha256`，并提供 `after_items` 或 `drc` 后测结果。省略或绑定失配时显示 `UNMEASURED`。徽章区分违例数和逐对原生爬电规则对照，零违例仍可能是 `NATIVE_RULES_NOT_COMPARABLE`。该参数不发起实机检查，也不改变几何退出码。

用浏览器打开 `$html`，允许本地 JavaScript 即可，无需 CDN。顶部显示当前板的证据类别、违例数和最坏裕量。从左侧选择网络对，在支持模拟的目标对上切换不开槽基线、槽宽模拟和最坏加工公差。沿面实线与空气虚线分别显示。勾选毫米网格，滚轮缩放看动态比例尺，拖动平移。“导出 JSON 证明摘要”会保存当前选择和证明数据，不能用作写回或回滚回执。

滑杆从 0.60 到 2.40 mm，每档 0.05 mm，共 37 档。生成报告时已逐档计算名义宽 `w` 与最坏宽 `w − 0.20 mm`。例如本例调到 1.05 mm 时，最坏宽仅 0.85 mm，低于计槽门槛。滑杆不会写回工程。`--slot-index` 从 0 开始。无回执可省略 `--receipt`，没有可复算槽时只显示明细和原因，`rows=0`。

### 回滚

确认要撤销修改后，保留回执和备份，使用同一个工程副本执行回滚。

```powershell
python -m creepguard.cli rollback $p --receipt $r
Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $p "pcb/main.epcb2")
```

成功返回 `RESTORED` 和原始 `sha256`，退出 `0`。如果源文件或备份已变化，遇到 `STALE_FILE` 应停止并保留现场。HTML 仍记录生成时的板状态。若写回曾返回 `APPLIED / RECEIPT_COPY_FAILED`（退出 `2`），PCB 已改动，请使用响应中 `receipt` 指向的原始回执，勿重试写回或使用冲突路径。

## 第 8 条进阶算法 · 临界复算、槽位偏移与选槽

在尚未写回的合成副本 `$p` 上比较方案。写回时沿用预演选定的 `--profile`，非默认策略会写入规则快照并绑定 `planId`。

```powershell
python -m creepguard.cli fix $p --dry-run --profile min_cut --offset-stress 0.20 --format text
python -m creepguard.cli fix $p --dry-run --profile balanced
```

- **自适应边界细化（Adaptive Boundary Refinement）** 仅在沿面下界 < 要求 ≤ 上界时继续加密。默认首轮区间目标为 0.05 mm，复算目标为 0.008 mm，最多 1024 段。出现 `ADAPTIVE_REFINED` 表示实际进行了复算。若区间仍跨阈值，保留 `UNMEASURED`。Python 接口可设 `adaptive_refine=False`，未另设 `refine_max_segments` 时会尊重小于 256 的分段上限。
- **连续保守下界** 在 `creepguard.toml` 的 `[fab]` 中分别设置槽宽公差 `slot_width_tol_mm`（默认 ±0.20 mm）和位置误差半径 `position_err_mm`（默认 0）。先用最小槽宽判断是否达到计槽门槛 X。最坏模式再将有效槽每侧向内收缩半个宽度公差加位置误差，只给所有允许平移下必被铣去的部分计入绕行距离。槽芯为空时不增加沿面距离。
- **偏移测试** `--offset-stress 0.20` 将整批新槽沿最长槽的轴向和法向各平移 ±0.20 mm，保留已配置的制造公差，逐向复核障碍和全部目标。JSON 的 `sensitivity.collapsed_directions` 标出基线通过后失效的方向。离散 4 向偏移压力测试用于识别临界槽位敏感性，不等同于连续全方向最坏证明。连续保守下界请配置 `fab.position_err_mm`。压力测试不改变写回判定。
- **工程选槽** `--profile max_margin|min_cut|balanced` 默认选用 `max_margin`，即选择最小裕量最大的方案。`min_cut` 优先减少槽数、总长度（含圆端）和切削面积。`balanced` 优先保留 0.25 mm 裕量（受空气余量上限约束），再减少槽数、面积和长度。两种新策略都在缩窄、缩短后复验全部目标的名义和最坏状态。`min_cut` / `balanced` 仅优化铣槽长度与切削面积，不代表板件机械刚度认证。

### XDS110 实测 · 精确测地线搜索加速

以下为同一外部工程副本、同一局部网络对和规则下的预演记录。优化前后各策略的完整 `planId` 一致，表中仅列前 12 位。耗时随板型与环境变化。

| 策略 | 优化前 → 优化后 | 加速 | `planId` 前缀 |
| --- | ---: | ---: | --- |
| `max_margin` | 193.87 → 27.06 s | 7.16× | `f8dea0aede4c` |
| `balanced` | 333.39 → 52.22 s | 6.38× | `f5a38b452014` |
| `min_cut` | 242.34 → 50.33 s | 4.81× | `46603da4576e` |

`balanced` 相对默认方案缩短 3.87 mm（-11.53%），少切 6.20 mm²（-11.65%），原位最小裕量同为 +0.1748 mm。两案在 `axial+` 偏移 0.20 mm 时均跌至 [7.931, 7.935] mm，低于 8.00 mm。局部网络对的结果不可外推至整板，完整隔离带中 `5V ↔ AGND` 的空气间隙仅 0.940 mm，仍以 `CLEARANCE_FAIL` 拒改。

## 反例和其他 CLI 用法

沿用上面的 `$demo`，把另外两套工程也复制到临时目录。

```powershell
$f = Join-Path $demo "flyback"
$d = Join-Path $demo "driver"
Copy-Item -Recurse -LiteralPath benchmarks/synthetic/acdc_flyback_psu -Destination $f
Copy-Item -Recurse -LiteralPath benchmarks/synthetic/poe_bms_driver -Destination $d
python -m creepguard.cli inspect $f
python -m creepguard.cli fix $f --dry-run
python -m creepguard.cli inspect $d
python -m creepguard.cli fix $d --dry-run --config (Join-Path $d "creepguard_unconfirmed.toml")
```

- **反激板**的 T1 槽宽 1.05 mm，最坏 0.85 mm，`inspect` 报 `TOLERANCE_MARGIN_WARNING`。CY1 焊盘沿面双态通过，空气仅 3.000 mm。预演返回 `REFUSED / CLEARANCE_FAIL`，退出 `1`，`diff.shift_suggestions` 建议至少移开 1.000 mm。
- **PoE/BMS 板**的 `AUX_SENSE` 未定级，`inspect` 报 `UNKNOWN_DOMAIN`。0.95 mm 槽按灰尘桥接处理，名义和最坏沿面均失败，退出 `1`。未签核变体单独声明该测试点的合成域，再以 `spec_confirmed=false` 和 `basis="待确认"` 触发 `SPEC_UNCONFIRMED`，预演退出 `2`。M7 验收测试还在副本上实际请求了 `--apply`，两板均拒写，文件保持不变。

### 输入、规则和退出码

- `inspect`、`fix`、`verify`、`report` 接受工程目录或 `.eprj3` 标记文件，默认读取工程旁的 `creepguard.toml`，也可用 `--config` 指定同一配置。只读 `.epro2` 归档不接受写回。多板工程用 `inspect`、`fix` 或 `report` 的 `--board` 传唯一 UUID 或标题。例如 `python -m creepguard.cli inspect benchmarks/real_projects/cache/DSP_C2000.epro2 --board PCB1`。缺少域与配对规则时不能判过。
- [执行蓝图](docs/EXECUTION_PLAN.md)说明了 `TRuleContext.CREEPAGE` 中的 `creepageDistance`、`ignoreLayer` 和 `unit`。规则长度独立换算，**1 单位 = 10 mil = 0.254 mm**，`unit` 仅影响显示。PCB 坐标及父 `POUR` 轮廓每单位 1 mil = 0.0254 mm。`rule_mm(10) = 2.54 mm`，`pcb_mm(10) = 0.254 mm`。已回归版本的 `POURED` 缓存另走 `poured_mm`。
- 继电器板的 `ruleOrder` 选择器关联原值 25，沿面下限为 `max(6.00, 25 × 0.254) = 6.35 mm`。原生零值不能豁免检查。`inspect` 中 `air`、`creep`、`worst` 的 `L/U/req` 采用整数 µm，`thresholds` 中的 `required_mm` 为 mm。判定使用舍入前的数值。
- 合成配置的 `spec_confirmed=true` 和 `basis` 只确认对应测试条件。未按原版正文核验的标准条目按 `RULE_UNVERIFIED → UNMEASURED` 禁写。未知域、缺少铺铜缓存或公差未知等也会阻断写回。`groupId` 的官方 Schema 类型与字段说明存在冲突，本地写入策略使用数字 0，详见 `doctor`。
- 一般按 `FAIL > UNMEASURED > PASS` 汇总。退出 `0` 表示本次操作成功，`1` 表示确定违例，`2` 表示未测或缺必需证据，`64` 表示 CLI 参数错误。预演成功只表明找到了方案，仍需复验写回后的几何。

### 基线与原生对照

**实机同板复验需嘉立创 EDA 专业版 `V4.1.93+`**。`V4.1.70+` 仅保证内置 CLI，`V4.1.79+` 提供工程和文档就绪接口，`V4.1.93+` 提供 `checkDetailed`。缺少任一所需接口时，原生复验保持 `UNMEASURED`。

在写回之后、回滚之前使用以下可选命令。`--before` 可传修复前的 `inspect` JSON、基线工程或原生 DRC JSON。实时请求须先在客户端打开并激活目标 PCB，提供匹配的会话 ID。

```powershell
python -m creepguard.cli verify $p --receipt $r --before $before
python -m creepguard.cli verify $p --receipt $r --fab "<gerber.zip或GKO>" --format text
python -m creepguard.cli verify $p --receipt $r --require-native-drc --session "<会话ID>"
python -m creepguard.cli verify $p --receipt $r --before $before --require-native-drc --session "<会话ID>" --native-compare --manifest "<同板证据.json>"
```

`--fab` 接受嘉立创 RS-274X 边框层（`.GKO`/`.GM1`）或完整 Gerber `.zip` 生产包：自动做防 zip-slip 校验与外框平移配准（含 `%MOIN*%` 英寸制转换），拦截金属化（PTH `G85`）隔离槽（`FAB_PLATED_SLOT`）、删槽/旧包（`FAB_SLOT_MISSING`）、缩宽（`FAB_SLOT_WIDTH_MISMATCH`）、偏移/缩短（`FAB_SLOT_GEOMETRY_MISMATCH`）与错板外框（`FAB_OUTLINE_MISMATCH`），并用**实际 Gerber 槽形反向重算**双态爬电与电气间隙（不通过报 `FAB_CREEPAGE_FAIL`）。仅覆盖嘉立创 RS-274X GKO + Excellon DRL 白名单方言，不支持的方言或增量坐标返回 `UNMEASURED / FAB_FORMAT_UNSUPPORTED`（非通用 CAM/Gerber LVS）。8 类故障注入回归见 [test_core6_fab_verify.py](tests/test_core6_fab_verify.py)。

对照清单须绑定 `board_uuid`、`before_sha256` 和 `after_sha256`，并提供 `native_rules`、`before_items`、`slots_retained`、`manufacturing_hashes`、`manufacturing_slots_verified` 及 `evidence_kind`。可提供 `after_items` 或按[实机对照指南](docs/NATIVE_COMPARE_GUIDE.md)采集实时后测。语料目录的 `MANIFEST.json` 只描述来源与缓存。原生格式定义和客户端探测都不能替代同板 DRC。缺客户端时，`--require-native-drc` 或 `--native-compare` 返回 `2 / CLI_NOT_INSTALLED`，JSON 保留已知几何 `FAIL`。

比较 DRC 明细时可传条目列表（含 `[]`）或完整结果对象。对象须含 `state`、`failedItems`、`totalCount` 和 `violations` 或 `items`。两份列表同时出现时内容必须一致。不得用空列表代填未采集的明细。

## MCP · 六个工具

在已回滚的继电器副本中启动服务。沿用上文的绝对 `PYTHONPATH`，仅授权当前目录。其他项目可重复指定 `--allow-root`。

```powershell
Push-Location $p
try {
    python -m creepguard.cli mcp --allow-root .
} finally {
    Pop-Location
}
```

客户端使用 UTF-8、每行一条 JSON-RPC 2.0 消息。单独发送初始化请求，收到响应后继续。支持 `2024-11-05` 和 `2025-03-26`，后者支持批量请求。

```jsonl
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"demo","version":"1"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list"}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"cg_doctor","arguments":{}}}
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"cg_inspect","arguments":{"p":"."}}}
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"cg_plan_fix","arguments":{"p":"."}}}
{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"cg_apply_fix","arguments":{"p":".","planId":"<本次计划ID>","confirm_write":false}}}
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"cg_verify","arguments":{"p":"."}}}
{"jsonrpc":"2.0","id":8,"method":"tools/call","params":{"name":"cg_rollback","arguments":{"p":".","receiptId":"<本次回执ID>","confirm_write":false}}}
```

`tools/list` 预期返回 6 个工具。将 `result.content[0].text` 再解析为 JSON，读取 `exit`、`geometry`、`codes` 和 `data`。`isError=false` 也可能有几何违例。`cg_inspect` 和 `cg_plan_fix` 可传 `c` 指定配置。`cg_verify` 使用默认配置，可传 `b` 作为基线，`native` 请求对照，`require_native_drc` 与 `session` 请求目标板实测。

示例中两次写操作均会返回 `CONFIRM_WRITE_REQUIRED`，因此复验仍看到原始违例。只有用户分别确认写回和回滚后，客户端才可提交相应的确认值和本会话实际的 `data.planId` 或 `data.receiptId`。计划为一次性，禁止代理代为确认。详见 [Agent 操作手册](skills/creepguard/SKILL.md)。

## 语料和复现

在仓库根目录运行 [verify_all.py](benchmarks/verify_all.py) 查看 Markdown 总览，加 `--json` 可获取结构化结果。脚本校验已有缓存、探测客户端并在临时副本上运行合成用例。缓存缺失标为 `UNMEASURED`，总览仍可能退出 `0`。损坏的缓存会导致失败。脚本不运行实机 DRC。

**3 / 3** 来源于外部 GPL-3.0 工程的软件 E3 实机记录。缺省时 `goal4_local_verification=EXTERNAL_NOT_PROVIDED`。指定外部转存目录后，脚本只在仓库外的临时副本中对 XDS110 运行局部签核、规划、写回、复验、报告、逐字节回滚及完整带拒改。另两板只读检查修复清单。查看 `goal4_local_cases` 逐项核对，本地内容缺失或结果不符会退出 `1`。

```powershell
python benchmarks/verify_all.py
python benchmarks/verify_all.py --json
python benchmarks/verify_all.py --real-eprj3-dir "<外部转存目录>" --json
$env:PYTHONPATH = (Resolve-Path src).Path
pytest -q tests/test_iter09_gemini.py
python benchmarks/real_projects/fetch_real.py --verify-only
pytest -q tests/test_m7_e2e_benchmarks.py tests/test_cli_skeleton.py
```

[I09 压测](tests/test_iter09_gemini.py)在同一张合成板上测试 110 个导体图元与 10 条混排槽。单次核心计时只覆盖 A/B 的空气、名义沿面和最坏沿面求解。另用两个哈希种子的独立进程比较完整 `inspect` 输出，并核对 HTML 37 档的两态空气数据。

`fetch_real.py --verify-only` 只读 `cache/`，成功逐项打印 `OK`、字节数和 SHA-256，缺失或不符退出 `1`。M7 测试在缓存不全时跳过缓存校验。需要联网补齐缺失原包时，运行 `python benchmarks/real_projects/fetch_real.py`。已有文件校验失败时保留原文件。`python benchmarks/synthetic/generate_synthetic.py` 会按固定输入重新生成三套合成工程，请勿直接在样例目录中试写。

本仓库使用 [MIT 许可证](LICENSE)。解析回归的 `.epro2` 缓存由 Git 忽略。G4 的 GPL-3.0 V2 `.epro`、转存 `.eprj3`、Gerber 和证据产物均保存在 MIT 仓库外。许可未核实的排除项不计入 G4。
