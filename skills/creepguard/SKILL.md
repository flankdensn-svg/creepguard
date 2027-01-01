---
name: creepguard
description: 用 CreepGuard CLI 或 MCP 检查嘉立创 EDA 工程的 PCB 爬电距离和电气间隙，预演开槽、复验、生成离线报告，并在用户授权后处理写回与回滚。
---

# CreepGuard 1.1.0 操作手册

#嘉立创EDA AI生态热身赛

[验收记录](../../ACCEPTANCE.md) · [实机对照指南](../../docs/NATIVE_COMPARE_GUIDE.md) · [三分钟演示分镜](../../docs/DEMO_SCRIPT.md) · [离线验收脚本](../../benchmarks/verify_all.py)

## 读取和预演

- 先运行 `creepguard doctor --json`，记录依赖、原生客户端状态和 Schema 冲突。不要将探测成功当作实时 DRC 通过。
- 从零配置时先用 `creepguard init P --format text` 查看 TOML。多板加 `--board UUID`，需要保存时用 `creepguard init P --board UUID --out NEW.toml`。输出路径须为新文件，遇到 `CONFIG_EXISTS` 保留原件。默认 JSON 中的 `DRAFT` 和退出 0 只表示生成成功，几何仍为 `UNMEASURED`。每个配对均为 `spec_confirmed = false`，域为 `UNKNOWN`。请责任人逐项核对网络、工作电压、绝缘类型、距离要求及其依据。
- `差分采样.eprj3` 的 NSM2015 按 `ISOLATED_SENSOR` 识别，默认 `UNDERBODY_FORBIDDEN`。核对两侧引脚分组，保留器件体下保护。即使能起草配置，存在 `MISSING_OUTLINE` 时仍须先处理板框。
- 执行 `creepguard prepare P --format text`，检查闭合板框及覆铜缓存。`READY` 不表示距离合格。只读结果中的 `missing_pours` 和 `remediation` 可用于定位待修区域。
- 运行 `creepguard inspect P --format json`。P 可为工程目录、.eprj3 文件或只读 .epro2。默认读取工程目录或归档旁的 creepguard.toml。需要时给 inspect、fix、verify、report 指定相同的 `--config C`。多板工程用 `--board UUID` 选择目标，复验时用对应回执定位。
- 没有 TOML 时，用 `creepguard inspect --pair NET_A NET_B P --format text` 快检，可重复传 `--pair`。可选 `--pd PD1|PD2|PD3` 只改变计槽门槛。没有参数和配置时按 PD2 计槽并标记 `QUICK_AUDIT_DEFAULT_PD2`。报告真实区间、最近导体、路径和域告警。距离要求为空，退出 2，有旁路短接时退出 1。不得把快检转为写回请求。
- 查看 `remediation` 或 HTML 的可执行修复清单，按层和 ID 核对覆铜缓存、按端点闭合板框，空气不足时给出移件建议。核对命令中的工程路径和网络名，再在副本上复验。源码环境需先将 `src` 加入 `PYTHONPATH`。
- 核对 `barrier_scope.uncovered_edges`。若有 `PARTIAL_BARRIER_SCOPE`，明确说明局部网络对通过不代表完整隔离带通过。PCB 开槽无法增大封装本体外侧的爬电距离或电气间隙，须按器件手册单独核验。
- 只对 `UNDERBODY_VERIFIED` 搜索体下通道。`UNDERBODY_REVIEW_REQUIRED` 和 `UNDERBODY_FORBIDDEN` 均保护凸包。具体型号且引脚完整的已声明数字隔离器、光耦默认允许搜索，系列兜底和自定义器件待复核，变压器、继电器、隔离电源、X/Y 电容默认禁止。仅依据用户核实的器件资料在 `[overrides.components.REF]` 设置 `underbody_slot`，可取 `VERIFIED`、`REVIEW_REQUIRED`、`FORBIDDEN` 或带 `UNDERBODY_` 前缀的值。
- 检查每个网络对的规则依据、名义和最坏值。严禁跳过 `UNMEASURED`。遇到未知域、规则未核验或证据缺失，保留原因并停止写回。不得自行补签 spec_confirmed 或编造 basis。
- 使用 `fix --format text` 时运行 `creepguard fix P --dry-run --format text`。核对最近焊盘、Top-3 候选槽方案、最坏裕量、面积、铜边余量、绕槽 ID 和移件建议。候选不足三个时按实展示。用 `creepguard fix P --dry-run` 读取完整 JSON，检查 `planId`、`diff.alternatives`、双态及反事实结果。`PLANNED` 只代表预演。归档须先由用户导出为含 `pcb/*.epcb2` 的独立工程副本。

