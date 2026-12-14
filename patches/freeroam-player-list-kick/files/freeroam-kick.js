/* AC Evo Community Patches: kick button in the free-roam player list. */
(() => {
    "use strict";

    const BUTTON_CLASS = "acevo-kick-btn";
    const BUTTON_STYLE = [
        "pointer-events:auto",
        "cursor:pointer",
        "margin-left:auto",
        "align-self:center",
        "padding:0.35rem 0.8rem",
        "border-radius:0.4rem",
        "background:#b3261e",
        "color:#ffffff",
        "font-size:0.8em",
        "font-weight:600",
        "line-height:1.2",
        "white-space:nowrap",
        "border:1px solid rgba(255,255,255,0.25)",
        "user-select:none",
    ].join(";");

    let lastKickAt = 0;

    function log(...args) {
        try {
            console.log("[ACEVO-KICK]", ...args);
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
            const messages = node.messages;
            if (messages) return messages;
        } catch (error) {
            /* ignore */
        }
        return null;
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
                if (key.toLowerCase().includes("caronfreeroam")) {
                    return messages[key];
                }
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

    function sendKick(carNumber) {
        const number = String(carNumber).trim();
        if (!number) return;
        const payload = {message: "\\kick " + number, type: "UINormal"};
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

    function triggerKick(row, event) {
        if (event) {
            if (event.preventDefault) event.preventDefault();
            if (event.stopPropagation) event.stopPropagation();
            if (event.stopImmediatePropagation) event.stopImmediatePropagation();
        }
        const now = Date.now();
        if (now - lastKickAt < 250) return;
        lastKickAt = now;
        let data = null;
        try {
            data = playerData(row);
        } catch (error) {
            log("player data error", error);
        }
        const carNumber = carNumberOf(row);
        const name = row.querySelector(".poi-item-name");
        const text = name ? (name.textContent || name.innerText || "") : "";
        let keys = [];
        try {
            keys = data ? Object.keys(data) : [];
        } catch (error) {
            keys = [];
        }
        log("clicked", "car_number", carNumber, "dataKeys", keys.join(","), "text", text);
        if (carNumber) sendKick(carNumber);
    }

    function decorate() {
        if (!isAdmin()) {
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
            button.setAttribute("title", "Kick this player");
            button.setAttribute("style", BUTTON_STYLE);
            button.style.pointerEvents = "auto";
            button.textContent = "Kick";
            button.addEventListener("click", (event) => triggerKick(row, event));
            button.addEventListener("sn:enter-down", (event) => triggerKick(row, event));
            row.appendChild(button);
        }
    }

    document.addEventListener("click", (event) => {
        const target = event.target;
        if (!target || !target.closest) return;
        const button = target.closest("." + BUTTON_CLASS);
        if (!button) return;
        const row = button.closest("#panelPlayers .player.poi-item-header") ||
            button.closest(".player");
        log("delegated click", Boolean(row));
        if (row) triggerKick(row, event);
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
