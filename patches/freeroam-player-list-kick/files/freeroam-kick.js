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

    function isAdmin() {
        if (document.body && document.body.classList.contains("is-admin")) {
            return true;
        }
        return !!(window.ModelUIState && window.ModelUIState.is_admin);
    }

    function playerData(row) {
        try {
            const messages = row.messages;
            if (!messages) return null;
            if (messages.CarOnFreeRoam) return messages.CarOnFreeRoam;
            for (const key of Object.keys(messages)) {
                if (key.toLowerCase().includes("caronfreeroam")) {
                    return messages[key];
                }
            }
        } catch (error) {
            console.warn("Kick button: could not read player data", error);
        }
        return null;
    }

    function sendKick(carNumber) {
        if (carNumber === null || carNumber === undefined) return;
        const number = String(carNumber).trim();
        if (!number) return;
        const ui = window.ksUI;
        if (!ui || typeof ui.requestNoResponse !== "function") {
            console.warn("Kick button: UI bridge is not ready");
            return;
        }
        ui.requestNoResponse("GameMode", "SendChatMessage", {
            message: "\\kick " + number,
            type: "UINormal",
        });
    }

    function removeButtons() {
        document.querySelectorAll("." + BUTTON_CLASS).forEach((button) => button.remove());
    }

    function decorate() {
        if (!isAdmin()) {
            removeButtons();
            return;
        }
        const rows = document.querySelectorAll("#panelPlayers .player.poi-item-header");
        for (const row of rows) {
            if (row.querySelector("." + BUTTON_CLASS)) continue;
            const button = document.createElement("div");
            button.className = BUTTON_CLASS;
            button.setAttribute("role", "button");
            button.setAttribute("title", "Kick this player");
            button.setAttribute("style", BUTTON_STYLE);
            button.textContent = "Kick";
            button.addEventListener("click", (event) => {
                if (event && event.preventDefault) event.preventDefault();
                if (event && event.stopPropagation) event.stopPropagation();
                const data = playerData(row);
                if (data && data.car_number !== undefined && data.car_number !== null) {
                    sendKick(data.car_number);
                    return;
                }
                const name = row.querySelector(".poi-item-name");
                const match = name && name.textContent ? name.textContent.match(/#\s*(\S+)\s*$/) : null;
                if (match) sendKick(match[1]);
            });
            row.appendChild(button);
        }
    }

    let observer = null;
    if (typeof MutationObserver !== "undefined") {
        observer = new MutationObserver(() => decorate());
    }
    function start() {
        if (observer && document.body) {
            observer.observe(document.body, { childList: true, subtree: true });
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
