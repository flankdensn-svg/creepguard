# CreepGuard 1.1.0 · Batch B 验收与历史回归记录

#嘉立创EDA AI生态热身赛

**G4 外部软件 E3 记录覆盖 3 / 3 份真实隔离工程。** 下表来自既有的 `JLCEDA Pro V4.1.148` 客户端记录。三份 GPL-3.0 工程固定在提交 `1e0df006834c15b9d7408d29e9a520b8d47c0362`。原件、转存文件和制造文件均保存在本 MIT 仓库外。

| 真实 GPL-3.0 `.eprj3` 工程 | 隔离拓扑依据 | CreepGuard `fix --apply` | 字节/回滚 | `format.validate` 增量 | 实机 `V4.1.148 checkDetailed()` |
| :--- | :--- | :--- | :---: | :---: | :--- |
| `XDS110_高速隔离版.eprj3` (`PCB1`, `80.0×53.2 mm`) | 自动识别 `U43 CA-IS3741HW` + `U42 CA-IS3742HW` + `U45 B0505S-1W` | **工况 A（可修闭环，`XDS_VCC↔EXT_3V3`）**：自动综合 `1.600 mm` 槽 `(57.366,-16.680)→(57.366,15.288) mm`（铜边裕量 `+0.939 mm`）；`L1` 沿面 `6.382→8.312~8.319 mm`（名义）/ `8.174~8.180 mm`（最坏 `1.4 mm`）`PASS`，空气保持 `6.382 mm PASS`；`APPLIED` + 重开保留（`layer12Count=1, id=1d5d0a8d3051a023`）+ **`Gerber_BoardOutlineLayer.GKO`（`da2a000e...`）精确含 `1.60000 mm` 铣槽** + `xds110_report.html` (`185,681 B`)<br>**工况 B（拒改反例，`U45+U43` 完整带）**：`5V↔AGND` `air=0.940 mm` → `REFUSED / CLEARANCE_FAIL` | 工况 A 回滚 **`RESTORED`**（逐字节 `ebaf9328...`）；工况 B 原件未变 | `323→323`（**`delta=0`**，`added=[]`） | `PASS`（重开前后均 `passed/0`，`drc_diff` 零回归） |
| `IPT60R028G7半桥模块.eprj3` (`PCB9`, `45.593×41.457 mm`) | `U1 2EDF7275K` + `U4 隔离迷你变压器` + `Q1/Q2 IPT60R028G7` | `REFUSED / MISSING_POURED_CACHE`（`+400V↔+12V` `air=1.461 mm`） | 原件未变 | 基线 `137` | `FAIL` (`failed / 39`) |
| `辅助电源.eprj3` (`50W功率平板变压器`) | `U4 50W 平面变压器` + `U6 EL1019` + `U2 1nF Y电容` | `REFUSED`（`MISSING_OUTLINE`, `MISSING_POURED_CACHE`；`+330V↔GND` `air=1.802 mm`） | 原件未变 | 基线 `85` | `FAIL` (`failed / 38`) |

诚实边界：三块原始真实板均未配置原生 `RULE.CREEPAGE`（规则数均为 `0`，同规对照保持 `NATIVE_RULES_NOT_COMPARABLE`）；`IPT60R` 与 `辅助电源` 因原板缺失铺铜缓存或闭合板框诚实拒改。目前证据等级为 **E3**（真实开源工程 + 真实 `V4.1.148` 客户端 + 真实 `Gerber_BoardOutlineLayer.GKO`），**非 E4 物理打样耐压实板**。离线缺少客户端时仍按 **`UNMEASURED / CLI_NOT_INSTALLED`** 处理。

[离线总览脚本](benchmarks/verify_all.py) · [实机对照指南](docs/NATIVE_COMPARE_GUIDE.md) · [三分钟演示分镜](docs/DEMO_SCRIPT.md) · [操作手册](skills/creepguard/SKILL.md)

## 2027-01-02 · Batch B 本地验收

本批次核对只读 HTTP 服务、打包后的面板、合成展台和配置草稿。全量测试包含定向测试，历史批次单独记录。未重新操作真实工程、执行客户端 DRC 或导出 Gerber。

