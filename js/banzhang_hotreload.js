import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

function escapeRegExp(str) {
    return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function buildHighlightedNodes(text, searchTerm) {
    const frag = document.createDocumentFragment();
    if (!searchTerm) {
        frag.appendChild(document.createTextNode(text));
        return frag;
    }
    const regex = new RegExp(`(${escapeRegExp(searchTerm)})`, "gi");
    const parts = text.split(regex);
    const lowerTerm = searchTerm.toLowerCase();
    for (const part of parts) {
        if (!part) continue;
        if (part.toLowerCase() === lowerTerm) {
            const mark = document.createElement("span");
            mark.style.backgroundColor = "#555";
            mark.style.borderRadius = "2px";
            mark.style.padding = "0 2px";
            mark.textContent = part;
            frag.appendChild(mark);
        } else {
            frag.appendChild(document.createTextNode(part));
        }
    }
    return frag;
}

async function handleHotReloadUpdate(event) {
    const message = event.detail;
    if (!message || !message.changes) return;
    console.log("[班长热重载] 收到节点更新信号:", message);

    const changes = message.changes;
    const nodesToUpdate = [...(changes.added || []), ...(changes.updated || [])];
    if (nodesToUpdate.length === 0) return;

    try {
        const savedStates = new Map();
        for (const nodeClass of nodesToUpdate) {
            const existingNodes = app.graph.findNodesByType(nodeClass) || [];
            existingNodes.forEach((node) => {
                try {
                    const widgetStates = {};
                    if (node.widgets) {
                        for (const w of node.widgets) {
                            if (!w || !w.name) continue;
                            if (w.value === undefined || w.value === null) {
                                widgetStates[w.name] = w.value;
                                continue;
                            }
                            if (typeof w.serializeValue === "function") {
                                try {
                                    widgetStates[w.name] = w.serializeValue();
                                } catch {
                                    widgetStates[w.name] = w.value;
                                }
                            } else {
                                widgetStates[w.name] = w.value;
                            }
                        }
                    }
                    savedStates.set(node.id, {
                        id: node.id,
                        pos: [...node.pos],
                        size: [...node.size],
                        widgets: widgetStates,
                        properties: { ...(node.properties || {}) },
                    });
                } catch (nodeError) {
                    console.error("[班长热重载] 保存节点状态失败:", nodeError);
                }
            });
        }

        await Promise.allSettled(
            nodesToUpdate.map(async (nodeClass) => {
                try {
                    const response = await api.fetchApi(`/object_info/${encodeURIComponent(nodeClass)}`);
                    if (!response.ok) {
                        console.error(`[班长热重载] 获取节点定义失败: ${nodeClass} (${response.status})`);
                        return;
                    }
                    const nodeData = await response.json();
                    if (nodeData && nodeData[nodeClass]) {
                        app.registerNodeDef(nodeClass, nodeData[nodeClass]);
                        const existingNodes = app.graph.findNodesByType(nodeClass) || [];
                        const allInputs = {
                            ...(nodeData[nodeClass]?.input?.optional || {}),
                            ...(nodeData[nodeClass]?.input?.required || {}),
                        };
                        existingNodes.forEach((node) => {
                            if (node.widgets) {
                                node.widgets.forEach((widget) => {
                                    if (widget.type === "combo" && allInputs[widget.name]) {
                                        widget.options.values = allInputs[widget.name][0];
                                    }
                                });
                            }
                            node.refreshComboInNode?.(nodeData);
                        });
                    }
                } catch (error) {
                    console.error(`[班长热重载] 更新节点定义异常: ${nodeClass}`, error);
                }
            })
        );

        for (const state of savedStates.values()) {
            const node = app.graph.getNodeById(state.id);
            if (!node) continue;
            node.pos = state.pos;
            if (typeof node.setSize === "function") {
                node.setSize(state.size);
            } else {
                node.size = state.size;
            }
            Object.assign(node.properties, state.properties);
            if (node.widgets) {
                for (const w of node.widgets) {
                    if (state.widgets[w.name] !== undefined) {
                        try {
                            if (typeof w.loadValue === "function") {
                                await w.loadValue(state.widgets[w.name]);
                            } else {
                                const val = state.widgets[w.name];
                                w.value = val instanceof Promise ? await val : val;
                            }
                        } catch (error) {
                            console.warn(`[班长热重载] 恢复控件 ${w.name} 失败:`, error);
                        }
                    }
                }
            }
        }
        app.graph.setDirtyCanvas(true, true);
    } catch (error) {
        console.error("[班长热重载] 刷新画布节点失败:", error);
    }
}

async function fetchHotReloadConfig() {
    try {
        const res = await api.fetchApi("/banzhang/hotreload/config");
        if (!res.ok) return { enabled: true, exclude_modules: [], watchdog_available: true, lg_hotreload_active: false };
        return await res.json();
    } catch (e) {
        console.error("[班长热重载] 读取配置失败:", e);
        return { enabled: true, exclude_modules: [], watchdog_available: true, lg_hotreload_active: false };
    }
}

async function saveHotReloadConfig(payload) {
    const res = await api.fetchApi("/banzhang/hotreload/config_set", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    });
    return await res.json();
}