- 选槽用 `fix P --dry-run --profile max_margin|min_cut|balanced`。默认 `max_margin` 最大化最小裕量。`min_cut` 优先少槽、短槽，`balanced` 优先保留受空气余量限制的 0.25 mm 裕量再减小切削面积。核对总长度、面积和最小裕量，写回时沿用预演的策略。`min_cut` / `balanced` 不代表板件机械刚度认证。
- 可加 `--offset-stress 0.20` 查看整批槽轴向、法向各 ±0.20 mm 的 `sensitivity.collapsed_directions` 和障碍码。离散四向压力测试不能证明连续全方向最坏情况。连续保守下界请单独配置 `fab.position_err_mm`，勿把槽宽公差 `slot_width_tol_mm` 当成位置误差。

### I01–I08 判读要点

- `TRuleContext.CREEPAGE` 的 `creepageDistance` 独立换算，**1 单位 = 10 mil = 0.254 mm**，`unit` 只控制显示。PCB 坐标及父 `POUR` 轮廓每单位 1 mil = 0.0254 mm。三态规则选择器区分匹配、不匹配、未知。未知作用域可能胜出或并列时保留 `RULE_SELECTOR_UNRESOLVED`，禁止强行回退或用零值豁免。
- 已回归版本的 `POURED.pourFill` 使用十倍尺度修正，真实缓存中有父记录的覆铜 **85/85** 对齐。孤立记录另计。越出父区或板框容差时以 `POURED_OUT_OF_PARENT` 拒写。
- 带孔圆焊盘（含通孔）按解析外缘精确计算空气间隙，钻孔从沿面接触区扣除。继电器板规划中 Clearance 缓存减少了求解调用（**588→12**），只在铜形不变的本次规划内复用。核对 `detoured_slot_ids` 的实际绕槽归因，区分有效槽、实际绕行与窄槽桥接。

## PCB 只读定位

1. 在仓库根目录运行 `python scripts/build_eext.py`。在嘉立创 EDA 专业版「扩展管理器」导入并启用 `dist/creepguard-companion-1.1.0.eext`。激活目标 PCB，选择「CreepGuard → 打开隔离检查面板...」。
2. 离线导入 `prepare`、`inspect`、`fix --dry-run` 的 JSON 或本地 HTML 导出的 `creepguard-evidence.json`。若需实时检查，运行 `creepguard serve P [--config C] [--board UUID] [--port 18765]`。服务仅绑定 `127.0.0.1`，将启动行中的 `url` 和 `token` 填入面板并连接校验。不要转发令牌或记录到报告中。结束后按 Ctrl+C 关闭。
3. 核对当前板和报告 UUID，再检查保存版本。缺失或不一致时停止定位，请重新选择工程或导出报告。选中两网络的快检仅测距，保留 `UNKNOWN_DOMAIN`、`PARTIAL_BARRIER_SCOPE` 等限制。核对 `underbody_policy` 与封装本体爬电边界。
4. 点击「检查覆铜/板框就绪」。`POST /api/prepare` 仅接受 `{}`。若有 `MISSING_POURED_CACHE`，点击「定位修复清单坐标」核对包围盒、网络与层。服务不提供覆铜重建。
5. 预演可选最大裕量、均衡减槽或最小切削。`POST /api/plan-preview` 仅允许 `profile` 和 `offset_stress` 两个可选字段，例如 `{"profile":"balanced","offset_stress":0.20}`。面板压测值须大于 0 且不超过 5 mm，留空跳过。报告 `geometry_before`、方案状态、`diff.alternatives` 的排名与切削量，并单列 `sensitivity` 的失效方向、最坏区间、裕量和障碍。没有压测结果时不可记为四向通过。
6. 选择网络对高亮双路径，查看候选槽，最后清除标记。面板每次调用标记接口前重新核对板 UUID。请求体最多 64 KiB，未知字段返回 HTTP 400，结果为 `read_only=true`、`write_allowed=false`。扩展和服务均无写回、应用、回滚接口，禁止把面板操作视为写回授权。

## 写回与复验

