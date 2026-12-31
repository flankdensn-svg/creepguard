# CreepGuard 隔离距离与开槽定位

#嘉立创EDA AI生态热身赛

MIT · 1.1.0 · 嘉立创 EDA 专业版 PCB 只读伴生扩展

## 构建与导入

在 CreepGuard 仓库根目录运行 `python scripts/build_eext.py`。输出为
`dist/creepguard-companion-1.1.0.eext`。可用 `--out 文件.eext` 指定位置，
用 `--regen-logo` 重新生成图标。打包只用 Python 标准库，检测到 Node.js 时自动检查脚本语法。
编辑源码 `extensions/creepguard-eext/index.js` 后重新打包，构建时会生成 `dist/index.js` 并将同一份代码内联到面板。

1. 在嘉立创 EDA 专业版打开「扩展管理器」，点击「导入」或「导入扩展」，选择上述文件并启用。
2. 激活目标 PCB，打开「CreepGuard → 打开隔离检查面板...」。菜单位置随界面设置变化，详见[官方导入说明](https://prodocs.lceda.cn/cn/api/user-guide/using-extension.html)。
3. 核对当前 PCB 的名称和 UUID。普通浏览器只能阅读报告。切换 PCB 后点击「刷新 PCB」。

## 两种数据来源

**离线**　选择 `creepguard inspect P --out inspect.json` 的结果、`creepguard fix P --dry-run` 的 UTF-8 JSON 输出，或本地 HTML 报告导出的 `creepguard-evidence.json`。将 P 换成工程路径。旧报告缺少板号时可阅读，请重新导出后再定位。

**本机**　运行 `creepguard serve P`，多板时加 `--board UUID` 或唯一标题，需要时加 `--config 规则.toml` 和 `--port 18765`。源码环境可用 `python -m creepguard.cli serve P`，先把仓库的 `src` 加入 `PYTHONPATH`。从启动行复制 `url` 和 `token`，在面板中连接校验，再运行检查或预演。若客户端限制本机连接，可继续用离线导入。不要分享令牌，结束时按 Ctrl+C。

选中两个不同网络的导体即可实时快检。菜单「读取选中导体并生成快检命令」只显示 PowerShell 命令。快检保留 `UNKNOWN_DOMAIN` 提示，距离要求未签核，`write_allowed=false`，通常退出 2，确定的旁路短接退出 1。

## 定位与只读边界

- 从网络对列表选择层与网络对，再选择最坏公差或名义爬电路径。空气为蓝色，爬电失败、通过和未测分别为红、绿、黄。
- 预演中的候选槽可单独定位。修复清单有坐标时可定位缺失覆铜的包围盒、板框异常端点、空气最近点和阻塞点。无坐标的项目只显示步骤。用「清除画布标记」移除当前画布的指示标记。
- 报告路径为 µm，候选槽与修复坐标为 mm。绘制时统一换为 [PCB 标记接口](https://prodocs.lceda.cn/cn/api/reference/pro-api.dmt_editorcontrol.generateindicatormarkers.html) 使用的 mil。UUID 缺失或不同会阻止标记。相同 UUID 的不同副本可能有不同几何，务必核对保存版本，服务读取磁盘上的工程。
- `PARTIAL_BARRIER_SCOPE` 表示仅覆盖部分隔离带。核对 `underbody_policy`，封装本体爬电与电气间隙仍须单独核验。预演成功不表示当前板量测已通过。
- 只读服务仅监听 `127.0.0.1`。扩展不创建图元、不保存工程、不执行命令。服务与扩展均无写回或回滚接口。写回仅由独立授权的 CLI `fix --apply` 或 MCP `confirm_write=true` 完成。
