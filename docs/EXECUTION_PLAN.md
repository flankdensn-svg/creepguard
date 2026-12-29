# CreepGuard 工程执行蓝图（C01–C10 磋商定稿）

- **作品名称**：`CreepGuard：PCB安规爬电间隙与自动开槽工具`
- **赛道**：嘉立创EDA AI驱动硬件开发工具生态热身赛 — **工具生态赛道**
- **核心定位**：可复验、可拒改、可回滚的 PCB 高压隔离几何验证与修复引擎——主打 **“真实板上能修、能拒改、能复验”**。
- **话题标识**：`#嘉立创EDA AI生态热身赛`
- **协议**：MIT License（仓库不打包 GPL/CERN 第三方原工程二进制，统一由 `benchmarks/real_projects/MANIFEST.json` + `fetch_real.py` 校验拉取）

---

## 一、不可违背的红线（L1/L2）

1. **严禁宣称“嘉立创原生只能测直线”**：官方 `.epcb2` 规则格式 `TRuleContext`（`https://prodocs.lceda.cn/cn/format/schemas/t-rule-context/`）已定义 `CREEPAGE`（`creepageDistance`、`ignoreLayer`、`unit`）。格式支持不等于实机 DRC 功能已验证；本工具读取并尊重原生 `CREEPAGE` 规则，并与实机原生 DRC 做同板同规则对照。
2. **Creepage 与 Clearance 必须独立计算、独立判定**：开槽只延长沿面爬电路径，同面导体间空中电气间隙仍可跨槽直达；严禁混淆或同步变绿。
3. **严禁混算 `TRuleContext` 单位与 PCB 几何单位**：
   - `rule_mm(x) = 0.254 * x`（`TRuleContext` 长度 `1 单位 = 10 mil = 0.254 mm`，`unit` 仅控制显示）；
   - `pcb_mm(x) = 0.0254 * x`（PCB 几何坐标 `1 单位 = 1 mil = 0.0254 mm`）；
   - 两者必须实现为独立强类型函数/类型，并配 10 倍误差回归单测。
4. **E0–E4 真实性红线**：
   - 本机未安装 `lceda-pro` 客户端时，所有需要原生客户端的校验（尤其 `verify --require-native-drc` / `--native-compare`）必须诚实返回 **`UNMEASURED` / `CLI_NOT_INSTALLED`（退出码 `2`）**，同时保留已知几何 `FAIL`；严禁伪造实时 DRC 通过结果；
   - 真实开源工程（`benchmarks/real_projects/`）与合成/构造工程（`benchmarks/synthetic/`，标 `E1/E2`）严格分列，严禁合成冒真；
   - 未逐行核对原版标准正文的条目一律标 `RULE_UNVERIFIED → UNMEASURED`，禁写回。

---

## 二、包与目录结构（单责分文件）

