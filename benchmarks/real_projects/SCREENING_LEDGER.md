# 真实开源工程筛选与验证总台账（SCREENING_LEDGER）

#嘉立创EDA AI生态热身赛

> **严禁挑选性报喜**：本台账如实记录全部已筛选的真实开源工程（含已验证、解析回归、非隔离功率板、许可未核排除项），以及 `JLCEDA Pro V4.1.148` 实机覆铜重建与转换结果。所有第三方工程原件、转存 `.eprj3` 及制造包均存放在本 MIT 仓库之外，**未提交任何第三方设计文件或铜皮几何**。

---

## 一、汇总统计（截至 2027-01-01，纯软件 E3 级，无实物打样 E4）

| 分类 | 工程数量 | 独立上游仓库数 | 说明 |
| :--- | :---: | :---: | :--- |
| **已核查许可 + 真实隔离/高压 `.eprj3`（E3）** | **5** | 1（`Epiphany-Leave` 锁定 commit `1e0df006`） | 3 块既有 G4 + 2 块新增转换（`级联多电平`、`差分采样`） |
| **已核查许可 · 非隔离解析回归（`.epro2` / `.eprj3`）** | **5** | 5（含 `Epiphany-Leave`、`Het-Bhavsar`、`Yirayi`、`ypoflyer`、`makoshan`） | 均实测通过解析，但无严格电气隔离器件，**绝不计入隔离板数** |
| **已筛选排除 · 非隔离/文字误命中** | **2** | 2（`9DHans/PJ-CNPC`、`physicsexpert/MasterEasyEDA`） | 仅含“旋转变压器”丝印文字或“模数地隔离”地分割字样 |
| **已筛选排除 · 许可未核实 (`LICENSE_UNVERIFIED`)** | **2** | 2（`sayhellotojungle/openups`、`RimoAccelerator/SAKANA`） | 无明确 LICENSE 文件或许可声明，严禁入库或计入指标 |
| **合计透明披露筛选样本** | **14** | **9 个独立上游仓库** | 真实反映开源生态现状与工具边界 |

> **关键发现（诚实披露）**：在当前公开 GitHub 检索可核查许可且格式兼容的 EasyEDA Pro 仓库中，**绝大多数带隔离芯片的真实开源板仍集中于少数硬核电源/电力电子仓库或 OSHWHub 平台（未托管在 GitHub）**。本台账严格拒绝拿非隔离板或无许可仓库凑数；后续跨作者隔离样本扩充将继续依赖 `outreach/` 中已列出的 OSHWHub 授权私信渠道。

---

## 二、真实隔离 / 高压 `.eprj3` 工程明细（E3，全量已转存 `JLCEDA Pro V4.1.148`）

| 工程 / 板名 | 上游来源 & 许可 | 大小 / 原件 SHA-256（前 12 位） | 拓扑与隔离依据 | `prepare` / 实机输入状态 | CreepGuard 结论与核心指标 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`XDS110_高速隔离版.eprj3`** (`PCB1`, `80×53.2 mm`) | `Epiphany-Leave` `1e0df006` · **GPL-3.0** | `334,347 B` · `4152672a1915` | `U43 CA-IS3741HW`、`U42 CA-IS3742HW`、`U45 B0505S-1W` | 输入就绪；`U42/U43=VERIFIED`，`U45=FORBIDDEN` | **工况 A（`EXT_3V3↔XDS_VCC`）**：自动开 `1.600 mm` 槽，L1 沿面 `[6.382,6.383] → [8.312,8.319]`（名义）/ `[8.174,8.180]`（最坏 `1.4 mm`）`PASS`，`format.validate 323→323 (delta=0)`，重开 `layer12Count=1`，`checkDetailed` 零回归，`verify --fab` 新包 **`fab=PASS`**（宽差 `+0.00000 mm`、轴长差 `-0.00001 mm`）、旧包 **`fab=FAIL`**，字节级回滚 `RESTORED`<br>**工况 B（`U45+U43` 完整带）**：`5V↔AGND` `0.940 mm` → **`REFUSED / CLEARANCE_FAIL`** |
| **`IPT60R028G7半桥模块.eprj3`** (`PCB9`, `45.6×41.5 mm`) | `Epiphany-Leave` `1e0df006` · **GPL-3.0** | `124,787 B` · `025bb8056e0f` | `U1 2EDF7275K`、`U4 隔离迷你变压器`、`Q1/Q2 600V CoolMOS` | **原件**：`MISSING_POURED_CACHE`（`e485 L2 AGND`, `16/17`）<br>**实机副本重建后**：`V4.1.148 rebuildAllCopperRegions()` + `save()` (`94d11593…→e1d4112a…`, `1,050,674→1,133,015 B`) → **`17/17`，`MISSING_POURED_CACHE` 清零！** | 解锁真实距离：`+400V↔+12V` **L1 `[2.572, 2.573] mm`**（`POURED:e494 ↔ C1`）、**L2 `[1.460, 1.461] mm`**（`FILL:e472 ↔ LINE:e237`）→ 证实仅靠开槽无法满足高耐压空气间隙，保持诚实拒改 |
| **`辅助电源.eprj3`** (`50W功率平板变压器`) | `Epiphany-Leave` `1e0df006` · **GPL-3.0** | `362,466 B` · `98d79e6b0d19` | `U4 50W 平面变压器`、`U6 EL1019`、`U2 1nF Y电容` | `MISSING_POURED_CACHE`（`e578 L2 +12V`）+ `MISSING_OUTLINE`（24 段 / 4 个异常端点坐标） | 精准输出修复清单与端点坐标，原板诚实拒改 |
| **`级联多电平.eprj3`** (`PCB1`) *(新增)* | `Epiphany-Leave` `1e0df006` · **GPL-3.0** | `104,523 B` · `d3599333d503` | `IKW40N60H3` 600V IGBT + `B3M040065H` 650V SiC + `U1/U2 级联H桥驱动` | **输入就绪**（有效闭合板框，无缺覆铜缓存，`57` 器件 / `886` 铜图元） | 快检 `DC+ ↔ DC-`：**L1 `[0.000, 0.000] mm`**（`C5.e9:e5 ↔ FILL:e243`）、**L2 `[4.000, 4.001] mm`**（`FILL:e366 ↔ FILL:e308`）；待人工核对 `C5` 与 `FILL` 接触及域签核 |
| **`差分采样.eprj3`** (`PCB`/`PCB1`/`PCB4`) *(新增)* | `Epiphany-Leave` `1e0df006` · **GPL-3.0** | `189,837 B` · `db9a250d41d1` | `U1 NSM2015`（纳芯微 SOIC-16 隔离霍尔电流传感器） | 3 块板均报 `MISSING_OUTLINE` | 诚实拒改；同时发现 **`NSM2015` 尚未收录进 `_PACKAGE_MODELS`**（真实型号缺口，已留档） |

