/* AC Evo Community Patches: free-roam admin tools. */
(() => {
    "use strict";

    const BUTTON_CLASS = "acevo-admin-btn";
    const MENU_CLASS = "acevo-admin-menu";
    const ITEM_CLASS = "acevo-admin-item";
    const DIALOG_CLASS = "acevo-admin-dialog";
    const UI_FONT = "rajdhani,sans-serif";
    const BUTTON_STYLE = [
        "pointer-events:auto",
        "cursor:pointer",
        "margin-left:auto",
        "align-self:center",
        "display:flex",
        "align-items:center",
        "padding:0.35rem 0.65rem",
        "border-radius:0.2rem",
        "background:rgba(21,23,23,0.9)",
        "color:#ffffff",
        "border:1px solid rgba(255,255,255,0.22)",
        "font-family:" + UI_FONT,
        "font-size:0.8rem",
        "font-weight:600",
        "letter-spacing:0.06em",
        "line-height:1",
        "white-space:nowrap",
        "text-transform:uppercase",
        "user-select:none",
    ].join(";");
    const BUTTON_OPEN_STYLE = [
        "pointer-events:auto",
        "cursor:pointer",
        "margin-left:auto",
        "align-self:center",
        "display:flex",
        "align-items:center",
        "padding:0.35rem 0.65rem",
        "border-radius:0.2rem",
        "background:#ffffff",
        "color:#111111",
        "border:1px solid #ffffff",
        "font-family:" + UI_FONT,
        "font-size:0.8rem",
        "font-weight:600",
        "letter-spacing:0.06em",
        "line-height:1",
        "white-space:nowrap",
        "text-transform:uppercase",
        "user-select:none",
    ].join(";");

    const ACTIONS = [
        {id: "kick", label: "Kick", command: "kick"},
        {id: "ban", label: "Ban permanently", command: "ban",
            confirm: "Ban this player permanently?"},
        {id: "mute", label: "Mute", command: "mute", separator: true},
        {id: "unmute", label: "Unmute", command: "unmute"},
        {id: "to_pit", label: "Send to pits", command: "to_pit", separator: true},
        {id: "disq", label: "Disqualify", command: "disq"},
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

    function playerCarNumber(row) {
        const data = playerData(row);
        if (!data) return null;
        for (const key of ["car_number", "carNumber", "number"]) {
            const value = data[key];
            if (value !== undefined && value !== null && String(value).trim()) {
                return String(value).trim();
            }
        }
        return null;
    }

    function carNumberOf(row) {
        const number = playerCarNumber(row);
        if (number) return number;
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

    function sendCommand(action, carNumber) {
        sendChat("\\" + action.command + " " + carNumber);
    }

    function setButtonOpen(button, open) {
        if (!button) return;
        button.setAttribute("style", open ? BUTTON_OPEN_STYLE : BUTTON_STYLE);
        button.style.pointerEvents = "auto";
    }

    function closeMenu() {
        if (activeMenu && activeMenu.menu && activeMenu.menu.parentNode) {
            activeMenu.menu.parentNode.removeChild(activeMenu.menu);
        }
        if (activeMenu && activeMenu.button) setButtonOpen(activeMenu.button, false);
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

    function makeAdminButton() {
        const button = document.createElement("div");
        button.className = BUTTON_CLASS + " focusable";
        button.setAttribute("role", "button");
        button.setAttribute("tabindex", "0");
        button.setAttribute("title", "Admin actions");
        button.setAttribute("style", BUTTON_STYLE);
        button.style.pointerEvents = "auto";
        button.textContent = "Admin";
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
            const width = 210;
            const height = 250;
            const vw = window.innerWidth || 1280;
            const vh = window.innerHeight || 720;
            left = Math.max(8, Math.min(rect.right - width, vw - width - 8));
            top = rect.bottom + 4;
            if (top + height > vh - 8) top = Math.max(8, rect.top - height - 4);
        } catch (error) {
            /* use default position */
        }
        menu.setAttribute("style", [
            "position:fixed",
            "left:" + Math.round(left) + "px",
            "top:" + Math.round(top) + "px",
            "z-index:2147483647",
            "min-width:12rem",
            "padding:0.25rem 0",
            "background:rgba(15,16,18,0.98)",
            "border:1px solid rgba(255,255,255,0.22)",
            "box-shadow:0 8px 24px rgba(0,0,0,0.55)",
            "font-family:" + UI_FONT,
            "color:#f2f4f8",
        ].join(";"));
        for (const action of ACTIONS) {
            if (action.separator) {
                const divider = document.createElement("div");
                divider.setAttribute("style", "height:1px;background:rgba(255,255,255,0.14);margin:0.25rem 0;");
                menu.appendChild(divider);
            }
            const item = document.createElement("div");
            item.className = ITEM_CLASS;
            item.setAttribute("role", "menuitem");
            item.setAttribute("data-action", action.id);
            item.setAttribute("style", [
                "pointer-events:auto",
                "cursor:pointer",
                "padding:0.55rem 0.9rem",
                "font-family:" + UI_FONT,
                "font-size:0.85rem",
                "font-weight:500",
                "letter-spacing:0.04em",
                "text-transform:uppercase",
                "color:#d8dbe0",
                "white-space:nowrap",
            ].join(";"));
            item.textContent = action.label;
            item.addEventListener("mouseover", () => {
                item.style.background = "#bd0000";
                item.style.color = "#ffffff";
            });
            item.addEventListener("mouseleave", () => {
                item.style.background = "transparent";
                item.style.color = "#d8dbe0";
            });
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
        setButtonOpen(button, true);
    }

    function selectAction(actionId, row) {
        closeMenu();
        const action = ACTIONS.find((item) => item.id === actionId);
        if (!action || !row) return;
        const carNumber = carNumberOf(row);
        log("action", actionId, "car_number", carNumber);
        if (!carNumber) return;
        if (action.confirm) {
            showConfirmDialog(action.confirm, action, carNumber);
            return;
        }
        sendCommand(action, carNumber);
    }

    function showConfirmDialog(text, action, carNumber) {
        closeDialog();
        const overlay = document.createElement("div");
        overlay.className = DIALOG_CLASS;
        overlay.setAttribute("style", [
            "position:fixed",
            "top:0",
            "left:0",
            "right:0",
            "bottom:0",
            "width:100%",
            "height:100%",
            "z-index:2147483647",
            "display:flex",
            "align-items:center",
            "justify-content:center",
            "background:rgba(0,0,0,0.6)",
            "pointer-events:auto",
            "font-family:" + UI_FONT,
        ].join(";"));
        const panel = document.createElement("div");
        panel.setAttribute("style", [
            "min-width:18rem",
            "max-width:24rem",
            "padding:1.1rem 1.2rem",
            "background:#151717",
            "border:1px solid rgba(255,255,255,0.22)",
            "border-radius:0.15rem",
            "box-shadow:0 10px 30px rgba(0,0,0,0.7)",
            "color:#ffffff",
            "text-align:center",
            "pointer-events:auto",
        ].join(";"));
        const title = document.createElement("div");
        title.setAttribute("style", "font-size:1rem;font-weight:600;letter-spacing:0.03em;margin-bottom:0.35rem;");
        title.textContent = text;
        const sub = document.createElement("div");
        sub.setAttribute("style", "font-size:0.85rem;color:#a2a9b4;margin-bottom:0.8rem;");
        sub.textContent = "Player #" + carNumber;
        const row = document.createElement("div");
        row.setAttribute("style", "display:flex;justify-content:center;align-items:center;margin-top:0.8rem;");
        const cancel = document.createElement("div");
        cancel.setAttribute("role", "button");
        cancel.setAttribute("style", [
            "pointer-events:auto",
            "cursor:pointer",
            "padding:0.45rem 0.9rem",
            "margin-right:0.5rem",
            "border-radius:0.2rem",
            "border:1px solid rgba(255,255,255,0.22)",
            "background:transparent",
            "color:#f2f4f8",
            "font-family:" + UI_FONT,
            "font-size:0.85rem",
            "font-weight:600",
            "letter-spacing:0.05em",
            "text-transform:uppercase",
        ].join(";"));
        cancel.textContent = "Cancel";
        cancel.addEventListener("click", (event) => { stopEvent(event); closeDialog(); });
        const confirm = document.createElement("div");
        confirm.setAttribute("role", "button");
        confirm.setAttribute("style", [
            "pointer-events:auto",
            "cursor:pointer",
            "padding:0.45rem 0.9rem",
            "border-radius:0.2rem",
            "border:1px solid #bd0000",
            "background:#bd0000",
            "color:#ffffff",
            "font-family:" + UI_FONT,
            "font-size:0.85rem",
            "font-weight:600",
            "letter-spacing:0.05em",
            "text-transform:uppercase",
        ].join(";"));
        confirm.textContent = action.label;
        confirm.addEventListener("click", (event) => {
            stopEvent(event);
            closeDialog();
            sendCommand(action, carNumber);
        });
        row.appendChild(cancel);
        row.appendChild(confirm);
        panel.appendChild(title);
        panel.appendChild(sub);
        panel.appendChild(row);
        overlay.appendChild(panel);
        overlay.addEventListener("click", (event) => {
            if (event && event.target === overlay) { stopEvent(event); closeDialog(); }
        });
        document.body.appendChild(overlay);
        activeDialog = overlay;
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
            const button = makeAdminButton();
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