**实机同板复验需嘉立创 EDA 专业版 `V4.1.93+`**。先核对客户端版本和接口。`V4.1.70+` 仅保证内置 CLI，`V4.1.79+` 提供工程和文档就绪接口，`V4.1.93+` 提供 `checkDetailed`。缺少所需接口时保留原生 `UNMEASURED`。

只在用户明确批准具体工程副本和本次方案后运行 `creepguard fix P --apply --receipt R.json`。回执副本须用新路径，`os.link` 独占发布。记录回执、备份、前后 SHA-256。若返回 `APPLIED / RECEIPT_COPY_FAILED` 且退出 `2`，PCB 已写入。使用响应 `receipt` 指向的原始回执，禁止重试写入或使用冲突文件。若工程或配置变化，重新预演并确认。回滚需要单独授权，使用 `creepguard rollback P --receipt R.json`。遇到 `STALE_FILE` 停止，保留现场，禁止强制覆盖。

| 操作 | 安全调用与核对 |
| --- | --- |
| 几何复算 | `creepguard verify P --receipt R.json`。可用 `--before B` 指定基线工程、inspect JSON 或 DRC JSON。核对规则快照、板号、哈希与已写入的槽记录 |
| 就绪检查与覆铜重建 | `creepguard prepare P --format text`（只读查缺覆铜/板框）；重建须用 `creepguard prepare P --out-dir NEW_DIR --rebuild-pours --session <id>`（强制新副本目录、核验 UUID 并重读磁盘 SHA-256；`save()` 返回 `true` 但未落盘时返 `DISK_SAVE_UNCONFIRMED`）。多源真实工程筛选见 [SCREENING_LEDGER.md](../../benchmarks/real_projects/SCREENING_LEDGER.md) |
| 制造包反向验槽 | `creepguard verify P --receipt R.json --fab gerber.zip`。支持 `.zip` / `.GKO` / `.GM1` 白名单方言，配准外框、查 PTH `G85` 金属化冲突、校验槽宽/长度/轴差，并用实际 Gerber 槽重算双态爬电。不支持方言返回 `UNMEASURED / FAB_FORMAT_UNSUPPORTED`（非通用 CAM/Gerber LVS） |
| `verify --session <id>` | `creepguard verify P --receipt R.json --require-native-drc --session <id>`。先由用户打开副本并激活目标 PCB。将占位符替换为匹配路径的实际会话 ID。单传 `--session` 不触发实时 DRC。核对 `ACTIVE_PCB`、会话、完整路径、UUID 与同步状态，禁止自动切板 |
| `verify --native-compare` | `creepguard verify P --receipt R.json --before before.json --native-compare --manifest M.json`。清单须绑定同板、前后哈希、逐对原生规则、前后 DRC 明细、重开保槽与制造核验。两份明细齐全时 `SUPPLIED_EVIDENCE` 只比较已有证据。实时后测须核对会话并追加 `--require-native-drc --session <id>`。按指南核对 `rule_diffs` 和 `diff.drc` 多重集差，禁止把探测或空差异当实测通过 |
| 离线报告 | `creepguard report P --receipt R.json --slot-index 0 --out report.html`，用工程外新路径。写前预览省略回执。核对网络对导航、毫米网格、动态比例尺与 37 档滑杆。离线 JSON 导出只保存证明摘要，不能代替回执。报告退出码反映当前板几何 |
| 已有 DRC 证据 | 给报告追加 `--native-manifest M.json`。匹配 `board_uuid` 与 `after_sha256` 或 `board_sha256` 后展示已有后测结果。标明记录来源。单独核对规则可比性，保留 `NATIVE_RULES_NOT_COMPARABLE` 等限制，不得将徽章描述为本次实时复验 |

## MCP

用 `creepguard mcp --allow-root DIR` 启动。仅授权必要目录，可重复指定。使用 UTF-8 换行 JSON，单发 initialize，再发送 notifications/initialized。工具结果取 content[0].text 中的 JSON，检查 exit、geometry、codes 和 data。isError 为 false 仍可能存在几何违例。

| 工具 | 使用方式 |
| --- | --- |
| cg_doctor | 无参数，查看 checks |
| cg_inspect | 传 p 和可选 c，读取 findings |
| cg_plan_fix | 传 p 和可选 c，核对 diff、status、refusal_codes 和一次性 planId |
| cg_apply_fix | 仅由用户确认写入的客户端提交 p、planId、confirm_write，保存 receiptId |
| cg_verify | 传 p 和可选 b、native、require_native_drc、session，核对默认配置与预演一致。实时请求需激活同板并传实际 session |
| cg_rollback | 仅由用户确认回滚的客户端提交原 p、receiptId、confirm_write |

