---
name: creepguard
description: 用 CreepGuard CLI 或 MCP 检查嘉立创 EDA 工程的 PCB 爬电距离和电气间隙，预演开槽、复验、生成离线报告，并在用户授权后处理写回与回滚。
---

# CreepGuard 操作手册

## 读取和预演

- 先运行 `creepguard doctor --json`，记录依赖、原生客户端状态和 Schema 冲突。不要将探测成功当作实时 DRC 通过。
- 运行 `creepguard inspect P --format json`。P 可为工程目录、.eprj3 文件或只读 .epro2。默认读取工程目录或归档旁的 creepguard.toml。需要时给 inspect、fix、verify、report 指定相同的 `--config C`。多板工程用 `--board UUID` 选择目标，复验时用对应回执定位。
- 检查每个网络对的规则依据、名义和最坏值。严禁跳过 `UNMEASURED`。遇到未知域、规则未核验或证据缺失，保留原因并停止写回。不得自行补签 spec_confirmed 或编造 basis。
- 运行 `creepguard fix P --dry-run`，展示候选槽、改前结果、整批双态结果、拒改码及移件建议。PLANNED 只代表预演。归档应先由用户导出成含 pcb/*.epcb2 的独立工程副本。

## 写回与复验

只在用户明确批准具体工程副本和本次方案后运行 `creepguard fix P --apply --receipt R.json`。记录回执、备份、前后 SHA-256。若工程或配置变化，重新预演并确认。回滚也需要单独授权，使用 `creepguard rollback P --receipt R.json`。遇到 STALE_FILE 停止，保留现场，禁止强制覆盖。

用 `creepguard verify P --receipt R.json` 复算，可用 `--before B` 指定基线工程、inspect JSON 或 DRC JSON。要求原生复验时先核对客户端活动 PCB，再加 `--require-native-drc`。同板对照用 `--native-compare --manifest M.json` 并核对板号、哈希、规则、前后 DRC 和制造证据。SUPPLIED_EVIDENCE 表示对照已有证据，ACTIVE_PCB 表示请求客户端检查活动板。用 `creepguard report P --receipt R.json --slot-index 0 --out report.html` 导出离线报告。无回执时省略回执参数。

## MCP

用 `creepguard mcp --allow-root DIR` 启动。仅授权必要目录，可重复指定。使用 UTF-8 换行 JSON，单发 initialize，再发送 notifications/initialized。工具结果取 content[0].text 中的 JSON，检查 exit、geometry、codes 和 data。isError 为 false 仍可能存在几何违例。

| 工具 | 使用方式 |
| --- | --- |
| cg_doctor | 无参数，查看 checks |
| cg_inspect | 传 p 和可选 c，读取 findings |
| cg_plan_fix | 传 p 和可选 c，核对 diff、status、refusal_codes 和一次性 planId |
| cg_apply_fix | 仅由用户确认写入的客户端提交 p、planId、confirm_write，保存 receiptId |
| cg_verify | 传 p 和可选 b、native、require_native_drc，核对默认配置与预演一致 |
| cg_rollback | 仅由用户确认回滚的客户端提交原 p、receiptId、confirm_write |

**严禁代用户传 `confirm_write: true`。** 计划和回执标识仅在当前服务会话有效。计划过期或被消费后须重新预演。不可改用 CLI 绕过确认。

## 结果边界

- 退出码 0 表示本次目标成功，1 表示确定违例，2 表示未测，64 表示 CLI 参数错误。强制原生校验缺客户端时保留 CLI_NOT_INSTALLED、退出码 2 和已知几何 FAIL。严禁伪造实时 DRC 通过。
- 分别报告 Creepage 沿面爬电距离和 Clearance 空中电气间隙。开槽可延长前者，同面导体的空气直线距离保持不变。嘉立创原生规则格式含 CREEPAGE，禁止将原生能力描述为仅能测直线。
- 区分真实开源工程、合成 E1/E2 和来源未核验的本地工程。模拟、几何通过和客户端探测均不能替代同板实测。