> 注：以上 5 块真实工程的原生 `RULE.CREEPAGE` 规则数在已对照的 3 块原板上均为 `0`（`NATIVE_RULES_NOT_COMPARABLE`）。

---

## 三、独立多来源非隔离解析回归样本（`PARSER_REGRESSION`）

| 仓库 / 文件 | 许可 | 格式 / 规模 | 实测结论（诚实不凑隔离计数） |
| :--- | :--- | :--- | :--- |
| `Epiphany-Leave` / `DSP_C2000.epro2` | GPL-3.0 | `.epro2`（`3,041,765 B`） | 4 板 F280049 控制板，`0` 严格隔离器件，`25/25` 有父覆铜对齐 |
| `Het-Bhavsar/loop0` / `Loop0.epro2` | CERN-OHL-S-2.0 | `.epro2`（`2,312,466 B`） | 4 板穿戴板（`editVersion 4.1.140`），`0` 严格隔离器件，`42/42` 有父覆铜对齐 |
| `Yirayi/DigitalCurrentPower` / `DigitalCurrentPower.epro2` | MIT | `.epro2`（`1,656,039 B`） | 1 板恒流电源，`0` 严格隔离器件，`18/18` 有父覆铜对齐 |
| `ypoflyer/Power-uTrace` (`740c005f`) / `Power-uTrace.eprj3` *(新增)* | **CC-BY-NC-SA 4.0** | **原生 `.eprj3`**（`223` 器件 / `5,202` 铜图元） | 跨作者大规模原生 `.eprj3` 解析通过，闭合板框、`0` 缺覆铜缓存、`0` 严格隔离器件 |
| `makoshan/OpenEMG` (`ac3a4a08`) / `OpenEMG_v0.01_DualBoard.epro2` *(新增)* | **MIT / CERN-OHL-S-2.0** | `.epro2`（`2,426,921 B`） | 双板（`128` + `150` 器件），无严格隔离器件；板 1 诚实识别 `MISSING_OUTLINE` |

---

## 四、已排除候选（文字误命中 / 许可未核）

| 仓库 / 文件 | 许可 | 排除原因 |
| :--- | :--- | :--- |
| `9DHans/PJ-CNPC` (`8ddb38f4`) / `BLDC-V2.9-验证板01.epro` | MIT | 关键字“变压器”仅命中丝印“旋转变压器”与功率电感分类标签，非电气隔离器件 |
| `physicsexpert/Master-chapter-EasyEDA-Professional-Edition-course-open-source-materials` (`87f2af34`) / `ProPrj_stm32电赛单片机开发板_2025-02-17.epro` | GPL-3.0 | 关键字“隔离”仅命中“模数地隔离”标注，无电气隔离器件 |
| `sayhellotojungle/openups` / `openups_hardware.epro2` | `LICENSE_UNVERIFIED` | 无 LICENSE 文件，含 `ISO1640/PC817` 仍严格排除 |
| `RimoAccelerator/SAKANA` (`7042505e`) / `ProPrj_SAKANA_2026-03-20.epro2` | `LICENSE_UNVERIFIED` | 无 LICENSE 文件或 README 许可声明，且 v2.0 `.epro2` 扫描出 `0` 条严格隔离边 |
| `gitee.com/Lon/Lon_Mi_Bridge` | 未核 | 检索命中但实时访问返回 `HTTP 404` |