- **全量回归**　`pytest -q` 实测 **`478 passed in 466.09s`**，无失败、无跳过。上批 473 项，本批新增 5 项。
- **定向回归**　`49 passed in 93.29s`。含只读 HTTP、Node VM 宿主、滑杆交互、干净目录重建和 `init` 回归。
- **交付包**　`dist/creepguard-companion-1.1.0.eext` 共 19,245 字节，SHA-256 为 `ed1d5f37a55eabad48cfb0adca4600b98290c3155e6f9ff07faeab4ea97999a1`。重复构建字节相同，ZIP 内六项均通过完整性校验。
- **离线总览**　`python benchmarks/verify_all.py --json` 退出 0。三套合成用例均符合预期，三份既有解析缓存通过完整性检查。未提供外部转存目录（`EXTERNAL_NOT_PROVIDED`），客户端探测为 `UNMEASURED / CLI_EXIT_ERROR`。面板和滑杆交互通过 Node VM 验证，本批次未做浏览器目视复核。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python scripts/build_eext.py
python scripts/build_pages.py
pytest -q tests/test_core4_eext_and_bridge.py tests/test_pages_showcase.py tests/test_polish_speed_and_init.py
pytest -q
python benchmarks/verify_all.py --json
git diff --check
```

| 对象 | 可复核结果 |
| --- | --- |
| [只读服务与伴生面板](tests/test_core4_eext_and_bridge.py) | `POST /api/prepare` 仅接受 `{}`。合成继电器板输入就绪，几何仍为 `FAIL`。`POST /api/plan-preview` 仅允许可选的 `profile` 和 `offset_stress`。`min_cut` 配合 0.20 mm 返回策略快照、`diff.alternatives` 和四向 `sensitivity`。Node VM 用真实合成 JSON 验证失效提示、离线导入、缺缓存包围盒和切板阻断 |
| [免安装交互展台](docs/index.html) | 五页均为 `SYNTHETIC(E1/E2)`，原生状态 `NOT_RUN`。独立目录重建与发布文件逐字节一致。逐页复算内联脚本 SHA-256 并核对 CSP，检查无外部资源、无真实板标识。首页仅沿用公开来源与汇总数据 |
| [第五页 · 偏移敏感性](docs/demo/offset_sensitivity.html) | 圆焊盘间空气保持 6.000 mm。轴向 −0.30 至 +0.30 mm 共 13 档。最坏槽宽下原位 [8.180, 8.204] mm 通过，±0.20 mm 均降至 [7.932, 7.951] mm 失败。`position_err_mm = 0.20` 的保守核心区间约 [7.915, 7.930] mm。独立方焊盘例中 `max_margin`、`balanced`、`min_cut` 分别有 0、2、3 个失效方向 |
| [配置草稿与搜索回归](tests/test_polish_speed_and_init.py) | `creepguard init P --format text` 仅预览，`--out NEW.toml` 独占新文件。草稿每个配对均为 `spec_confirmed = false`，无默认签核距离。`DRAFT / 0` 仍为 `UNMEASURED`。NSM2015 的 8、16 引脚用例均识别为 `ISOLATED_SENSOR`，默认 `UNDERBODY_FORBIDDEN`。精确路径与穷举可见图对照 |

`差分采样.eprj3` 在[筛选台账](benchmarks/real_projects/SCREENING_LEDGER.md)列出的 NSM2015 型号缺口现已补齐。识别器件不会修复原板的 `MISSING_OUTLINE`，也不增加 G4 实机计数。

### XDS110 · 精确测地线搜索加速记录

以下是外部真板同一工况的既有只读预演计时。逐策略对比，优化前后 `planId` 一致。表内只列前 12 位，耗时仅适用于该次测试环境。

| 策略 | 优化前 → 优化后 | 加速 | `planId` 前缀 |
| --- | ---: | ---: | --- |
| `max_margin` | 193.87 → 27.06 s | 7.16× | `f8dea0aede4c` |
| `balanced` | 333.39 → 52.22 s | 6.38× | `f5a38b452014` |
| `min_cut` | 242.34 → 50.33 s | 4.81× | `46603da4576e` |

最坏槽宽的原位区间 [8.1748, 8.1794] mm 在演示中四舍五入为 [8.175, 8.179] mm。检查报告把两端向外取整至 [8174, 8180] µm，两种显示使用同一未舍入判定。`--offset-stress` 离散四向压测不等同于连续全方向最坏证明。`min_cut` / `balanced` 不代表机械刚度认证。软件 E3 不含实物 E4 验证，不构成 IEC 安规认证。

## 1.1.0 · 第 8 条进阶算法（离线合成验证）

该批次当时运行 `pytest -q`，451 项通过，368.80 秒（原有 437 项及第 8 条新增 14 项）。

[新增回归](tests/test_item8_advanced_algorithms.py)与 `test_geodesic.py`、`test_iter05_gemini.py`、`test_iter06_codex.py`、`test_m5_plan_write_native.py` 合跑 **108 项通过，97.51 秒**。继电器默认方案 ID 不变，空气间隙求解仍为 **588 → 12**。以下仅为软件几何结果，不涉及实物加工、计量或 IEC 认证。

- **临界复算**　60 组圆焊盘与圆端槽的名义、最坏宽度共 120 个状态，解析真值 **120/120** 落在区间内。开启自适应后，4 个临界状态在 64 段时判定（2 通过、2 失败），`UNMEASURED` 从 4 降到 0。单次对照耗时 5.105732 秒（关闭）和 5.842687 秒（默认）。显式 32 段上限的未收敛用例仍报 `INTERVAL_NOT_CONVERGED`。
- **位置敏感性**　1.60 mm 槽、8.00 mm 要求下，基线最坏宽度区间约为 [8.180120, 8.204018] mm。轴向 ±0.20 mm 均失败（解析值约 7.941699 mm），法向均通过。离散四向结果不证明全方向最坏情况。单独配置 `fab.position_err_mm = 0.20` 后，连续保守下界为 7.914937871098795 mm。
- **工程选槽**　合成矩形焊盘间距 4.20 mm，沿面要求 6.35 mm，空气要求 3.80 mm。以下三案均通过双态复核。`min_cut` 已在合成副本完成写回及回执复验，独立偏移压力测试显示轴向两侧与负法向失效。长度和面积优化不代表机械刚度认证。

| 策略 | 含圆端总长 (mm) | 切削面积 (mm²) | 最小裕量 (mm) |
| --- | ---: | ---: | ---: |
| `max_margin` | 6.962615 | 8.046111 | 0.400000 |
| `min_cut` | 5.811900 | 6.665253 | 0.000028 |
| `balanced` | 6.148700 | 7.069413 | 0.253190 |

- **真实开源板副本对照（`XDS110_高速隔离版` 只读 `--dry-run`，`EXT_3V3 ↔ XDS_VCC` L1 ≥ 8.0 mm）**　三档方案均为单槽（铜边距 0.9386 mm），`planId` 各自独立。`balanced` 在不损失名义/最坏裕量的前提下缩短 **3.8721 mm（-11.53%）**、减切 **6.1953 mm²（-11.65%）**；`--offset-stress 0.20` 直接暴露了三档策略在离散四向 ±0.20 mm 偏移下的真实退化（仅用于敏感性识别，不等同于连续全方向最坏证明）。

| 策略 | 含圆端总长 (mm) | 切削面积 (mm²) | 最坏宽度爬电 (mm) | 最小裕量 (mm) | 0.20 mm 四向崩塌 |
| --- | ---: | ---: | --- | ---: | --- |
| `max_margin` | 33.5680 | 53.1594 | [8.1748, 8.1794] | +0.1748 | `axial+`（[7.931, 7.935] FAIL） |
| `balanced` | 29.6959 | 46.9641 | [8.1748, 8.1794] | +0.1748 | `axial+`, `axial-`（最差 [7.931, 7.935] FAIL） |
| `min_cut` | 29.4045 | 46.4978 | [8.0026, 8.0070] | +0.0026 | `axial+`, `axial-`, `lateral-`（最差 [7.768, 7.772] FAIL） |

## 1.1.0 · 核心 4 只读伴生扩展与本机服务

在仓库根目录复现 [HTTP、打包与模拟宿主测试](tests/test_core4_eext_and_bridge.py)。扩展契约测试使用本机 Node.js，不安装依赖。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python scripts/build_eext.py
node.exe --check extensions/creepguard-eext/dist/index.js
pytest -q tests/test_core4_eext_and_bridge.py tests/test_cli_skeleton.py tests/test_cli_mcp_html.py
python -m creepguard.cli serve benchmarks/synthetic/relay_220v_control
```

