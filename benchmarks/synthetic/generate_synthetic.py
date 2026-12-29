"""Build the three CreepGuard E1/E2 projects. No desktop client or network."""

import hashlib
import json
import sys
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT.parents[1] / "src"))

from creepguard.plan import Slot
from creepguard.units import mm_to_pcb
from creepguard.write import build_slot_fill_line

KIND = "SYNTHETIC(E1/E2)"


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def pretty(value):
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


class Document:
    def __init__(self, kind, name, title):
        self.uuid = uuid5(NAMESPACE_URL, f"creepguard/{name}/{kind}").hex
        head = dict(uuid=self.uuid, docType=kind, client="synthetic")
        self.lines = ['{"type":"DOCHEAD"}||' + encode(head) + "|\n"]
        self.add("META", "META", title=title)

    def add(self, kind, key, **data):
        header = dict(type=kind, id=key, ticket=len(self.lines))
        self.lines.append(encode(header) + "||" + encode(data) + "|\n")


class Project:
    def __init__(self, name, title):
        self.name = name
        self.title = f"{KIND} · {title}"
        self.pcb = Document("PCB", name, self.title)
        self.sch = Document("SCH_PAGE", name, self.title)
        self.footprints = []
        self.pcb.add("BOARD", "outline", path=["R", *map(mm_to_pcb, (-20, 17, 40, 34)), 0, 0])
        for layer, side in ((1, "TOP"), (2, "BOTTOM")):
            self.pcb.add("LAYER", ["LAYER", layer], layerId=layer, layerType=side, name=side)
            self.pcb.add("LAYER_PHYS", ["LAYER_PHYS", layer], layerId=layer, zIndex=layer)

    def component(self, ref, model, x, y, pins):
        """One numbered pin list drives both the schematic and the 1 mm square land pattern."""
        fp = Document("FOOTPRINT", f"{self.name}/{ref}", model)
        props = {"Designator": ref, "Manufacturer Part": model, "Footprint": fp.uuid}
        self.pcb.add("COMPONENT", ref, x=mm_to_pcb(x), y=mm_to_pcb(y), layerId=1, attrs=props)
        schematic_pins = []
        sy = 100 + 200 * len(self.footprints)
        for i, (label, net, dx, dy) in enumerate(pins, 1):
            num = str(i)
            pad = "pad" + num
            fp.add("PAD", pad, num=num, layerId=1, centerX=mm_to_pcb(dx), centerY=mm_to_pcb(dy),
                   exposure="EXPOSED", defaultPad=dict(padType="RECT", width=mm_to_pcb(1),
                                                        height=mm_to_pcb(1)))
            self.pcb.add("PAD_NET", ["PAD_NET", ref, num, pad], padNet=net)
            side = -1 if dx <= 0 else 1
            px, py = 40 * side, (i - 1) * 10
            schematic_pins.append(dict(number=num, name=label, netName=net, x=px, y=py))
            self.sch.add("WIRE", f"{ref}-{num}", netName=net, startX=100 + px, startY=sy + py,
                         endX=100 + 60 * side, endY=sy + py)
        self.sch.add("COMPONENT", ref, x=100, y=sy, attrs=props, pins=schematic_pins)
        self.footprints.extend(fp.lines)

    def slot(self, width):
        slot = Slot((0, -3.5), (0, 3.5), width)
        self.pcb.lines.append(build_slot_fill_line(slot, len(self.pcb.lines), self.pcb.uuid[:16]))

    def files(self, config, purpose, **variants):
        board = "".join(self.footprints + self.pcb.lines)
        marker = dict(title=self.title, evidence_kind=KIND, board_uuid=self.pcb.uuid,
                      schematic_uuid=self.sch.uuid, pcb="pcb/main.epcb2", schematic="sch/main/1.esch2")
        meta = dict(name=self.name, evidence_level="E1/E2 SYNTHETIC",
                    counts_toward_goal4_real_isolated_eprj3=False, purpose=purpose,
                    board_uuid=self.pcb.uuid, board_sha256=hashlib.sha256(board.encode()).hexdigest())
        return {
            self.name + ".eprj3": pretty(marker),
            marker["pcb"]: board,
            marker["schematic"]: "".join(self.sch.lines),
            "creepguard.toml": config,
            **{k + ".toml": v for k, v in variants.items()},
            "BENCHMARK_META.json": pretty(meta),
        }


def config(primary, secondary, pairs, *, dc=False, confirmed=True):
    text = f"""# {KIND} · 签核仅指下列回归用例的输入约定，无实物认证或标准符合性声明。
[standard]
pollution_degree = 2

[fab]
slot_width_tol_mm = 0.2

[domains.primary]
category = "{'HIGH_DC' if dc else 'MAINS_HV'}"
nets = {encode(primary)}

[domains.secondary]
category = "SELV"
nets = {encode(secondary)}
"""
    for a, b, creep, air, basis in pairs:
        ref = f"{KIND} / {basis} / 沿面 {creep} mm，空气 {air} mm" if confirmed else "待确认"
        text += f"""
[[pairs]]
a = "{a}"
b = "{b}"
insulation = "REINFORCED"
{'dc_v = 48.0' if dc else 'rms_v = 220.0'}
required_creepage_mm = {creep}
required_clearance_mm = {air}
spec_confirmed = {encode(confirmed)}
basis = "{ref}"
"""
    return text


