# 原生 DRC 同板对照操作指南

#嘉立创EDA AI生态热身赛

**实机进展（2026-12-31，`JLCEDA Pro V4.1.148.7025a4ca`）**：3 块 GPL-3.0 V2 隔离候选已无损转存为原生 `.eprj3` 并完成 **3 / 3** 实机 `checkDetailed()` 对照（E3 级，非 E4 物理打样）。其中 **`XDS110_高速隔离版.eprj3`（工况 A：`XDS_VCC↔EXT_3V3`）已跑通完整自动开槽写回 → 重开保留（`layer12Count=1`）→ `format.validate` `323→323 delta=0` → `checkDetailed()` 零回归 → `Gerber_BoardOutlineLayer.GKO` 精确验槽（`1.60000 mm`）→ 逐字节回滚**；其余工况与两板诚实拒改且原件未变。三板原生 `RULE.CREEPAGE` 规则数为 `0`（`NATIVE_RULES_NOT_COMPARABLE`）。以下保留可复现的完整操作清单（离线缺客户端时仍保持 `UNMEASURED / CLI_NOT_INSTALLED`）。

## 1. 准备客户端与原件

> **版本前提（务必先核对版本与接口，再转存三块隔离板）**：
> - **`V4.1.70+`** 仅保证内置 CLI 可用；
> - `native.py` 实际调用的两个就绪屏障接口（`dmt_Project.waitForReady`、`dmt_EditorControl.waitForDocumentReady`）从 **`V4.1.79`** 才有；
> - `eda.pcb_Drc.checkDetailed` 从 **`V4.1.93`** 才有（[官方 API 文档](https://prodocs.lceda.cn/cn/api/reference/pro-api.pcb_drc.checkdetailed.html)）。
>
> 因此，**实机同板原生 DRC 复验的前提为嘉立创 EDA 专业版 `V4.1.93+`**。若客户端版本低于 `V4.1.93` 或缺少上述任一接口，请先升级客户端；**缺接口时必须保持 `UNMEASURED`，禁止降级或伪造通过结论**（本指南不额外引入兼容层）。

用户安装嘉立创 EDA 专业版 **`V4.1.93+`** 后启动客户端，在仓库根目录的 PowerShell 中逐段执行。记录客户端“关于”中的完整版本、操作系统、日期和操作人。每次选一个工程，用新的证据目录。所有路径输入均不加外层引号。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$base = Get-Item -LiteralPath (Read-Host "已有的证据存放目录，须在工程外")
$run = (New-Item -ItemType Directory -Path (Join-Path $base.FullName ([guid]::NewGuid().ToString("N")))).FullName
$probe = python -m creepguard.cli doctor --json
$rc = $LASTEXITCODE
$probe
[IO.File]::WriteAllText((Join-Path $run "doctor.json"), ($probe -join "`n"))
if ($rc -ne 0) { throw "先处理 doctor 诊断，保留原生未测状态" }
$exe = ($probe | ConvertFrom-Json).checks.'lceda-pro'.command[0]
# 转存三板前先核对客户端版本（须 ≥ V4.1.93）及三个关键 API 的完整签名
# 官方依据：https://prodocs.lceda.cn/cn/api/guide/cli.html （“查看方法的完整签名”）
# 逐项核对返回的 ok 和方法签名；任意一项查不到则保持 UNMEASURED
& $exe --help
& $exe doc api --class-name PCB_Drc --method-name checkDetailed
& $exe doc api --class-name DMT_Project --method-name waitForReady
& $exe doc api --class-name DMT_EditorControl --method-name waitForDocumentReady
```

> **PowerShell 实测注意事项（`V4.1.148` 已核实）**：
> - `lceda-pro.exe` 的 stdout 在 PowerShell 中不能直接用 `$x = & $exe ...` 捕获（会返回空），须通过管道 **`| Out-String`** 或 `subprocess.run` 捕获。
> - 客户端窗口未启动时，`lceda-pro doctor` 返回 `ok: true, connected: false`，CreepGuard 会诚实标为 **`UNMEASURED / CLI_NOT_RUNNING`**（退出码 `2`）。
> - `lceda-pro open --path <eprj3>` 返回会话 ID 后，前端约需 **1–3 秒**异步挂载工程树；脚本应先轮询 `getCurrentProjectInfo()` 并调用 `waitForReady` 确认 `getAllPcbsInfo()` 非空，再打开并激活目标 PCB。

缺客户端时记录 `CLI_NOT_INSTALLED`、退出 `2`，保留已有几何结果。若使用非默认安装路径，可先把 `$env:LCEDA_PRO_BIN` 指向实际可执行文件，再重新探测。

按任务给定的许可核查记录，逐一处理以下三个 [V2 隔离候选](../benchmarks/real_projects/MANIFEST.json)。仓库清单在候选项中只列出所有者与文件名。为每个原件附上实际来源、版本或提交号、许可依据与 SHA-256，确认当前文件适用该许可。缺证据时暂停该项。

- [ ] `XDS110_高速隔离版.epro`
- [ ] `辅助电源.epro`
- [ ] `IPT60R028G7半桥模块.epro`

```powershell
$v2 = Get-Item -LiteralPath (Read-Host "本次 V2 原件的完整路径")
Get-FileHash -LiteralPath $v2.FullName -Algorithm SHA256 | Format-List
Copy-Item -LiteralPath $v2.FullName -Destination $run
```

在客户端打开或导入 `$run` 内的 V2 副本，用客户端另存为本地**原生工程**，选独立空目录。保存、关闭、重开，确认有 `.eprj3`、`pcb/*.epcb2` 和对应原理图，核对隔离器件、引脚分组、跨域网络、实际板号与铺铜。保留转存原档，关闭后复制**整个目录**。禁止改后缀、替换原件或把合成配置移植为真实签核。

## 2. 建立同板基线

```powershell
$src = Get-Item -LiteralPath (Read-Host "转存原档的 .eprj3 完整路径")
$copy = Join-Path $run "copy"
Copy-Item -LiteralPath $src.DirectoryName -Recurse -Destination $copy
$p = (Get-Item -LiteralPath (Join-Path $copy $src.Name)).FullName
$cfg = (Get-Item -LiteralPath (Read-Host "该板已核实的 creepguard.toml 完整路径")).FullName
$uuid = Read-Host "目标 PCB UUID"
$before = Join-Path $run "before.json"
$after = Join-Path $run "after.json"
$r = Join-Path $run "receipt.json"
$m = Join-Path $run "native-compare.json"
python -m creepguard.cli inspect $p --board $uuid --config $cfg --format json --out $before
$LASTEXITCODE
Get-Content -LiteralPath $before -Raw -Encoding UTF8
```

核对目标层、网络对、空气与沿面阈值、工艺公差、`board_uuid`、`board_sha256`、`config_sha256`。退出 `1` 可以记录为修复前违例。未知域、未签核、未核验规则或缺失缓存须先解决，禁止代签。保存原生规则截图或导出，记录作用域、`ruleOrder`、`ignoreLayer`、`unit` 和 `creepageDistance`。**`TRuleContext.CREEPAGE` 每单位 10 mil = 0.254 mm**，独立于 PCB 坐标的 1 mil = 0.0254 mm。`unit` 仅控制显示。

在客户端打开 **`$p` 副本**，激活目标 PCB，等待同步。下面的只读采集段复用仓库的会话、路径、UUID 与同步检查，保存原始 `checkDetailed()` 结果。常规 `verify` 的顶层 `drc` 是状态摘要，不能拿来充当明细。

```powershell
& $exe session list
$sid = Read-Host "与副本完整路径匹配且状态为 alive 的 sessionId"
$capture = @'
import json, sys
from pathlib import Path
from creepguard import cli, native
p, cfg, board, sid, baseline, dest = sys.argv[1:]
a = cli.assess(p, cfg, board)
ref = json.loads(Path(baseline).read_bytes())
if (a.board.board_uuid, a.sha, a.config_sha) != (ref['board_uuid'], ref['board_sha256'], ref['config_sha256']):
    raise SystemExit('STALE_FILE')
result = native.verify_with_native_policy(a.geometry, require_native_drc=True,
    session_id=sid, expected_project_path=Path(p).resolve(), expected_board_uuid=a.board.board_uuid)
a.check_snapshot()
with open(dest, 'x', encoding='utf-8') as f:
    json.dump(result, f, ensure_ascii=False, indent=2)
if 'drc' not in result:
    raise SystemExit(result['code'])
'@
$oldDrc = Join-Path $run "before-native.json"
python -c $capture $p $cfg $uuid $sid $before $oldDrc
if ($LASTEXITCODE -ne 0) { throw "未取得完整的同板 DRC 基线" }
```

保留原始违例和重复项。检查 `identity` 与 `drc.state / failedItems / totalCount / violations`。条目不全、板号或会话不匹配、未同步时停止，不得手填空列表。

## 3. 预演、写副本、重开和制造核对

关闭客户端中的副本，避免编辑器并发保存。先预演。

```powershell
python -m creepguard.cli fix $p --board $uuid --config $cfg --dry-run --format text
```

只有 `PLANNED` 且用户明确批准该副本和方案，才执行下一段。`REFUSED` 或 `NO_CHANGE` 记录原始结果并停止写入，不得为了得到对照而降低阈值。

```powershell
python -m creepguard.cli fix $p --board $uuid --config $cfg --apply --receipt $r --out-dir (Join-Path $run "backup")
if ($LASTEXITCODE -ne 0) { throw "检查状态和原始回执，不要重试写入" }
$proof = Get-Content -LiteralPath $r -Raw -Encoding UTF8 | ConvertFrom-Json
$proof.rules_snapshot | ConvertTo-Json -Depth 50
$proof.added_records | ConvertTo-Json -Depth 50
```

1. 重开同一副本并激活同一 PCB。逐槽对照记录 ID、层 12、轮廓、槽轴、宽度和位置，截图留档。复核前后规则快照，保留真实差异。重开若改写 PCB，先处理 `STALE_FILE`，禁止篡改回执。
2. 用官方校验器做 **写回前后增量对比**：`& $exe format validate --file <epcb2> | Out-String`。旧 V2 `.epro` 转存的 `.epcb2` 常自带存量旧字段校验错误（如缺失新版本字段）；须先记录修复前基线错误数，写回后通过 `native.diff_format_validate` 核对 `delta_errors == 0` 且 `added_errors == []`（零新增错误）。
3. 由客户端输出制造文件到工程外独立目录。保存导出选项、单位、板框和钻孔或铣槽文件。推荐直接使用 `python -m creepguard.cli verify $p --receipt $r --fab "<gerber.zip或GKO>" --format text` 自动完成外框配准、PTH `G85` 金属化冲突拦截、槽宽/长度/轴差核对与实际 Gerber 槽爬电重算；不支持的方言或格式将诚实返回 `UNMEASURED / FAB_FORMAT_UNSUPPORTED`。仅有文件哈希不能证明槽已输出。
4. 重新列会话，重开后 ID 可能改变。记录复验数据和制造文件哈希。

```powershell
& $exe session list
$sid = Read-Host "重开后与同一副本匹配的活动 sessionId"
python -m creepguard.cli inspect $p --board $uuid --config $cfg --format json --out $after
$current = Get-Content -LiteralPath $after -Raw -Encoding UTF8 | ConvertFrom-Json
if ($current.board_sha256 -ne $proof.after_sha256) { throw "STALE_FILE" }
$newDrc = Join-Path $run "after-native.json"
python -c $capture $p $cfg $uuid $sid $after $newDrc
if ($LASTEXITCODE -ne 0) { throw "未取得完整的重开后 DRC" }
$fabDir = (Get-Item -LiteralPath (Read-Host "本次制造文件输出目录")).FullName
```

## 4. 绑定证据并比较

下面的命令从本次记录生成 `$m` 草稿，直接保留重复违例，计算制造文件 SHA-256。规则与人工核验项留空。确认 `$fabDir` 仅含本次制造输出，且与证据目录分开。

```powershell
$draft = @'
import hashlib, json, sys
from pathlib import Path
root, fab, dest = map(Path, sys.argv[1:])
def read(name):
    return json.loads((root / name).read_bytes())
old, new, receipt = read('before.json'), read('after.json'), read('receipt.json')
if (old['board_uuid'] != new['board_uuid'] or old['config_sha256'] != new['config_sha256']
        or old['board_sha256'] != receipt['before_sha256'] or new['board_sha256'] != receipt['after_sha256']):
    raise SystemExit('BASELINE_MISMATCH')
hashes = {}
for path in sorted(fab.rglob('*')):
    if path.is_file():
        with path.open('rb') as f:
            hashes[path.relative_to(fab).as_posix()] = hashlib.file_digest(f, 'sha256').hexdigest()
data = dict(board_uuid=old['board_uuid'], before_sha256=old['board_sha256'],
            after_sha256=new['board_sha256'], native_rules=[],
            before_items=read('before-native.json')['drc'], after_items=read('after-native.json')['drc'],
            slots_retained=None, manufacturing_slots_verified=None,
            manufacturing_hashes=hashes, evidence_kind='UNMEASURED')
with dest.open('x', encoding='utf-8') as f:
    json.dump(data, f, ensure_ascii=False, indent=2)
'@
python -c $draft $run $fabDir $m
if ($LASTEXITCODE -ne 0) { throw "检查证据文件和基线，禁止覆盖已有清单" }
$m
```

打开打印出的本板清单，以 UTF-8 保存，按下表逐项核对和补录。未知项保留未测，不预填通过值。语料的 `MANIFEST.json` 不可替用。

| 字段 | 取值依据 |
| --- | --- |
| `board_uuid`、`before_sha256`、`after_sha256` | 同板 UUID、两次 `inspect.board_sha256`，逐项与本次回执核对。哈希为 64 位小写十六进制 |
| `native_rules` | 每对一行的数组，每行用 `pair` 两元素数组和原生 `ruleContext.creepageDistance` 原值或 `creepage_mm`。不得用工具阈值反填原生值 |
| `before_items`、`after_items` | 分别核对两份采集文件的完整 `drc` 对象，保留计数与重复项。若省略 `after_items`，下方命令将使用本次实时结果作后测 |
| `slots_retained`、`manufacturing_slots_verified` | 分别记录重开与制造核验的实际布尔结论。未核验不得写 `true` |
| `manufacturing_hashes`、`evidence_kind` | 制造文件相对路径到小写 SHA-256 的对象，以及有来源记录的证据类别。证据不足时维持 `UNMEASURED` |

保持目标 PCB 活动。命令形式为 `verify P --require-native-drc --session <id> --native-compare`，同时传入基线、回执和同板清单。

```powershell
$result = python -m creepguard.cli verify $p --require-native-drc --session $sid --native-compare --config $cfg --receipt $r --before $before --manifest $m
$rc = $LASTEXITCODE
[IO.File]::WriteAllText((Join-Path $run "verify.json"), ($result -join "`n"))
$v = $result | ConvertFrom-Json
$rc
$v | Select-Object status,geometry_status,native_status,codes
$v.drc.identity
$v.comparison | Select-Object rules_comparable,rule_diffs,refusal_codes
$v.diff.drc | ConvertTo-Json -Depth 50
```

- **实时与对照分开读**。核查 `drc.scope=ACTIVE_PCB` 和身份。两份明细都提供时，`comparison` 比较清单里的前后测，实时 DRC 另行判断。仅使用所提供证据的 `SUPPLIED_EVIDENCE` 不代表实时检查。
- **同网络对、同阈值**。无序网络对逐对比爬电阈值，绝对差容限 1e-6 mm。保留 `RULE_MISMATCH` 或 `NATIVE_RULES_NOT_COMPARABLE`，另核对空气规则。规则不可比时，即使差异为空也不能签通过。
- **DRC 多重集差**。按规则、错误类型、层、对象、位置匹配，保留次数。逐条记录 `added`、`removed`、`worsened`，同时记录 `complete`、`regression`。新增或间距恶化属于回归。无回归仍可能有存量违例。缺证据保留未测，已知几何失败照录。
- 逐板归档原件许可、哈希、隔离拓扑、版本、两次会话与规则、回执、重开截图、制造文件和上述 JSON。退出码 `0/1/2/64` 分别表示目标成功、确定失败、未测或缺证据、参数错误。回滚须另获授权，遇到哈希变化保留现场。

[离线总览](../benchmarks/verify_all.py)仅校验 `REAL_OPENSOURCE (.epro2, PARSER_REGRESSION)` 缓存并演练 `SYNTHETIC(E1/E2)` 副本。实机证据单列，见[验收记录](../ACCEPTANCE.md)与[演示分镜](DEMO_SCRIPT.md)。