| 核对项 | 验收条件 |
| --- | --- |
| 连通性 | `creepguard serve` 仅绑定 `127.0.0.1`，默认端口 18765，单工程、单板。除 OPTIONS 外校验 `X-CreepGuard-Token`。缺失或错误返回 401，超过 64 KiB 返回 413。未知字段、非法策略、布尔或字符串偏移、非有限数及超出 (0, 5] mm 的偏移均返回 400。结果声明 `read_only=true`、`write_allowed=false` |
| 检查 | `GET /api/health` 只读且板号匹配。`POST /api/inspect` 给出 12 条测量记录，继电器板为 `FAIL / 1`。`POST /api/inspect-pair` 对 AC_L 与 GND 按 PD2 快检，空气区间覆盖 4200 µm，保留 `UNKNOWN_DOMAIN` 和 `PARTIAL_BARRIER_SCOPE`，禁止写入，退出 2 |
| 就绪 | `POST /api/prepare` 仅执行 `creepguard prepare` 的只读部分。面板可定位 `MISSING_POURED_CACHE` 的 `bounds_mm`。不提供重建、保存或切换工程接口 |
| 预演 | `POST /api/plan-preview` 传 `{}` 时默认 `max_margin`，当前板仍为 `FAIL`，候选槽宽 1.2 mm。面板可选 `balanced` 或 `min_cut`，有候选槽且指定偏移时显示四向压力测试。工程目录前后逐文件比对，内容和文件集合一致 |
| 安装包 | 重复打包字节一致。固定 ZIP 时间戳、正斜杠路径、128×128 PNG、四个菜单函数。Node VM 验证 µm 与 mm 分别换成 mil、颜色透明度 255、定位缩放、错板及无板号阻断 |

