import { app } from "../../../scripts/app.js";

const SIZE_MODE = "指定输出尺寸";
const MEDIA_NODE = "Banzhang_MediaResize";
const resizeControls = {
    [MEDIA_NODE]: {
        mode: "resize_mode", scaleMode: "按倍数缩放",
        scale: "scale", width: "width", height: "height",
    },
    BanZhang_RTX_SuperResolution: {
        mode: "缩放方式", scaleMode: "按倍数放大",
        scale: "放大倍数", width: "输出宽度", height: "输出高度",
    },
    BanZhang_RTX_MultiStagePipeline: {
        mode: "缩放方式", scaleMode: "按倍数放大",
        scale: "放大倍数", width: "输出宽度", height: "输出高度",
    },
};
const labels = {
    images: "🖼️ 图像",
    video: "🎬 视频",
    width: "目标宽度",
    height: "目标高度",
    resize_mode: "缩放方式",
    scale: "缩放倍数",
};

function pinLabels(node) {
    for (const slot of [...(node.inputs ?? []), ...(node.outputs ?? [])]) {
        const label = labels[slot.name];
        if (label) {
            slot.label = label;
            slot.localized_name = label;
        }
    }
    for (const widget of node.widgets ?? []) {
        const label = labels[widget.name];
        if (label) widget.label = label;
    }
}

const visibleLayout = new WeakMap();
function setWidgetVisible(widget, visible) {
    if (visible) {
        const original = visibleLayout.get(widget);
        if (original) {
            Object.assign(widget, original);
            visibleLayout.delete(widget);
        }
    } else if (!visibleLayout.has(widget)) {
        const { draw, mouse, computeSize, hidden } = widget;
        visibleLayout.set(widget, { draw, mouse, computeSize, hidden });
        widget.hidden = true;
        widget.computeSize = () => [0, -4];
        widget.draw = () => {};
        widget.mouse = () => {};
    }
}

function refreshMode(node, controls) {
    const mode = node.widgets?.find(widget => widget.name === controls.mode);
    if (!mode) return;
    const byScale = mode.value === controls.scaleMode;
    node.properties.resize_mode = mode.value;
    for (const widget of node.widgets) {
        if (widget.name === controls.scale) setWidgetVisible(widget, byScale);
        if (widget.name === controls.width || widget.name === controls.height) setWidgetVisible(widget, !byScale);
    }
    const [minWidth, height] = node.computeSize();
    node.setSize([Math.max(node.size[0], minWidth), height]);
    node.setDirtyCanvas(true, true);
}

app.registerExtension({
    name: "Banzhang.MediaResize",
    beforeRegisterNodeDef(nodeType, nodeData) {
        const controls = resizeControls[nodeData.name];
        if (!controls) return;
        const isMediaNode = nodeData.name === MEDIA_NODE;

        const onNodeCreated = nodeType.prototype.onNodeCreated;
        nodeType.prototype.onNodeCreated = function () {
            const result = onNodeCreated?.apply(this, arguments);
            if (isMediaNode) pinLabels(this);
            const mode = this.widgets?.find(widget => widget.name === controls.mode);
            if (mode) {
                const originalCallback = mode.callback;
                mode.callback = (...args) => {
                    const callbackResult = originalCallback?.apply(mode, args);
                    refreshMode(this, controls);
                    return callbackResult;
                };
            }
            refreshMode(this, controls);
            return result;
        };

        if (isMediaNode) {
            const configure = nodeType.prototype.configure;
            nodeType.prototype.configure = function (info, ...args) {
                const values = info?.widgets_values;
                const arrayValues = Array.isArray(values) ? values : [];
                const namedValues = info?.widgets_values_named ?? values;
                // 旧图像视频缩放工作流按位置存宽、高、算法，需先迁移再恢复数值。
                if (typeof arrayValues[2] === "string" || typeof namedValues?.mode === "string") {
                    const width = namedValues?.width ?? arrayValues[0] ?? 0;
                    const height = namedValues?.height ?? arrayValues[1] ?? 0;
                    info = {
                        ...info,
                        properties: { ...info.properties, resize_mode: SIZE_MODE },
                        widgets_values: [SIZE_MODE, 1, width, height],
                        widgets_values_named: { resize_mode: SIZE_MODE, scale: 1, width, height },
                    };
                }
                return configure.call(this, info, ...args);
            };
        }

        const onConfigure = nodeType.prototype.onConfigure;
        nodeType.prototype.onConfigure = function (info, ...args) {
            const result = onConfigure?.call(this, info, ...args);
            queueMicrotask(() => {
                if (isMediaNode) pinLabels(this);
                const mode = this.widgets?.find(widget => widget.name === controls.mode);
                const saved = info?.properties?.resize_mode;
                if (mode && (saved === controls.scaleMode || saved === SIZE_MODE)) mode.value = saved;
                refreshMode(this, controls);
            });
            return result;
        };
    },
});