def relay():
    p = Project("relay_220v_control", "220 V 智能继电器控制板")
    p.component("R1", "Sense resistor", -12, 9, [
        ("1", "AC_L", -1, 0), ("2", "SENSE_L", 1, 0)])
    p.component("U1", "PC817", 0, 10, [
        ("A", "SENSE_L", -5, 1), ("K", "AC_N", -5, -1),
        ("E", "GND", 5, -1), ("C", "CTRL", 5, 1)])
    p.component("K1", "SRD-05VDC", 0, -10, [
        ("COIL1", "SELV_5V", 6, 1), ("COIL2", "CTRL", 6, -1),
        ("COM", "AC_L", -6, -1), ("NO", "LOAD_L", -6, 1)])
    # The critical pair is in an open corridor, outside both component hulls.
    p.component("J1", "Line test pad", -2.6, 0, [("L", "AC_L", 0, 0)])
    p.component("J2", "Return test pad", 2.6, 0, [("0V", "GND", 0, 0)])
    p.pcb.add("RULE", ["RULE", "CREEPAGE", "isolation"], ruleState="DEFAULT",
              ruleContext=dict(creepageDistance=25, ignoreLayer=False, unit="mm"))
    p.pcb.add("RULE_SELECTOR", ["RULE_SELECTOR", "ALL"], ruleOrder=1,
              ruleKeyValue={"CREEPAGE": "isolation"})
    cfg = config(["AC_L", "AC_N", "SENSE_L", "LOAD_L"], ["SELV_5V", "GND", "CTRL"], [
        ("domain:primary", "domain:secondary", 6.0, 4.0, "M7-R 整域开槽及回滚")])
    return p.name, p.files(cfg, "AC_L ↔ GND 初距 4.2 mm，原生规则 25 × 0.254 = 6.35 mm，整域双态验收。")


def flyback():
    p = Project("acdc_flyback_psu", "AC-DC 隔离反激电源板")
    p.component("BR1", "Bridge rectifier", -12, 8, [
        ("AC1", "AC_L", -2, 1), ("AC2", "AC_N", -2, -1),
        ("+", "BUS_P", 2, 1), ("-", "PRI_RET", 2, -1)])
    p.component("T1", "EE25 flyback transformer", 0, 0, [
        ("PRI1", "BUS_P", -2.6, 0), ("PRI2", "DRAIN", -2.6, 2.5),
        ("SEC1", "SEC_P", 2.6, 0), ("SEC2", "SEC_RET", 2.6, 2.5)])
    p.component("Q1", "Flyback switch", -10, -4, [
        ("D", "DRAIN", -1, 0), ("S", "PRI_RET", 1, 0), ("G", "PWM", 0, -2)])
    p.component("D1", "Output diode", 10, 6, [
        ("A", "SEC_P", -1, 0), ("K", "VOUT", 1, 0)])
    p.component("CY1", "Y1", 0, -10, [
        ("1", "PRI_RET", -2, 0), ("2", "SEC_RET", 2, 0)])
    p.slot(1.05)
    cfg = config(["AC_L", "AC_N", "BUS_P", "PRI_RET", "DRAIN", "PWM"], ["SEC_P", "SEC_RET", "VOUT"], [
        ("net:BUS_P", "net:SEC_P", 6.0, 4.0, "M7-F1 变压器槽宽边界"),
        ("net:PRI_RET", "net:SEC_RET", 2.5, 4.0, "M7-F2 Y1 仅空气不足")])
    return p.name, p.files(cfg, "T1 槽宽 1.05 → 0.85 mm。CY1 双态沿面通过，空气 3.0 mm 不足，拒改。")


def driver():
    p = Project("poe_bms_driver", "48 V PoE/BMS 隔离驱动板")
    left = [("VCC1", "AUX_5V"), ("GND1", "POE_RET"), ("INA", "IN_A"), ("INB", "POE_TX"),
            ("INC", "IN_C"), ("OUTD", "OUT_D"), ("EN1", "EN_1"), ("GND1", "POE_RET")]
    right = [("VCC2", "BMS_5V"), ("GND2", "BMS_RET"), ("OUTA", "OUT_A"), ("OUTB", "BMS_RX"),
             ("OUTC", "OUT_C"), ("IND", "IN_D"), ("EN2", "EN_2"), ("GND2", "BMS_RET")]
    pins = [(label, net, x, 6 - 1.5 * i) for x, group in ((-2.6, left), (2.6, right))
            for i, (label, net) in enumerate(group)]
    p.component("U1", "ISO7741", 0, 0, pins[:8] + pins[8:][::-1])
    p.component("U2", "48V buck", -12, 0, [
        ("VIN", "POE_48V", -2, 0), ("GND", "POE_RET", 0, -2), ("VOUT", "AUX_5V", 2, 0)])
    p.component("J1", "Sense test pad", -14, 10, [("S", "AUX_SENSE", 0, 0)])
    p.slot(0.95)
    primary = list(dict.fromkeys(net for _, net in left)) + ["POE_48V"]
    secondary = list(dict.fromkeys(net for _, net in right))
    pairs = [("net:POE_TX", "net:BMS_RX", 6.0, 4.0, "M7-P 数字隔离窄槽桥接")]
    # Resolve the test pad only in this counterexample to isolate the sign-off gate.
    variant = config(primary + ["AUX_SENSE"], secondary, pairs, dc=True, confirmed=False)
    return p.name, p.files(config(primary, secondary, pairs, dc=True),
                           "0.95 mm 槽双态桥接，AUX_SENSE 未定级。变体单测签核门禁。",
                           creepguard_unconfirmed=variant)


if __name__ == "__main__":
    for build in (relay, flyback, driver):
        name, files = build()
        for relative, content in files.items():
            target = ROOT / name / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode("utf-8"))
        print(name, json.loads(files["BENCHMARK_META.json"])["board_sha256"])