async function fetchAllModules() {
    try {
        const res = await api.fetchApi("/banzhang/hotreload/modules");
        if (!res.ok) return [];
        const data = await res.json();
        return data.modules || [];
    } catch (e) {
        console.error("[班长热重载] 获取模块列表失败:", e);
        return [];
    }
}

async function showHotReloadDialog() {
    const [cfg, allAvailableModules] = await Promise.all([
        fetchHotReloadConfig(),
        fetchAllModules(),
    ]);
    let enabled = Boolean(cfg.enabled);
    const modules = [...(cfg.exclude_modules || [])];

    const overlay = document.createElement("div");
    overlay.id = "bz-hotreload-dialog-overlay";
    Object.assign(overlay.style, {
        position: "fixed",
        inset: "0",
        backgroundColor: "rgba(0, 0, 0, 0.55)",
        zIndex: "9999",
    });

    const dialog = document.createElement("div");
    dialog.className = "bz-hotreload-dialog";
    Object.assign(dialog.style, {
        position: "fixed",
        top: "50%",
        left: "50%",
        transform: "translate(-50%, -50%)",
        backgroundColor: "#1a1a1a",
        border: "1px solid #444",
        borderRadius: "8px",
        padding: "20px",
        zIndex: "10000",
        minWidth: "460px",
        maxWidth: "640px",
        color: "#eee",
        boxShadow: "0 4px 23px 0 rgba(0, 0, 0, 0.35)",
    });

    const title = document.createElement("h2");
    title.textContent = "班长热重载配置";
    Object.assign(title.style, {
        margin: "0 0 12px 0",
        borderBottom: "1px solid #444",
        paddingBottom: "10px",
        fontSize: "18px",
    });
    dialog.appendChild(title);

    // 状态提示条
    const statusBar = document.createElement("div");
    Object.assign(statusBar.style, {
        display: "flex",
        justifyContent: "space-between",
        alignItems: "center",
        marginBottom: "14px",
        padding: "8px 10px",
        backgroundColor: "#252525",
        borderRadius: "4px",
        fontSize: "13px",
    });

    const toggleLabel = document.createElement("label");
    Object.assign(toggleLabel.style, { display: "flex", alignItems: "center", gap: "8px", cursor: "pointer" });
    const toggleInput = document.createElement("input");
    toggleInput.type = "checkbox";
    toggleInput.checked = enabled;
    const toggleText = document.createElement("span");
    toggleText.textContent = "启用自动文件监控热重载";
    toggleLabel.appendChild(toggleInput);
    toggleLabel.appendChild(toggleText);
    statusBar.appendChild(toggleLabel);

    const statusBadge = document.createElement("span");
    statusBadge.style.color = "#aaa";
    if (cfg.lg_hotreload_active) {
        statusBadge.textContent = "已检测到 LG_HotReload（自动监听已让位）";
        statusBadge.style.color = "#f0ad4e";
    } else if (!cfg.watchdog_available) {
        statusBadge.textContent = "未安装 watchdog（仅支持手动重载）";
        statusBadge.style.color = "#f0ad4e";
    } else {
        statusBadge.textContent = enabled ? "运行中" : "已暂停";
        statusBadge.style.color = enabled ? "#5cb85c" : "#aaa";
    }
    statusBar.appendChild(statusBadge);
    dialog.appendChild(statusBar);

    toggleInput.onchange = async () => {
        enabled = toggleInput.checked;
        await saveHotReloadConfig({ enabled, exclude_modules: modules });
        if (!cfg.lg_hotreload_active && cfg.watchdog_available) {
            statusBadge.textContent = enabled ? "运行中" : "已暂停";
            statusBadge.style.color = enabled ? "#5cb85c" : "#aaa";
        }
    };

    const desc = document.createElement("p");
    desc.textContent = "排除列表中的插件在修改代码时不会自动重载；你也可以在下方直接输入插件名手动立即重载。";
    Object.assign(desc.style, { margin: "0 0 12px 0", color: "#aaa", fontSize: "13px" });
    dialog.appendChild(desc);

    // 搜索已排除模块
    const searchInput = document.createElement("input");
    searchInput.type = "text";
    searchInput.placeholder = "搜索已排除的模块...";
    Object.assign(searchInput.style, {
        width: "100%",
        boxSizing: "border-box",
        padding: "8px",
        border: "1px solid #444",
        borderRadius: "4px",
        backgroundColor: "#333",
        color: "#eee",
        marginBottom: "10px",
    });
    dialog.appendChild(searchInput);

    const listContainer = document.createElement("div");
    Object.assign(listContainer.style, {
        maxHeight: "200px",
        overflowY: "auto",
        marginBottom: "16px",
        border: "1px solid #333",
        borderRadius: "4px",
        padding: "4px",
    });

    function renderModuleList(searchTerm = "") {
        listContainer.innerHTML = "";
        const filtered = searchTerm
            ? modules.filter((m) => m.toLowerCase().includes(searchTerm.toLowerCase()))
            : modules;

        if (filtered.length === 0) {
            const emptyMsg = document.createElement("div");
            emptyMsg.textContent = searchTerm ? "没有找到匹配的模块" : "没有排除的模块";
            Object.assign(emptyMsg.style, { padding: "10px", color: "#888", fontSize: "13px" });
            listContainer.appendChild(emptyMsg);
            return;
        }

        filtered.forEach((mod) => {
            const item = document.createElement("div");
            Object.assign(item.style, {
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                padding: "6px 8px",
                borderBottom: "1px solid #2e2e2e",
            });

            const nameSpan = document.createElement("span");
            nameSpan.appendChild(buildHighlightedNodes(mod, searchTerm));

            const delBtn = document.createElement("button");
            delBtn.textContent = "移除";
            delBtn.className = "comfy-btn";
            Object.assign(delBtn.style, { padding: "2px 8px", fontSize: "12px" });
            delBtn.onclick = async () => {
                const idx = modules.indexOf(mod);
                if (idx > -1) {
                    modules.splice(idx, 1);
                    await saveHotReloadConfig({ enabled, exclude_modules: modules });
                    renderModuleList(searchInput.value.trim());
                }
            };

            item.appendChild(nameSpan);
            item.appendChild(delBtn);
            listContainer.appendChild(item);
        });
    }

    let searchTimer;
    searchInput.addEventListener("input", (e) => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => renderModuleList(e.target.value.trim()), 200);
    });
    renderModuleList();
    dialog.appendChild(listContainer);

    // 输入模块名（添加排除 / 手动重载）
    const inputContainer = document.createElement("div");
    Object.assign(inputContainer.style, {
        display: "flex",
        flexDirection: "column",
        marginBottom: "14px",
        position: "relative",
    });

    const inputRow = document.createElement("div");
    Object.assign(inputRow.style, { display: "flex", gap: "8px" });

    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "输入插件目录名（支持下拉联想）";
    Object.assign(input.style, {
        flex: "1",
        padding: "8px",
        border: "1px solid #444",
        borderRadius: "4px",
        backgroundColor: "#333",
        color: "#eee",
    });

    const addBtn = document.createElement("button");
    addBtn.textContent = "加入排除";
    addBtn.className = "comfy-btn";
    addBtn.style.padding = "8px 12px";

    const reloadBtn = document.createElement("button");
    reloadBtn.textContent = "立即重载";
    reloadBtn.className = "comfy-btn";
    reloadBtn.style.padding = "8px 12px";

    inputRow.appendChild(input);
    inputRow.appendChild(addBtn);
    inputRow.appendChild(reloadBtn);

    const suggestionsContainer = document.createElement("div");
    Object.assign(suggestionsContainer.style, {
        position: "absolute",
        top: "100%",
        left: "0",
        right: "0",
        maxHeight: "180px",
        overflowY: "auto",
        backgroundColor: "#2c2c2c",
        border: "1px solid #444",
        borderRadius: "4px",
        zIndex: "10001",
        display: "none",
    });

    inputContainer.appendChild(inputRow);
    inputContainer.appendChild(suggestionsContainer);
    dialog.appendChild(inputContainer);

    const toast = document.createElement("div");
    Object.assign(toast.style, { fontSize: "12px", minHeight: "18px", color: "#5cb85c", marginBottom: "8px" });
    dialog.appendChild(toast);

    function updateSuggestions(term) {
        suggestionsContainer.innerHTML = "";
        if (!term) {
            suggestionsContainer.style.display = "none";
            return;
        }
        const matched = allAvailableModules.filter((m) =>
            m.toLowerCase().includes(term.toLowerCase())
        );
        if (matched.length === 0) {
            suggestionsContainer.style.display = "none";
            return;
        }
        matched.forEach((mod) => {
            const row = document.createElement("div");
            Object.assign(row.style, {
                padding: "7px 8px",
                cursor: "pointer",
                borderBottom: "1px solid #3c3c3c",
            });
            row.appendChild(buildHighlightedNodes(mod, term));
            row.onmouseover = () => (row.style.backgroundColor = "#444");
            row.onmouseout = () => (row.style.backgroundColor = "transparent");
            row.onclick = () => {
                input.value = mod;
                suggestionsContainer.style.display = "none";
            };
            suggestionsContainer.appendChild(row);
        });
        suggestionsContainer.style.display = "block";
    }

    let inputTimer;
    input.addEventListener("input", (e) => {
        clearTimeout(inputTimer);
        inputTimer = setTimeout(() => updateSuggestions(e.target.value.trim()), 150);
    });

    const onDocClick = (e) => {
        if (!inputContainer.contains(e.target)) {
            suggestionsContainer.style.display = "none";
        }
    };
    document.addEventListener("click", onDocClick);

    async function addExcludeModule() {
        const modName = input.value.trim();
        if (!modName || modules.includes(modName)) return;
        modules.push(modName);
        await saveHotReloadConfig({ enabled, exclude_modules: modules });
        input.value = "";
        suggestionsContainer.style.display = "none";
        renderModuleList(searchInput.value.trim());
        toast.style.color = "#5cb85c";
        toast.textContent = `已将 ${modName} 加入排除列表`;
    }

    addBtn.onclick = addExcludeModule;
    input.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
            e.preventDefault();
            addExcludeModule();
        }
    });

    reloadBtn.onclick = async () => {
        const modName = input.value.trim();
        if (!modName) {
            toast.style.color = "#f0ad4e";
            toast.textContent = "请先输入或选择要重载的插件目录名";
            return;
        }
        toast.style.color = "#aaa";
        toast.textContent = `正在重载 ${modName}...`;
        try {
            const res = await api.fetchApi("/banzhang/hotreload/reload_now", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ module: modName }),
            });
            const data = await res.json();
            if (data.ok) {
                toast.style.color = "#5cb85c";
                toast.textContent = `重载成功: ${modName}`;
            } else {
                toast.style.color = "#d9534f";
                toast.textContent = `重载失败: ${data.error || data.message || "未知错误"}`;
            }
        } catch (err) {
            toast.style.color = "#d9534f";
            toast.textContent = `请求异常: ${err.message}`;
        }
    };

    // 底部按钮
    const footer = document.createElement("div");
    Object.assign(footer.style, {
        display: "flex",
        justifyContent: "space-between",
        marginTop: "8px",
    });

    const addAllBtn = document.createElement("button");
    addAllBtn.textContent = "排除全部插件";
    addAllBtn.className = "comfy-btn";
    addAllBtn.style.padding = "8px 14px";
    addAllBtn.onclick = async () => {
        const newMods = allAvailableModules.filter((m) => !modules.includes(m));
        if (newMods.length > 0) {
            modules.push(...newMods);
            await saveHotReloadConfig({ enabled, exclude_modules: modules });
            renderModuleList(searchInput.value.trim());
            toast.style.color = "#5cb85c";
            toast.textContent = `已新增排除 ${newMods.length} 个插件`;
        }
    };

    const closeBtn = document.createElement("button");
    closeBtn.textContent = "关闭";
    closeBtn.className = "comfy-btn";
    closeBtn.style.padding = "8px 18px";

    function closeDialog() {
        document.removeEventListener("click", onDocClick);
        dialog.remove();
        overlay.remove();
    }
    closeBtn.onclick = closeDialog;
    overlay.onclick = closeDialog;

    footer.appendChild(addAllBtn);
    footer.appendChild(closeBtn);
    dialog.appendChild(footer);

    document.body.appendChild(overlay);
    document.body.appendChild(dialog);
    input.focus();
}

app.registerExtension({
    name: "Banzhang.HotReload",
    async setup() {
        api.removeEventListener("banzhang_hotreload_update", handleHotReloadUpdate);
        api.addEventListener("banzhang_hotreload_update", handleHotReloadUpdate);

        if (app.ui?.settings?.addSetting) {
            app.ui.settings.addSetting({
                id: "Banzhang.HotReload.Config",
                name: "班长热重载配置",
                category: ["班长全家桶", "热重载", "配置"],
                type: () => {
                    const wrap = document.createElement("div");
                    const btn = document.createElement("button");
                    btn.className = "comfy-btn";
                    btn.textContent = "打开热重载配置";
                    btn.onclick = () => showHotReloadDialog();
                    wrap.appendChild(btn);
                    return wrap;
                },
            });
        }
    },
});