**2026-12-31 本地复验**　定向 21 项通过，全量 416 项通过（原有 406 项和核心 4 新增 10 项），I06 仍为 `clearance 588 -> 12`。默认构建和 `--regen-logo` 重建均为 17,561 字节，SHA-256 为 `29583cc982ad9690804f6daadbad66c16492084698cc6fc2505359bfe6af7331`。无头 Chrome 用打包面板和模拟的 EDA 接口连接真实本机服务，完成跨域校验、选区快检与两次标记调用。合成工程逐文件比对一致。

**客户端手工复核（本轮未运行）**　在嘉立创 EDA 专业版「扩展管理器」导入并启用 `dist/creepguard-companion-1.1.0.eext`。激活 PCB，从 CreepGuard 打开面板，导入同板 JSON 或填入启动行的地址与令牌。核对高亮双路径、候选槽、修复坐标、切板阻断和清除标记。结束时按 Ctrl+C 停止服务。Node 模拟宿主测试不计入实机 DRC 或真实板 E3 证据。

## 1.1.0 · 核心 5 副本覆铜重建 (`creepguard prepare`) 与多源筛选台账

- 新增 `native.rebuild_pours_live()` 与 `creepguard prepare`（[cli.py](src/creepguard/cli.py)、[native.py](src/creepguard/native.py)、[test_core5_prepare_and_matrix.py](tests/test_core5_prepare_and_matrix.py)）：默认只读检查缺覆铜缓存与板框就绪度；`--rebuild-pours` 强制要求新的独立 `--out-dir`（绝不修改原工程）、核验会话/路径/UUID 与 `rebuildAllCopperRegions` API（`V4.1.103+`），并对 `PCB_Document.save()` 执行磁盘 SHA-256 强制落盘复核（未变化返回 `UNMEASURED / DISK_SAVE_UNCONFIRMED`）。
- 实机 `JLCEDA Pro V4.1.148` 突破：在 `IPT60R028G7半桥模块.eprj3` 副本上实测 `rebuildAllCopperRegions()` + `save()`（`94d11593… → e1d4112a…`），缺覆铜缓存由 `16/17` 升至 **`17/17` 清零**（注：异步 JS 返回计数为 `16`，落盘重读确认为 `17`，验证了强制重读磁盘的必要性），解锁真实距离 `+400V ↔ +12V`（L1 `[2.572, 2.573] mm` / L2 `[1.460, 1.461] mm`）。
- 透明筛选披露见 [SCREENING_LEDGER.md](benchmarks/real_projects/SCREENING_LEDGER.md)：共筛选 **14 个真实开源工程 / 9 个独立上游仓库**（5 块真实隔离/高压 `.eprj3`、5 块非隔离解析回归、2 块文字误命中排除、2 块许可未核实排除；严禁拿非隔离板或无许可仓库凑数）。

## 1.1.0 · 核心 6 制造文件反向验槽 (`verify --fab`)

- 新增 [fab_verify.py](src/creepguard/fab_verify.py) 并接入 `verify --fab <gerber.zip|GKO|GM1>`（兼容无 `--receipt` 直接校验板内既有槽与配合 `--native-compare` 交叉校核 `manufacturing_hashes`/`manufacturing_slots_verified`）。
- 覆盖 8 类故障注入回归（[test_core6_fab_verify.py](tests/test_core6_fab_verify.py)）：删槽、缩宽（`1.20→1.00 mm`）、轴偏移（`+0.20 mm`）、缩短（`-1.00 mm`）、旧版无槽包、英寸平移配准与错板外框、PTH `G85` 金属化槽冲突、不支持方言/zip-slip/缺 GKO。
- 边界声明：仅覆盖嘉立创 RS-274X GKO + Excellon DRL 白名单方言；不支持的格式、增量坐标或缺失单位诚实返回 `UNMEASURED / FAB_FORMAT_UNSUPPORTED`（非通用 CAM/Gerber LVS，仍属软件 E3 级）。

## 1.1.0 · Batch 1 复验

