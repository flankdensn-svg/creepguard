# SYNTHETIC(E1/E2) · 合成隔离板

从仓库根目录执行 `python benchmarks/synthetic/generate_synthetic.py` 可重建下列工程。生成器使用项目的单位转换与槽序列化实现，按固定名称派生 UUID，输出 UTF-8 和 LF。每套包含 `.eprj3` 工程元数据、`sch/main/1.esch2` 原理图、含封装与焊盘映射的 `pcb/main.epcb2`、`creepguard.toml` 和 `BENCHMARK_META.json`。

| 工程 | 验收目的 |
| --- | --- |
| [relay_220v_control](relay_220v_control/) | 继电器和光耦跨域，原生沿面规则收紧，整批双态通过后写槽及回滚 |
| [acdc_flyback_psu](acdc_flyback_psu/) | T1 的 1.05 mm 边界槽与 CY1 的仅空气不足分别验证公差和拒写 |
| [poe_bms_driver](poe_bms_driver/) | 0.95 mm 窄槽桥接、未定级的 `AUX_SENSE` 和单独隔离签核门禁的 `creepguard_unconfirmed.toml` |

这些工程仅用于 CreepGuard 读写与几何回归。引脚、焊盘、网络和签核值均为测试构造，未验证客户端兼容性、完整电路功能或制造安全。三套均不计入目标 4。请按[快速上手](../../README.md)复制完整目录后操作，保持原件不变。
