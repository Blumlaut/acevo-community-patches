/* AC Evo Community Patches: free-roam admin tools. */
(() => {
    "use strict";

    const BUTTON_CLASS = "acevo-admin-btn";
    const MENU_CLASS = "acevo-admin-menu";
    const ITEM_CLASS = "acevo-admin-item";
    const DIALOG_CLASS = "acevo-admin-dialog";
    const BUTTON_STYLE = [
        "pointer-events:auto",
        "cursor:pointer",
        "margin-left:auto",
        "align-self:center",
        "padding:0.35rem 0.8rem",
        "border-radius:0.4rem",
        "background:#1f5fa8",
        "color:#ffffff",
        "font-size:0.8em",
        "font-weight:600",
        "line-height:1.2",
        "white-space:nowrap",
        "border:1px solid rgba(255,255,255,0.25)",
        "user-select:none",
    ].join(";");

    const ACTIONS = [
        {id: "kick", label: "Kick", command: "kick", danger: true},
        {id: "ban", label: "Ban permanently", command: "ban", danger: true,
            confirm: "Ban this player permanently?"},
        {id: "mute", label: "Mute", command: "mute", separator: true},
        {id: "unmute", label: "Unmute", command: "unmute"},
        {id: "to_pit", label: "Send to pits", command: "to_pit", separator: true},
        {id: "disq", label: "Disqualify", command: "disq", danger: true},
        {id: "ballast", label: "Ballast…", command: "ballast", separator: true,
            input: {title: "Ballast", unit: "kg", placeholder: "e.g. 20"}},
        {id: "restrictor", label: "Restrictor…", command: "restrictor",
            input: {title: "Restrictor", unit: "%", placeholder: "e.g. 10", min: 0, max: 100}},
        {id: "add_penalty", label: "Add time penalty…", command: "add_penalty",
            input: {title: "Time penalty", unit: "seconds", placeholder: "e.g. 5"}},
        {id: "del_penalty", label: "Remove time penalty…", command: "del_penalty",
            input: {title: "Time penalty", unit: "seconds", placeholder: "e.g. 5"}},
    ];

    const handledEvents = typeof WeakSet !== "undefined" ? new WeakSet() : null;
    let activeMenu = null;
    let activeDialog = null;

    function log(...args) {
        try {
            console.log("[ACEVO-ADMIN]", ...args);
        } catch (error) {
            /* logging is optional */
        }
    }

    function isAdmin() {
        if (document.body && document.body.classList.contains("is-admin")) {
            return true;
        }
        return !!(window.ModelUIState && window.ModelUIState.is_admin);
    }

    function messagesOf(node) {
        if (!node) return null;
        try {
            return node.messages || null;
        } catch (error) {
            return null;
        }
    }

    function playerData(row) {
        let node = row;
        for (let depth = 0; node && depth < 5; depth += 1, node = node.parentElement) {
            const messages = messagesOf(node);
            if (!messages) continue;
            if (messages.CarOnFreeRoam) return messages.CarOnFreeRoam;
            let keys = [];
            try {
                keys = Object.keys(messages);
            } catch (error) {
                keys = [];
            }
            for (const key of keys) {
                if (key.toLowerCase().includes("caronfreeroam")) return messages[key];
            }
        }
        return null;
    }

    function carNumberOf(row) {
        const data = playerData(row);
        if (data) {
            for (const key of ["car_number", "carNumber", "number"]) {
                const value = data[key];
                if (value !== undefined && value !== null && String(value).trim()) {
                    return String(value).trim();
                }
            }
        }
        const name = row.querySelector(".poi-item-name");
        const text = name ? (name.textContent || name.innerText || "") : "";
        const match = text.match(/#\s*(\S+)/);
        return match ? match[1] : null;
    }

    function sendChat(message) {
        const payload = {message: message, type: "UINormal"};
        const ui = window.ksUI;
        log("sending", payload, "ksUI", typeof ui,
            ui && typeof ui.requestNoResponse,
            ui && typeof ui.triggerUICommand);
        if (ui && typeof ui.requestNoResponse === "function") {
            ui.requestNoResponse("GameMode", "SendChatMessage", payload);
            return;
        }
        if (ui && typeof ui.triggerUICommand === "function") {
            ui.triggerUICommand("GameModeRequestSendChatMessage", payload);
            return;
        }
        log("UI bridge unavailable");
    }

    function sendCommand(action, carNumber, extra) {
        let message = "\\" + action.command + " " + carNumber;
        if (extra !== undefined && extra !== null && String(extra).length) {
            message += " " + String(extra);
        }
        sendChat(message);
    }

    function closeMenu() {
        if (activeMenu && activeMenu.menu && activeMenu.menu.parentNode) {
            activeMenu.menu.parentNode.removeChild(activeMenu.menu);
        }
        activeMenu = null;
    }

    function closeDialog() {
        if (activeDialog && activeDialog.parentNode) {
            activeDialog.parentNode.removeChild(activeDialog);
        }
        activeDialog = null;
    }

    function stopEvent(event) {
        if (!event) return;
        if (event.preventDefault) event.preventDefault();
        if (event.stopPropagation) event.stopPropagation();
        if (event.stopImmediatePropagation) event.stopImmediatePropagation();
    }

    function createButton(label, danger) {
        const button = document.createElement("div");
        button.className = BUTTON_CLASS + "-action";
        button.setAttribute("role", "button");
        button.setAttribute("style", [
            "pointer-events:auto",
            "cursor:pointer",
            "padding:0.55rem 0.8rem",
            "border-radius:0.35rem",
            "font-size:0.85em",
            "font-weight:500",
            "white-space:nowrap",
            "color:" + (danger ? "#ff8a80" : "#f2f4f8"),
        ].join(";"));
        button.textContent = label;
        return button;
    }

    function openMenu(button, row) {
        closeMenu();
        const menu = document.createElement("div");
        menu.className = MENU_CLASS;
        menu.setAttribute("role", "menu");
        let left = 100;
        let top = 100;
        try {
            const rect = button.getBoundingClientRect();
            const width = 230;
            const height = 360;
            const vw = window.innerWidth || 1280;
            const vh = window.innerHeight || 720;
            left = Math.max(8, Math.min(rect.right - width, vw - width - 8));
            top = rect.bottom + 6;
            if (top + height > vh - 8) top = Math.max(8, rect.top - height - 6);
        } catch (error) {
            /* use default position */
        }
        menu.setAttribute("style", [
            "position:fixed",
            "left:" + Math.round(left) + "px",
            "top:" + Math.round(top) + "px",
            "z-index:2147483647",
            "min-width:14rem",
            "max-height:70vh",
            "overflow-y:auto",
            "padding:0.35rem",
            "border-radius:0.5rem",
            "background:#1b1d22",
            "border:1px solid #3a3f48",
            "box-shadow:0 10px 30px rgba(0,0,0,0.6)",
            "font-family:inherit",
            "color:#f2f4f8",
        ].join(";"));
        for (const action of ACTIONS) {
            if (action.separator) {
                const divider = document.createElement("div");
                divider.setAttribute("style", "height:1px;background:#3a3f48;margin:0.3rem 0;");
                menu.appendChild(divider);
            }
            const item = createButton(action.label, action.danger);
            item.className = ITEM_CLASS;
            item.setAttribute("data-action", action.id);
            item.addEventListener("click", (event) => {
                if (handledEvents && event && handledEvents.has(event)) return;
                if (handledEvents && event) handledEvents.add(event);
                stopEvent(event);
                selectAction(action.id, row);
            });
            menu.appendChild(item);
        }
        document.body.appendChild(menu);
        activeMenu = {menu: menu, button: button, row: row};
    }

    function selectAction(actionId, row) {
        closeMenu();
        const action = ACTIONS.find((item) => item.id === actionId);
        if (!action || !row) return;
        const carNumber = carNumberOf(row);
        log("action", actionId, "car_number", carNumber);
        if (!carNumber) return;
        if (action.input) {
            showInputDialog(action, carNumber);
            return;
        }
        if (action.confirm) {
            showConfirmDialog(action.confirm, action, carNumber);
            return;
        }
        sendCommand(action, carNumber);
    }

    function dialogStyle() {
        return [
            "position:fixed",
            "inset:0",
            "z-index:2147483647",
            "display:flex",
            "align-items:center",
            "justify-content:center",
            "background:rgba(0,0,0,0.55)",
            "pointer-events:auto",
            "font-family:inherit",
        ].join(";");
    }

    function panelStyle() {
        return [
            "min-width:20rem",
            "max-width:26rem",
            "padding:1.2rem",
            "border-radius:0.6rem",
            "background:#1b1d22",
            "border:1px solid #3a3f48",
            "box-shadow:0 10px 30px rgba(0,0,0,0.7)",
            "color:#f2f4f8",
            "pointer-events:auto",
        ].join(";");
    }

    function buttonRow(cancelText, confirmText, danger, onConfirm) {
        const row = document.createElement("div");
        row.setAttribute("style", "display:flex;justify-content:flex-end;gap:0.5rem;margin-top:1rem;");
        const cancel = document.createElement("div");
        cancel.setAttribute("role", "button");
        cancel.setAttribute("style", "pointer-events:auto;cursor:pointer;padding:0.5rem 0.9rem;border-radius:0.35rem;background:#2a2e36;color:#f2f4f8;font-size:0.85em;font-weight:500;");
        cancel.textContent = cancelText;
        cancel.addEventListener("click", (event) => { stopEvent(event); closeDialog(); });
        const confirm = document.createElement("div");
        confirm.setAttribute("role", "button");
        confirm.setAttribute("style", "pointer-events:auto;cursor:pointer;padding:0.5rem 0.9rem;border-radius:0.35rem;background:" + (danger ? "#b3261e" : "#1f5fa8") + ";color:#ffffff;font-size:0.85em;font-weight:600;");
        confirm.textContent = confirmText;
        confirm.addEventListener("click", (event) => { stopEvent(event); onConfirm(); });
        row.appendChild(cancel);
        row.appendChild(confirm);
        return row;
    }

    function showConfirmDialog(text, action, carNumber) {
        closeDialog();
        const overlay = document.createElement("div");
        overlay.className = DIALOG_CLASS;
        overlay.setAttribute("style", dialogStyle());
        const panel = document.createElement("div");
        panel.setAttribute("style", panelStyle());
        const title = document.createElement("div");
        title.setAttribute("style", "font-size:1rem;font-weight:600;margin-bottom:0.6rem;");
        title.textContent = text;
        const sub = document.createElement("div");
        sub.setAttribute("style", "font-size:0.85em;color:#a2a9b4;margin-bottom:0.4rem;");
        sub.textContent = "Player #" + carNumber;
        panel.appendChild(title);
        panel.appendChild(sub);
        panel.appendChild(buttonRow("Cancel", action.label, action.danger, () => {
            closeDialog();
            sendCommand(action, carNumber);
        }));
        overlay.appendChild(panel);
        overlay.addEventListener("click", (event) => {
            if (event && event.target === overlay) { stopEvent(event); closeDialog(); }
        });
        document.body.appendChild(overlay);
        activeDialog = overlay;
    }

    function showInputDialog(action, carNumber) {
        closeDialog();
        const spec = action.input;
        const overlay = document.createElement("div");
        overlay.className = DIALOG_CLASS;
        overlay.setAttribute("style", dialogStyle());
        const panel = document.createElement("div");
        panel.setAttribute("style", panelStyle());
        const title = document.createElement("div");
        title.setAttribute("style", "font-size:1rem;font-weight:600;margin-bottom:0.2rem;");
        title.textContent = action.label.replace("…", "") + " — player #" + carNumber;
        const label = document.createElement("div");
        label.setAttribute("style", "font-size:0.85em;color:#a2a9b4;margin-bottom:0.4rem;");
        label.textContent = spec.title + (spec.unit ? " (" + spec.unit + ")" : "");
        const input = document.createElement("input");
        input.setAttribute("type", "text");
        input.setAttribute("inputmode", "decimal");
        input.setAttribute("placeholder", spec.placeholder || "");
        input.setAttribute("style", [
            "width:100%",
            "box-sizing:border-box",
            "padding:0.5rem 0.6rem",
            "border-radius:0.35rem",
            "border:1px solid #3a3f48",
            "background:#121418",
            "color:#f2f4f8",
            "font:inherit",
            "pointer-events:auto",
        ].join(";"));
        const error = document.createElement("div");
        error.setAttribute("style", "min-height:1.1rem;color:#ff8a80;font-size:0.8em;margin-top:0.35rem;");
        const submit = () => {
            const raw = (input.value || "").trim();
            const value = Number(raw);
            if (!raw || !isFinite(value)) {
                error.textContent = "Enter a number.";
                return;
            }
            if (spec.min !== undefined && value < spec.min) {
                error.textContent = "Must be at least " + spec.min + ".";
                return;
            }
            if (spec.max !== undefined && value > spec.max) {
                error.textContent = "Must be at most " + spec.max + ".";
                return;
            }
            closeDialog();
            sendCommand(action, carNumber, raw);
        };
        input.addEventListener("keydown", (event) => {
            if (!event) return;
            if (event.key === "Enter" || event.keyCode === 13) {
                stopEvent(event);
                submit();
            } else if (event.key === "Escape" || event.keyCode === 27) {
                stopEvent(event);
                closeDialog();
            }
        });
        panel.appendChild(title);
        panel.appendChild(label);
        panel.appendChild(input);
        panel.appendChild(error);
        panel.appendChild(buttonRow("Cancel", "Send", action.danger, submit));
        overlay.appendChild(panel);
        overlay.addEventListener("click", (event) => {
            if (event && event.target === overlay) { stopEvent(event); closeDialog(); }
        });
        document.body.appendChild(overlay);
        activeDialog = overlay;
        try { input.focus(); } catch (error) { /* ignore */ }
    }

    function decorate() {
        if (!isAdmin()) {
            closeMenu();
            document.querySelectorAll("." + BUTTON_CLASS).forEach((button) => button.remove());
            return;
        }
        const rows = document.querySelectorAll("#panelPlayers .player.poi-item-header");
        for (const row of rows) {
            if (row.querySelector("." + BUTTON_CLASS)) continue;
            const button = document.createElement("div");
            button.className = BUTTON_CLASS + " focusable";
            button.setAttribute("role", "button");
            button.setAttribute("tabindex", "0");
            button.setAttribute("title", "Admin actions");
            button.setAttribute("style", BUTTON_STYLE);
            button.style.pointerEvents = "auto";
            button.textContent = "Admin ▾";
            button.addEventListener("click", (event) => {
                if (handledEvents && event && handledEvents.has(event)) return;
                if (handledEvents && event) handledEvents.add(event);
                stopEvent(event);
                if (activeMenu && activeMenu.button === button) {
                    closeMenu();
                    return;
                }
                openMenu(button, row);
            });
            row.appendChild(button);
        }
    }

    document.addEventListener("click", (event) => {
        if (handledEvents && event && handledEvents.has(event)) return;
        const target = event && event.target;
        if (!target || !target.closest) return;
        const item = target.closest("." + ITEM_CLASS);
        if (item) {
            if (handledEvents && event) handledEvents.add(event);
            stopEvent(event);
            if (activeMenu) selectAction(item.getAttribute("data-action"), activeMenu.row);
            return;
        }
        const button = target.closest("." + BUTTON_CLASS);
        if (button) {
            if (handledEvents && event) handledEvents.add(event);
            stopEvent(event);
            const row = button.closest("#panelPlayers .player.poi-item-header") ||
                button.closest(".player");
            if (row) openMenu(button, row);
            return;
        }
        if (activeMenu && !target.closest("." + MENU_CLASS)) {
            closeMenu();
        }
    }, true);

    let observer = null;
    if (typeof MutationObserver !== "undefined") {
        observer = new MutationObserver(() => decorate());
    }
    function start() {
        if (observer && document.body) {
            observer.observe(document.body, {childList: true, subtree: true});
        }
        decorate();
    }
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
    setInterval(decorate, 400);
})();