**严禁代用户传 `confirm_write: true`。** 计划和回执标识仅在当前服务会话有效。计划过期或被消费后须重新预演。不可改用 CLI 绕过确认。

## 离线复现与结果边界

用 `python scripts/build_pages.py` 重建 [五个离线演示](../../docs/index.html)。[第五个演示](../../docs/demo/offset_sensitivity.html)在合成圆焊盘上扫描 −0.30 至 +0.30 mm 共 13 档，展示原位通过、轴向 ±0.20 mm 失效和连续保守核心。下方三策略表另用方焊盘。全部标注 `SYNTHETIC(E1/E2)`，不能作为真实板或原生 DRC 证据。

引用 XDS110 的精确测地线搜索加速记录时，说明是同一外部样本的历史预演。各策略优化前后 `planId` 一致，以下仅列前 12 位，切勿将其用作当前会话的写入标识。

| 策略 | 优化前 → 优化后 | 加速 | `planId` 前缀 |
| --- | ---: | ---: | --- |
| `max_margin` | 193.87 → 27.06 s | 7.16× | `f8dea0aede4c` |
| `balanced` | 333.39 → 52.22 s | 6.38× | `f5a38b452014` |
| `min_cut` | 242.34 → 50.33 s | 4.81× | `46603da4576e` |

`balanced` 在该板原位保持最小裕量并少切 11.65% 面积，仍有 `axial+`、`axial-` 两个失效方向。报告时保留这项风险。软件 E3 不含实物 E4 验证，不构成 IEC 安规或机械刚度认证。

外部工程复验使用 `python benchmarks/verify_all.py --real-eprj3-dir "<外部转存目录>" --json`。仅在仓库外的临时副本中对 XDS110 规划、写入、复验、报告及回滚，核对完整带拒改与另两板的修复清单。原件和证据产物不得放进 MIT 仓库。省略目录时 `goal4_local_verification=EXTERNAL_NOT_PROVIDED`，不得把外部 3 / 3 的历史记录算作本次实测。

获准运行基准时，在仓库根目录执行 `python benchmarks/verify_all.py`，需要机器可读结果时追加 `--json`。脚本只读校验现有缓存，运行 doctor 探测，并在临时副本上演练合成写回、复验、报告、回滚或拒写。不得替换成用户工程。缓存缺失会标为 `UNMEASURED`，脚本仍可能退出 `0`。逐项报告，禁止据此推断全量测试或实机通过。测试总数详见最新 `pytest -q` 输出。

| 证据类型 | 可报告范围 |
| --- | --- |
| REAL_OPENSOURCE (.epro2, PARSER_REGRESSION) | 3 份真实开源归档，限缓存与解析回归 |
| SYNTHETIC(E1/E2) | 3 套合成隔离工程的几何与事务行为，I09 压力板也属合成测试 |
| 原生 DRC 与 G4 | **已于 `JLCEDA Pro V4.1.148` 完成 3 / 3 真实 GPL-3.0 隔离 `.eprj3` 实机对照（E3 级，非 E4 物理打样）**；其中 `XDS110_高速隔离版` 已打通自动开槽→重开保留→`format.validate` 零新增→`checkDetailed` 零回归→`GKO` Gerber 验槽→逐字节回滚闭环，其余两板与 `U45+U43` 完整带均诚实拒改且原件未变；原生 `RULE.CREEPAGE` 为 `0`（`NATIVE_RULES_NOT_COMPARABLE`）。无客户端环境仍保留 `UNMEASURED / CLI_NOT_INSTALLED` |

- 退出码 0 表示本次目标成功，1 表示确定违例，2 表示未测，64 表示 CLI 参数错误。强制原生校验缺客户端时保留 CLI_NOT_INSTALLED、退出码 2 和已知几何 FAIL。严禁伪造实时 DRC 通过。
- 分别报告 Creepage 沿面爬电距离和 Clearance 空中电气间隙。开槽可延长前者，同面导体的空气距离保持不变。原生规则格式含 `CREEPAGE`，客户端行为须以同板实测为据。
- 来源未核验的本地工程单列为 `LOCAL_GEOMETRY`。未核验标准条目按 `RULE_UNVERIFIED → UNMEASURED` 禁写。
