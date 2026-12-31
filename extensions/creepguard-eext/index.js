// Source for both the classic EDA entry point and the offline panel.
var edaEsbuildExportName = (() => {
    "use strict";

    const umToMil = um => um / 25.4;
    const mmToMil = mm => mm / 0.0254;
    const point = p => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite);
    const line = ([startX, startY], [endX, endY]) => ({ type: "line", startX, startY, endX, endY });
    const circle = ([x, y], r) => ({ type: "circle", x, y, r });

    function verifyBoardMatch(activePcb, report) {
        const a = activePcb?.uuid, b = report?.board_uuid;
        if (![a, b].every(id => typeof id === "string" && id.trim())) {
            return { ok: false, code: "BOARD_IDENTITY_MISSING" };
        }
        return a === b ? { ok: true } : { ok: false, code: "BOARD_MISMATCH" };
    }

    function buildPathMarkers(pathUm) {
        if (!Array.isArray(pathUm) || !pathUm.length || !pathUm.every(point)) return [];
        const path = pathUm.map(p => p.map(umToMil));
        const markers = path.slice(1).map((end, i) => line(path[i], end));
        markers.push(circle(path[0], 12));
        if (path.length > 1) markers.push(circle(path[path.length - 1], 12));
        return markers;
    }

    function buildSlotMarkers(slot) {
        // FixPlan slots use the centres of the round ends and a diameter, all in mm.
        if (!point(slot?.start) || !point(slot.end) || !Number.isFinite(slot.width_mm)
                || slot.width_mm <= 0) return [];
        const [a, b] = [slot.start, slot.end].map(p => p.map(mmToMil));
        const r = mmToMil(slot.width_mm / 2);
        const dx = b[0] - a[0], dy = b[1] - a[1], length = Math.hypot(dx, dy);
        if (!length || !Number.isFinite(length + r)) return [];
        const side = ([x, y], sign) => [x - sign * (dy / length) * r, y + sign * (dx / length) * r];
        return [line(side(a, 1), side(b, 1)), line(side(a, -1), side(b, -1)),
                circle(a, r), circle(b, r)];
    }

    function buildRemediationMarkers(item) {
        const markers = [];
        function mark(p) {
            if (!point(p)) return;
            const center = p.map(mmToMil);
            if (point(center)) markers.push(circle(center, 25));
        }
        for (const loc of Array.isArray(item?.locations) ? item.locations : [item]) {
            if (!loc) continue;
            const box = loc.bounds_mm;
            if (item.code === "MISSING_POURED_CACHE" && Array.isArray(box) && box.length === 4
                    && box.every(Number.isFinite)) {
                const bounds = box.map(mmToMil);
                if (bounds.every(Number.isFinite)) {
                    const [left, bottom, right, top] = bounds;
                    markers.push({ type: "rectangle", left, bottom, right, top });
                }
            }
            for (const p of Array.isArray(loc.open_endpoints) ? loc.open_endpoints : []) {
                mark([p?.x_mm ?? p?.x, p?.y_mm ?? p?.y]);
            }
            mark([loc.x_mm ?? loc.x, loc.y_mm ?? loc.y]);
            for (const p of [loc.point_mm, loc.point_a, loc.point_b]) mark(p);
            for (const m of buildPathMarkers(loc.path_um)) markers.push(m);
        }
        return markers;
    }

    function extractSelectedNets(primitives) {
        const nets = new Set();
        for (const p of primitives || []) {
            const net = p?.getState_Net?.();
            if (typeof net === "string" && net.trim()) nets.add(net);
        }
        return Array.from(nets);
    }

    function buildPairCommand(netA, netB, uuid) {
        // Literal PowerShell arguments. Never execute the generated text.
        const quote = s => {
            if (typeof s !== "string" || !s.trim() || /[\x00-\x1f\u2018-\u201b]/.test(s)) {
                throw new Error("网络名或板号不适合粘贴到终端，请使用面板快检。");
            }
            return "'" + s.replace(/'/g, "''") + "'";
        };
        return "creepguard inspect . --pair " + quote(netA) + " " + quote(netB)
            + (uuid ? " --board " + quote(uuid) : "") + " --format text";
    }

    const host = () => typeof eda === "undefined" ? undefined : eda;
    function notify(text) {
        const api = host();
        if (api?.sys_Message?.showToastMessage) {
            return api.sys_Message.showToastMessage(text, "info", 4);
        }
        if (api?.sys_Dialog?.showInformationMessage) {
            return api.sys_Dialog.showInformationMessage(text, "CreepGuard", "知道了");
        }
        console.warn(text);
    }

    function dialog(text, title) {
        const api = host();
        return api?.sys_Dialog?.showInformationMessage
            ? api.sys_Dialog.showInformationMessage(text, title, "知道了") : notify(text);
    }

    async function openPanel() {
        const iframe = host()?.sys_IFrame;
        if (!iframe?.openIFrame) return notify("当前环境缺少扩展窗口接口，请在专业版 PCB 编辑器内打开。");
        try {
            const opened = await iframe.openIFrame("/iframe/panel.html", 760, 680, "creepguard-panel",
                { title: "CreepGuard 隔离检查", minimizeButton: true, maximizeButton: true, grayscaleMask: false });
            if (opened === false) return notify("无法打开面板，请检查扩展是否已启用。");
        } catch (error) {
            return notify("无法打开面板 · " + error.message);
        }
    }

    async function inspectSelected() {
        const api = host();
        try {
            const selected = await api?.pcb_SelectControl?.getAllSelectedPrimitives?.();
            if (!selected) return notify("无法读取选区，请激活 PCB 并检查客户端版本。");
            const nets = extractSelectedNets(selected);
            if (nets.length !== 2) return notify("请选中分属两个不同网络的导体。");
            const pcb = await api.dmt_Pcb?.getCurrentPcbInfo?.();
            const command = buildPairCommand(nets[0], nets[1], pcb?.uuid);
            return dialog("在对应工程目录的 PowerShell 中运行\n\n" + command + "\n\n仅测距离，快检不签核规则。",
                          "CreepGuard 只读快检");
        } catch (error) {
            return notify("无法生成快检命令 · " + error.message);
        }
    }

    async function clearMarkers() {
        const editor = host()?.dmt_EditorControl;
        if (!editor?.removeIndicatorMarkers) return notify("当前环境不支持清除画布标记。");
        try {
            const cleared = await editor.removeIndicatorMarkers();
            return notify(cleared === false ? "请先激活目标 PCB。" : "已清除当前画布指示标记。");
        } catch (error) {
            return notify("清除标记失败 · " + error.message);
        }
    }

    function about() {
        return dialog("导入 JSON 或连接本机只读服务，在同一 PCB 上查看路径和候选槽。\n"
            + "指示标记不会修改工程。封装本体爬电与电气间隙须单独核验。", "CreepGuard 1.1.0 · MIT");
    }

    return {
        openPanel, inspectSelected, clearMarkers, about,
        helpers: { umToMil, mmToMil, verifyBoardMatch, buildPathMarkers, buildSlotMarkers,
                   buildRemediationMarkers, buildPairCommand, extractSelectedNets }
    };
})();