```text
E:\codex-gemini\creepguard\
├── pyproject.toml                  # Python >=3.11，最小依赖，console_scripts creepguard
├── LICENSE                         # MIT License
├── README.md                       # 中文主说明（含 #嘉立创EDA AI生态热身赛、安装、运行、预期结果）
├── ACCEPTANCE.md                   # 目标验收表（G1–G4 逐项映射实测命令与证据等级）
├── .gitignore                      # 忽略缓存/备份/临时输出/真实原包缓存
├── docs/
│   └── EXECUTION_PLAN.md           # 本文档（10 轮磋商定稿蓝图）
├── skills/
│   └── creepguard/
│       └── SKILL.md                # AI Agent 安全调用技能说明（禁止跳过 UNMEASURED/代用户确认写盘）
├── src/creepguard/
│   ├── __init__.py
│   ├── units.py                    # 强类型 rule_mm(x)=0.254x / pcb_mm(x)=0.0254x 隔离转换
│   ├── log.py                      # V3/V4 日志解析、`(doc_uuid, norm_id)` 归并、大 ticket/大 client 胜、DELETE_DOC 撤销
│   ├── reader.py                   # `.eprj3` 目录与 `.epro2` zip/`.epru` 统一只读加载（含源哈希）
│   ├── model.py                    # `BoardIR` / `SchematicIR`、封装实例化、`PAD_NET`、内嵌槽、弧线离散化
│   ├── selector.py                 # `RULE` 键式 ID 还原、`RULE_SELECTOR` 按 `ruleOrder` 升序关联、`CREEPAGE` 规则读取
│   ├── domain.py                   # 隔离域/网络电位/绝缘等级三解耦多关系图、`PairRule[]`、`creepguard.toml`、`UNKNOWN_DOMAIN`
│   ├── rules.py                    # 封闭对象规则表（`IEC 60664-1:2020`、`IEC 62368-1:2023`、`IPC-2221B`）与 `RULE_UNVERIFIED`
│   ├── fab.py                      # 嘉立创工艺模型（普锣 ±0.2mm、无铜槽 ≥1.0mm、铜距下限 0.2/建议 0.3/默认 0.4、双态 w/w-0.2）
│   ├── air.py                      # 空中电气间隙独立求解（圆/跑道精确轴距减半径，连续边界最近点）
│   ├── creep.py                    # 沿面爬电连续端点可见图 + Dijkstra + `covers` 判交 + 双包络 `[L, U]` (`U-L < 0.05mm`)
│   ├── plan.py                     # Beam Search（束宽 4 / 最多 3 槽）整批重算验收、规范拒改码、反事实对比与最小移件建议
│   ├── write.py                    # 独占锁 + 双哈希校验 + 段尾追加 `FILL(12, SOLID, groupId=0, zIndex=-1)` + atomic replace + `STALE_FILE` 回滚
│   ├── schema.py                   # 纯 Python 本地策略校验（记录官方 `t-pcb-fill.json` `groupId` 类型冲突）+ 可选 `validate.js` 桥接
│   ├── native.py                   # `lceda-pro` CLI 探测、`--help`/`doc` 自省、`checkDetailed` 多重集指纹 diff、`native_compare`
│   ├── receipt.py                  # `receipt.json` 证据链读写（SHA-256、规则快照、前后双距、DRC diff、证据等级）
│   ├── report.py                   # 单文件零 CDN 交互式 HTML（整数 µm 37 档逐档双算滑杆、`<`→`\u003c` + `textContent` 防 XSS）
│   ├── mcp.py                      # 零依赖 UTF-8 换行 JSON-RPC 2.0 stdio MCP Server（2024-11-05 & 2025-03-26 批量、6 `cg_` 工具）
│   └── cli.py                      # `creepguard` CLI（`doctor`/`inspect`/`fix`/`verify`/`rollback`/`report`/`mcp`；argparse 错参返 64）
├── benchmarks/
│   ├── real_projects/
│   │   ├── MANIFEST.json           # 锁定 URL、commit、许可依据、SHA-256、板号（不含 GPL/CERN 原包）
│   │   └── fetch_real.py           # 只读下载并校验 SHA-256 至 `.gitignore` 的 `cache/`
│   └── synthetic/                  # 构造/合成强弱电与 Known-Bad 反例工程（显式标 E1/E2）
└── tests/                          # 全模块单元测试、解析真值测试、10 倍单位回归、CLI/MCP/HTML 端到端测试
```

---

## 三、依赖与退出码契约

- **运行时最小依赖**：`shapely`、`networkx`（按需 `numpy`、`scipy`）；**解析、Schema、CLI、MCP、HTML、日志、事务写回全部零新增依赖（纯 Python 3.11 stdlib）**；`pytest` 仅 dev。
- **退出码契约**：
  - `0`：`PASS`（全部目标通过且无阻断性未测项）；
  - `1`：`FAIL`（存在确定性违例，优先级 `FAIL > UNMEASURED > PASS`）；
  - `2`：`UNMEASURED`（缺必需证据；且 `verify --require-native-drc` / `--native-compare` 在缺客户端时固定返回 `2 / CLI_NOT_INSTALLED`，同时 JSON 内保留已知几何 `FAIL`）；
  - `64`：CLI 参数错误（避免占用 `2`）。