从源码根目录运行下列定向测试和外部工程复验。两者均不执行客户端 DRC。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
pytest -q tests/test_batch1_quick_audit_and_remediation.py tests/test_cli_skeleton.py tests/test_iter05_gemini.py tests/test_iter06_codex.py tests/test_live_v4148_fixes.py tests/test_cli_mcp_html.py
python benchmarks/verify_all.py --real-eprj3-dir "<外部转存目录>" --json
```

2026-12-31 的本地复验中，定向测试 **57 项通过**，另跑 `pytest -q` **365 项通过**，包括原有 343 项和 Batch 1 新增 22 项。I06 对照仍为 `clearance 588 -> 12`。无头 Chrome 在合成数据上核对了 DRC 徽章、独立的几何判定、范围警示、封装边界及修复清单。

指定外部目录时，`goal4_local_verification=PASS`。XDS110 工况 A 的 L1 名义沿面从 [6382, 6383] µm 增至 [8312, 8319] µm，最坏为 [8174, 8180] µm。37 档报告标记了局部范围，回滚后逐字节一致。工况 B 检查 422 个网络对与板层组合，空气不足而拒改。半桥和 50W 工程各定位到 1 个缺缓存的覆铜区域，50W 板另有 24 段板框和 4 个异常端点。外部转存目录的 23 个文件前后哈希一致。

本次客户端探测为 `UNMEASURED / CLI_EXIT_ERROR`。没有重新执行原生 DRC、格式校验或 Gerber 导出。文首客户端数据仅为既有软件 E3 记录。

| 检查项 | 验收判据 |
| --- | --- |
| 只读快检 | `inspect --pair A B` 可重复，无需 TOML。PD1、PD2、PD3 分别按 0.25、1.0、1.5 mm 计槽。缺省且未配置时给出 `QUICK_AUDIT_DEFAULT_PD2`。双距有区间和路径也保持要求值为空、禁止写回，退出 2。旁路短接退出 1，`fix --pair` 退出 64 |
| 可执行修复清单 | `inspection` 与预演 JSON 提供 `remediation`。逐项核对对象、坐标、步骤和复验命令，文本和离线 HTML 可读。半桥缺缓存，50W 板缺缓存且板框未闭合 |
| 体下开槽三态 | `UNDERBODY_VERIFIED` 允许在器件引脚之间搜索，`UNDERBODY_REVIEW_REQUIRED`、`UNDERBODY_FORBIDDEN` 保留凸包。XDS110 上 U42、U43 可搜索，U45 禁止。长候选被保护区截断时可缩短重试一次，所有障碍与双态判据重新检查 |
| 局部与完整范围 | 工况 A 只签核 `EXT_3V3 ↔ XDS_VCC` 的沿面 8.0、空气 4.0 mm，须有 `PARTIAL_BARRIER_SCOPE`。工况 B 覆盖 U45、U43 等隔离边，须以 `5V ↔ AGND` 约 0.940 mm 拒改。PCB 开槽不改变封装本体的爬电或电气间隙 |
| 原生证据 | `report --native-manifest` 核对板 UUID 和当前 PCB SHA-256。缺证据、绑定不符或明细不完整时保留 `UNMEASURED`。徽章的 DRC 结果与同规对照分列 |

省略 `--real-eprj3-dir` 时，`goal4_local_verification` 为 `EXTERNAL_NOT_PROVIDED`。指定目录后，脚本按板 UUID 定位，只将 XDS110 读入仓库外的临时副本。工况 A 核对写回前、复验后的 L1 距离区间、37 档报告和逐字节回滚。工况 B 及另两板核对预演拒改。以上测试配置仅确认软件回归条件，不构成安全签核。

## 验收范围

| 目标 | 已有证据 | 结论 |
| --- | --- | --- |
| G1 工程与规则读取 | 3 份 `.epro2` 离线校验与覆铜解析回归。3 套合成 `.eprj3` 读取原理图、封装、焊盘网络和隔离关系。继电器板从 `RULE_SELECTOR` 关联 `RULE.CREEPAGE` | 合成解析与单位断言通过。真实归档不计入隔离板实测 |
| G2 双距独立判定 | 继电器板 12 个跨域网络对，反激板 2 对，PoE 板 1 对。分别检查空气、名义沿面和最坏沿面 | E1/E2 目标断言通过，含窄槽桥接与仅空气不足 |
| G3 修复、拒改与回滚 | 预演不写盘，写回后重读槽、核对回执及备份，复算后逐字节回滚。两套反例均拒写 | E1/E2 闭环通过 |
| G4 复验与交付 | 37 档 HTML 数据与严格复验返回码已测；**3 / 3 真实 GPL-3.0 隔离 `.eprj3` 已完成 `JLCEDA Pro V4.1.148` 实机对照**，其中 `XDS110_高速隔离版` 已打通自动开槽→重开保留→`format.validate` 零新增→`checkDetailed` 零回归→真实 `GKO` Gerber 验槽→逐字节回滚闭环；三板原生 `RULE.CREEPAGE` 为 `0`（`NATIVE_RULES_NOT_COMPARABLE`），非 E4 实物打样 | **E3 已达标（原生规则不可比 / 非 E4）** |

**G4 实机同板复验需嘉立创 EDA 专业版 `V4.1.93+`**。`V4.1.70+` 仅保证内置 CLI，`V4.1.79+` 提供工程和文档就绪接口，`V4.1.93+` 提供 `checkDetailed`。验收时须核对版本、接口和同板证据，单独的客户端探测结果不能计入实测。

## I01–I08 已有回归证据

| 测试入口 | 可复核的范围 |
| --- | --- |
| [I01](tests/test_iter01_ux_attribution.py) | 最近空气接触点定位到 `J1.pad1 ↔ J2.pad1`。预演文本只展开违例或变化项，HTML 按网络对列出规则来源 |
| [I02](tests/test_iter02_codex.py) | `POURED.pourFill` 长度及描边宽度修正十倍尺度，`poured_mm(1) = pcb_mm(10) = 0.254 mm`。有父记录的真实覆铜 **85/85** 对齐，孤立缓存单列 |
| [I03](tests/test_iter03_gemini.py) | 超出父 `POUR` 或板框 0.01 mm 容差时，`POURED_OUT_OF_PARENT` 拒写。隔离器引脚分组、残缺引脚和旁路短接分别回归 |
| [I04](tests/test_iter04_codex.py) | 三态规则选择器区分匹配、不匹配、未知。未知作用域可能胜出或并列时以 `RULE_SELECTOR_UNRESOLVED` 阻断。原生零值不能豁免签核或空气要求 |
| [I05](tests/test_iter05_gemini.py) | Top-3 候选槽方案比较最坏裕量、槽数和面积，另列铜边余量。`detoured_slot_ids` 按实际路径转折归因，排除远槽与桥接槽。重读后显示实际 `FILL` ID |
| [I06](tests/test_iter06_codex.py) | 带孔圆焊盘（含通孔）按解析外缘精确计算空气间隙，沿面包络排除钻孔。继电器板单次规划的 Clearance 缓存使调用数 **588→12**，与无缓存参考的计划 ID、候选、路径和反事实一致 |
| [I07](tests/test_iter07_gemini.py) | HTML 网络对导航、毫米网格、动态比例尺、离线 JSON 导出及恶意网络名转义。断言覆盖导出页面和嵌入数据，浏览器交互需另验 |
| [I08](tests/test_iter08_codex.py) | 锁内绑定回执，替换前复核临时文件。`os.link` 独占发布回执副本，冲突或不支持硬链接时原始回执仍可回滚。此时可能为 `APPLIED / RECEIPT_COPY_FAILED / 2`，严禁重复写回 |

## I09 · 密集板定向回归

**本次实测为 `3 passed in 4.88s`，单次核心求解 0.097906 s，低于 3.0 s 目标。** 这是本机一次计时，不能外推到其他板型或硬件。该合成压力板只在 pytest 临时目录生成，不增加 G4 计数。

在仓库根目录复现 [I09 定向测试](tests/test_iter09_gemini.py)。

```powershell
$env:PYTHONPATH = "src"
$env:PYTHONDONTWRITEBYTECODE = "1"
$baseTemp = Join-Path ([IO.Path]::GetTempPath()) ("creepguard-i09-" + [guid]::NewGuid().ToString("N"))
pytest -q tests/test_iter09_gemini.py -p no:cacheprovider --basetemp $baseTemp
```

共两次定向 pytest 调用。首次通过 `PYTEST_ADDOPTS` 传入 Windows 临时路径时反斜杠被解析掉，建目录报 `WinError 5`，3 项均未进入测试体。第二次按上方命令直接传新路径，退出 `0`，无跳过。

- **核心计时**仅覆盖一次 `measure_pair_both_distances`，A/B 各 54 个独立铜图元，输入全部 10 条槽。另有 C/D 两个图元用于宽槽绕行对照，全板共 110 个。目标小于 3.0 s，超时打印实值并告警。读盘、建模、CLI 启动和 HTML 生成均不在该计时内。
- **路径判据**为 3 条双态有效宽槽、5 条双态桥接窄槽、2 条 1.05 mm 公差告警槽。A/B 空气 4.2 mm，名义沿面经 0.95 mm 桥接槽为 5.2 mm，最坏沿面改经缩至 0.85 mm 的告警槽为 4.2 mm。
- **确定性与导出**使用两个独立进程，`PYTHONHASHSEED` 分别为 19、97。完整 `inspect` JSON 和输出文本均一致。HTML 在 C/D 上验证了宽槽双态绕行、`v == 1`、37 档和 74 份完整 `air` 与基线一致。板有确定违例，`inspect` 和 `report` 均按预期退出 `1`。

## M7 历史执行记录

M7 在 Windows、Python 3.11 环境按 V2 权限执行。命令从仓库根目录运行。

```powershell
python benchmarks/synthetic/generate_synthetic.py
$env:PYTHONPATH = "src"
pytest -q tests/test_m7_e2e_benchmarks.py tests/test_cli_skeleton.py
```

1. 生成器退出 `0`，写出下列三套合成工程。
2. 首次定向 pytest 退出 `1`，5 项通过，3 项在创建 `tmp_path` 时遇到 `WinError 5`，未进入板级用例。
3. 为同一组测试指定全新的临时目录后重跑，退出 `0`，**8 passed in 9.86s**，无跳过。两次均禁用 pytest 缓存和 Python 字节码写入。最终运行通过 `test_real_verify_only` 在进程内以 `__main__` 和参数 `--verify-only` 执行 `benchmarks/real_projects/fetch_real.py`，退出 `0`。未另起第四次执行。

[验收测试](tests/test_m7_e2e_benchmarks.py)调用 `creepguard.cli.main`，逐步比对返回码和 JSON。写入、回执、备份和 HTML 均位于 pytest 临时目录，只在工程副本上操作。[版本和入口测试](tests/test_cli_skeleton.py)另核对模块帮助、参数错误码和两个版本声明。

## REAL_OPENSOURCE (.epro2, PARSER_REGRESSION) · 仅解析回归

[MANIFEST.json](benchmarks/real_projects/MANIFEST.json)中的 URL、许可和隔离筛查来自任务给定记录。下表为 M7 只读缓存实测。三个原包均无严格隔离器证据，均不计入 G4。

| 文件 | 许可 | 字节数 | SHA-256 匹配值 |
| --- | --- | ---: | --- |
| `DSP_C2000.epro2` | GPL-3.0 | 3,041,765 | `41e26a5220972bcbb4c3070cff504d89953375995a5cbab1005d6a0179560a4c` |
| `Loop0.epro2` | CERN-OHL-S-2.0 | 2,312,466 | `5901b18f3ba114c56fbe837918f7024895791dc4bb93ba75edfe4e4f5d864e20` |
| `DigitalCurrentPower.epro2` | MIT | 1,656,039 | `95c84b3a6f76d2b5e8b9bc7c839406ed3d18627d1d39e1bd19c1d6fc9809112b` |

I02–I03 按表中顺序核对有父记录的覆铜 25、42、18 组。无父记录的缓存分别为 0、46、14 组，按 `ORPHAN_POURED` 单独诊断，不计入 85/85。该尺度回归覆盖已观察的 `editVersion` 3.2.91 和 4.1.140。

下载地址指向分支。上游提交号未提供，清单以字节数和内容哈希锁定。`sayhellotojungle/openups` 因 `LICENSE_UNVERIFIED` 排除。另三项 V2 `.epro` 已转存为原生 `.eprj3`，仅纳入文首单列的外部 E3 记录。

## SYNTHETIC(E1/E2) · 三套合成工程

下表记录各工程 `pcb/main.epcb2` 的输入 SHA-256，板号见链接中的 `BENCHMARK_META.json`。工程树、PCB 文件与配置分别计算哈希。

| 工程 | PCB 输入 SHA-256 |
| --- | --- |
| [relay_220v_control](benchmarks/synthetic/relay_220v_control/BENCHMARK_META.json) | `c1b61518ba67da15574824b731a72a17ac20d7a77208d0fbd862a3124995f6a3` |
| [acdc_flyback_psu](benchmarks/synthetic/acdc_flyback_psu/BENCHMARK_META.json) | `16cb8dec03127bdcb25cb9987f309e58c2942bc056e1081e632e0e1956647902` |
| [poe_bms_driver](benchmarks/synthetic/poe_bms_driver/BENCHMARK_META.json) | `abe47d42f2c47ce43d97605454bccad64b7e8d8c12f74d64519538af146d0304` |

### 继电器板 · PC817 与 SRD-05VDC

`TRuleContext.CREEPAGE` 的长度独立换算，**1 单位 = 10 mil = 0.254 mm**。`unit` 只控制显示，PCB 坐标每单位 1 mil = 0.0254 mm。`AC_L ↔ GND` 的空气要求为 4.000 mm。合成沿面要求为 6.000 mm，原生规则原值 25 经 `rule_mm` 换算收紧到 6.350 mm。测试同时断言 `rule_mm(10) = 2.54 mm` 与 `pcb_mm(10) = 0.254 mm`。

| CLI 步骤 | 退出码 | 观测结果 |
| --- | ---: | --- |
| `inspect` | 1 | `CREEPAGE_FAIL`，名义与最坏沿面均失败，空气通过 |
| `fix --dry-run` | 0 | `PLANNED`，首选方案含 1 条槽，工程内容不变。I05 另列 Top-3 方案 |
| `fix --apply --receipt` | 0 | `APPLIED`，计划 ID 一致，追加 1 个 `FILL`，层 12、`SOLID`、数字 `groupId=0`、`zIndex=-1`。名义宽 1.20 mm，最坏宽 1.00 mm |
| `verify --receipt` | 0 | 12 对全部通过。关键对名义沿面 [7.111, 7.118] mm，最坏沿面 [6.910, 6.916] mm。空气前后均为 4.200 mm |
| `verify --receipt --require-native-drc` | 2 | 实际探测缺客户端，`CLI_NOT_INSTALLED`，`status=UNMEASURED`，`geometry_status=PASS` |
| `report --receipt --out` | 0 | `SYNTHETIC(E1/E2)`，`fixed=1`。核对全部 37 档宽度、双态数据、空气不变及 PCB 哈希 |
| `rollback --receipt` | 0 | `RESTORED`，PCB SHA-256 回到输入值，工程文件逐字节一致 |

M7 该次写回后的 PCB SHA-256 为 `b15ab28eccdd749fcd33db812f0cf3747593a3329a2b6ffac9ed1e19285e0c54`。槽记录 ID 每次随机生成，复跑应与当次回执比对。几何区间由 CLI 的整数 µm 转为 mm，判定在舍入前完成。

### 反激板 · 两个独立反例

- `inspect` 退出 `1`。T1 的 `BUS_P ↔ SEC_P` 触发 `TOLERANCE_MARGIN_WARNING`。槽宽 1.05 mm 时沿面为 [8.405, 8.412] mm，最坏 0.85 mm 低于 1.00 mm 计槽门槛，沿面降至 4.200 mm，低于 6.000 mm。空气通过。
- CY1 的 `PRI_RET ↔ SEC_RET` 两态沿面均满足 2.500 mm 要求。空气为 3.000 mm，要求 4.000 mm。`fix --apply` 退出 `1`，`REFUSED / CLEARANCE_FAIL`，建议沿 [1, 0] 至少移开 1.000 mm。PCB 哈希及全部文件不变。

### PoE/BMS 板 · ISO7741

- 默认配置的 `inspect` 和 `fix --apply` 均退出 `1`。`AUX_SENSE` 触发 `UNKNOWN_DOMAIN`。`POE_TX ↔ BMS_RX` 的 0.95 mm 槽两态均被桥接，实际沿面路径穿过槽内，长度 4.200 mm，沿面失败、空气通过。
- `creepguard_unconfirmed.toml` 仅为隔离签核门禁而给测试点指定合成域，设置 `spec_confirmed=false` 和 `basis="待确认"`。`fix --apply --config` 退出 `2`，`REFUSED / SPEC_UNCONFIRMED`，同时报告 `RULE_UNVERIFIED`。两个拒写场景均无文件变化。

## 导师建议 06 · 同网络对、同阈值对照（历史记录）

`PYTHONPATH=src pytest -q tests/test_m5_plan_write_native.py` 定向复跑 **56 项通过**。离线 Stub 按无序网络对核对爬电阈值，允许绝对差 ≤ 1e-6 mm。6.0 mm 与 1.0 mm 失配时，即使 DRC 差异为空，仍返回 `RULE_MISMATCH` 并记录 `rule_diffs`。几何通过时总结果为 `UNMEASURED / 2`，已有几何失败时保留 `FAIL / 1`。原生规则经 `rule_mm` 换算一致且其余证据齐全时，Stub 对照通过。实机仍为 **`UNMEASURED / CLI_NOT_INSTALLED`**。

## I09 当时的未测边界

I09 仅授权上述定向测试。没有执行全量 pytest、I01–I08 复跑、独立 MCP 会话、浏览器交互、联网下载、安装流程、原版标准复核、原生格式验证、客户端 DRC 或制造文件复验。`spec_confirmed=true` 在合成用例中仅适用于测试约定。未核验标准条目仍按 `RULE_UNVERIFIED → UNMEASURED` 禁写。

默认运行 `python benchmarks/verify_all.py` 或追加 `--json` 时只校验本地缓存、探测客户端并在临时副本演练三套合成工程。缺缓存项标为 `UNMEASURED`，脚本仍可能退出 `0`。指定外部目录可另做本地几何复验，不能据汇总退出码推定实机通过。详见 [README](README.md)。
