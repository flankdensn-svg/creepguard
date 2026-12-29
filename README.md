# CreepGuard · PCB 安规爬电间隙与自动开槽工具

#嘉立创EDA AI生态热身赛

CreepGuard 面向 PCB 高压隔离检查与开槽修复，尊重嘉立创 EDA 官方 `TRuleContext.CREEPAGE` 规则，目标是让工具在**真实板上能修、能拒改、能复验**。

**当前为 M1 开发基线，包版本为 `0.1.0`。** `v1.0.0` 是后续发布目标。目前可以查看帮助、检查命令名和参数。七个子命令均为占位入口，不读取或改写工程，也不运行 DRC。无 `lceda-pro` 客户端时，实机原生 DRC 对照状态为 **`UNMEASURED / CLI_NOT_INSTALLED`**。M1 尚未实现客户端探测。

## 安装与试用

需要 Python 3.11 或更高版本。在仓库根目录使用已有环境即可查看帮助并运行测试。测试需要 `pytest>=8.0`。

**PowerShell**

```powershell
$env:PYTHONPATH = "src"
python -m creepguard.cli --help
pytest -q
```

**Linux / macOS**

```sh
PYTHONPATH=src python -m creepguard.cli --help
PYTHONPATH=src pytest -q
```

如需安装 `creepguard` 命令，可在已激活的虚拟环境中执行以下步骤。开发环境可将第一行的 `.` 换成 `".[dev]"`，同时安装测试依赖。

```sh
python -m pip install -e .
creepguard --help
```

运行时依赖为 `shapely>=2.0` 和 `networkx>=3.0`。CLI 仅使用 Python 标准库，`pytest` 仅用于开发测试。

## 命令与退出码

`creepguard --help` 列出下表中的七个命令，`creepguard inspect --help` 等子命令帮助也返回 `0`。M1 只接受命令名和帮助选项。单独运行任一合法命令（例如 `creepguard inspect`）会向标准错误输出 `UNMEASURED: not implemented yet (M1 skeleton)`，并返回 `2`。

| 子命令 | 后续用途 |
| --- | --- |
| `doctor` | 检查运行环境，探测原生客户端 |
| `inspect` | 只读加载工程，分别检查爬电距离与电气间隙 |
| `fix` | 默认预演开槽方案，列出拒改原因，仅在显式授权后写回 |
| `verify` | 复算几何结果，按要求对照原生 DRC |
| `rollback` | 核对文件哈希，依据回执恢复备份 |
| `report` | 从证据生成单文件离线 HTML 报告 |
| `mcp` | 通过标准输入输出提供 MCP 工具 |

| 退出码 | 契约 |
| --- | --- |
| `0` | `PASS`，所有目标通过且无阻断性未测项。帮助正常显示也返回 `0`，不代表板级检查通过。 |
| `1` | `FAIL`，存在确定性违例。 |
| `2` | `UNMEASURED`，缺少必需证据。M1 的占位命令也使用此码。 |
| `64` | 命令行参数错误，包括缺少子命令、未知命令或不支持的参数。 |

后续结果默认按 `FAIL > UNMEASURED > PASS` 汇总。按[执行蓝图](docs/EXECUTION_PLAN.md)，请求 `verify --require-native-drc` 或 `--native-compare` 时若缺少客户端，退出码固定为 `2`，原因记为 `CLI_NOT_INSTALLED`，JSON 仍保留已知几何 `FAIL`。这些选项尚未在 M1 开放。

## 规则和证据边界

- 官方 [TRuleContext](https://prodocs.lceda.cn/cn/format/schemas/t-rule-context/) 已定义 `CREEPAGE`。后续将读取原生规则，并在同一块板、同一组规则下对照实机 DRC。格式定义本身不能证明实机运行结果。
- **Creepage（沿面爬电距离）与 Clearance（空中电气间隙）独立计算、独立判定。** 开槽可能延长沿面路径，同面导体间的空气路径仍可跨槽直达。爬电距离合格时，电气间隙仍可能失败。
- 规则长度用 `rule_mm(x) = 0.254 * x`，`unit` 仅控制显示。PCB 坐标用 `pcb_mm(x) = 0.0254 * x`。两种输入分别转换，M2 将用独立类型和十倍差异回归测试防止混用。
- 未逐行核对原版标准正文的条目标记为 `RULE_UNVERIFIED → UNMEASURED`，禁止据此写回。真实开源板与合成板的证据分别记录，详见[验收计划](ACCEPTANCE.md)。

## 目录与开源边界

```text
docs/EXECUTION_PLAN.md      里程碑与接口契约
src/creepguard/             Python 包和 CLI 入口
tests/                      M1 命令行和版本测试
skills/creepguard/          预留的 Agent 调用说明目录
benchmarks/real_projects/   真实开源工程来源与校验信息（预留）
benchmarks/synthetic/       E1/E2 合成样例与反例（预留）
ACCEPTANCE.md               G1–G4 目标和证据要求
```

本项目使用 [MIT 许可证](LICENSE)。仓库不打包 GPL/CERN 许可的第三方原工程二进制。M7 计划通过 `benchmarks/real_projects/MANIFEST.json` 记录来源、版本、许可依据、板号和 SHA-256，由 `fetch_real.py` 下载并校验到已忽略的 `cache/`。第三方工程遵循各自的许可证。