- **核心拒改码**：`CLEARANCE_FAIL`、`COPPER_HIT`、`WEB_FAIL`、`KEEP_OUT`、`REPOUR_REQUIRED`、`SEARCH_LIMIT`、`TOL_UNKNOWN`、`UNKNOWN_DOMAIN`、`MISSING_POURED_CACHE`、`RULE_UNVERIFIED`、`STALE_FILE`。

---

## 四、第一版（`v1.0.0`）M1–M7 提交序列

| 里程碑 | 交付内容 | 硬验收门禁 |
| :---: | :--- | :--- |
| **M1** | 骨架、MIT `LICENSE`、中文 `README.md`、`ACCEPTANCE.md`、`.gitignore`、`pyproject.toml`、`cli.py` `--help` 骨架 | `pip install -e .` 或 `PYTHONPATH=src` 可跑 `creepguard --help` 返 0 |
| **M2** | `units.py`、`log.py`、`reader.py`、`model.py`、`selector.py` + 单测 | `.eprj3`/`.epro2` 双读；V4 同票大 client 胜 + 文档复活；10 倍单位回归（10→2.54 vs 0.254mm）；缺 `POURED` 拒写；实测 `DSP_C2000`/`Loop0` 真实 `.epro2` |
| **M3** | `domain.py`、`rules.py`、`fab.py` + 单测 | 多关系图隔离切分、`PairRule`、`ruleOrder` 小序优先、零值不判过、未知域拒写、PD2/PD3 公差边界（1.0→0.8 / 1.2→1.0 / 1.6→1.4 / 0.39） |
| **M4** | `air.py`、`creep.py` + `tests/test_geodesic.py` | 3 个闭式解析真值（4.0、`2+2√1.01≈4.0100`、`2√3+π/3-0.4≈4.1113`）落入 `[L, U]` 且 `U-L < 0.05mm`；窄槽桥接失效 |
| **M5** | `plan.py`、`write.py`、`schema.py`、`native.py`、`receipt.py` + 单测 | Beam Search 整批双态双过才写、反事实拒改与移件建议、锁+双哈希原子写回与 `STALE_FILE` 回滚、DRC `AAB→ABB` 多重集判回归、缺 CLI 返 2 保留 FAIL |
| **M6** | `report.py`、`mcp.py`、`cli.py`、`skills/creepguard/SKILL.md` + `tests/test_cli_mcp_html.py` | 单文件零 CDN 37 档滑杆 HTML（防 XSS）；MCP 纯换行 JSON 双版协议 + 批量请求 + 6 `cg_` 工具拒未授权写；`fix` 默认 dry-run |
| **M7** | `benchmarks/real_projects/` (`MANIFEST.json` + `fetch_real.py`) + `benchmarks/synthetic/`（≥3 套强弱电合成板 + 全反例）+ 全链路验收 & `git tag v1.0.0` | `pytest -q` 全绿；端到端 `inspect→fix --apply→verify→report→rollback` 通过；`ACCEPTANCE.md` 与 `README.md` 实测口径一致 |

---

## 五、Phase 3：10 轮交替主导迭代规划（I01–I10）

> 奇数轮（1/3/5/7/9）由 **Gemini 提修改意见** → Codex 执行；偶数轮（2/4/6/8/10）由 **Codex 只读审查提修改意见** → Codex 执行。每轮独立 Commit、全量 `pytest` 与 CLI 复验，冻结公共契约。

建议演进主线：`I01 真板标注与解析增强` → `I02 日志差分与边界健壮性` → `I03 隔离器识别与多通道覆盖` → `I04 规则冲突与标准表核验加固` → `I05 槽形优化与多候选排序` → `I06 双包络剪枝与性能优化` → `I07 交互式 HTML 路径可视化增强` → `I08 并发/锁/回滚安全加固` → `I09 实机同板对照协议与制造文件核验` → `I10 冷启动复现与四端口径终审`。
