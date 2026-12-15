/* AC Evo Community Patches: teleport and navigate to players from the free-roam map. */
(() => {
    "use strict";

    const TELEPORT_MAGIC_DEC = "7544848789798912"; // 0x001ACE0000000000
    const POPUP_ID = "acevo-player-popup";
    const UI_FONT = "rajdhani,sans-serif";
    const DRIVERS_CACHE_MS = 5000;

    let popup = null;
    let popupToken = 0;
    let openCar = null;
    let openPguid = null;
    let driversCache = { at: 0, entries: [] };

    function log(...args) {
        try {
            console.log("[ACEVO-PLAYER]", ...args);
        } catch (error) {
            /* logging is optional */
        }
    }

    function translate(id, fallback) {
        try {
            if (window.engine && typeof window.engine.translate === "function") {
                const text = window.engine.translate(id);
                if (text && text !== id) return text;
            }
        } catch (error) {
            /* translation is optional */
        }
        return fallback;
    }

    function sendCommand(name, payload) {
        const engine = window.engine;
        if (!engine || typeof engine.trigger !== "function") {
            log("engine unavailable");
            return;
        }
        const command = "FreeRoamRequest" + name;
        const data = Object.assign({}, payload || {});
        data.__Type = command;
        try {
            engine.trigger("OnUICommand", command, data);
        } catch (error) {
            log("command failed", command, error);
        }
    }

    function fixed64Text(value) {
        try {
            const state = window.ModelUIFreeRoamState;
            const poi = state && Array.isArray(state.poi) && state.poi[0];
            if (poi && poi.guid !== undefined && poi.guid !== null) {
                if (typeof poi.guid === "number") return Number(value);
                if (typeof poi.guid === "bigint") return BigInt(value);
            }
        } catch (error) {
            /* use the string form */
        }
        return value;
    }

    function normalize(value) {
        return String(value === undefined || value === null ? "" : value)
            .trim()
            .toLowerCase()
            .replace(/\s+/g, " ");
    }

    function cleanName(value) {
        return normalize(value).replace(/\s*#\s*\d+\s*$/, "");
    }

    function findPguid(car, drivers) {
        if (!Array.isArray(drivers) || !drivers.length) return null;
        const name = cleanName(car.player_name);
        const model = normalize(car.car_guid);
        const carName = normalize(car.car_name);
        let matches = drivers.filter((driver) => {
            return driver && driver.car_id && name && cleanName(driver.driver_name) === name;
        });
        if (matches.length > 1 && model) {
            const byModel = matches.filter((driver) => normalize(driver.car_mech) === model);
            if (byModel.length === 1) matches = byModel;
        }
        if (matches.length) return matches[0].car_id;
        if (model) {
            const byModel = drivers.filter((driver) => {
                return driver && driver.car_id && normalize(driver.car_mech) === model;
            });
            if (byModel.length === 1) return byModel[0].car_id;
        }
        if (carName) {
            const byName = drivers.filter((driver) => {
                return driver && driver.car_id && normalize(driver.driver_name) === carName;
            });
            if (byName.length === 1) return byName[0].car_id;
        }
        return null;
    }

    function requestDrivers(callback) {
        const engine = window.engine;
        if (!engine || typeof engine.on !== "function") {
            callback(driversCache.entries);
            return;
        }
        let done = false;
        let handler = null;
        const finish = (entries) => {
            if (done) return;
            done = true;
            clearTimeout(timer);
            try {
                if (handler && typeof handler.clear === "function") handler.clear();
            } catch (error) {
                /* ignore */
            }
            callback(Array.isArray(entries) ? entries : []);
        };
        const timer = setTimeout(() => finish(driversCache.entries), 1500);
        try {
            handler = engine.on("FreeRoamResponseDriversList", (data) => {
                const entries = data && Array.isArray(data.drivers)
                    ? data.drivers
                    : (Array.isArray(data) ? data : []);
                if (entries.length) driversCache = { at: Date.now(), entries: entries };
                finish(entries);
            });
        } catch (error) {
            log("cannot listen for drivers", error);
            finish(driversCache.entries);
            return;
        }
        sendCommand("DriversList", { request: true });
    }

    function makeButton(label, onClick) {
        const button = document.createElement("div");
        button.className = "poi-popup-button focusable acevo-player-action";
        button.setAttribute("role", "button");
        button.setAttribute("tabindex", "0");
        button.setAttribute("style", [
            "pointer-events:auto",
            "cursor:pointer",
            "display:flex",
            "align-items:center",
            "justify-content:center",
            "padding:0.45rem 0.8rem",
            "border-radius:0.2rem",
            "background:rgba(21,23,23,0.9)",
            "color:#ffffff",
            "border:1px solid rgba(255,255,255,0.22)",
            "font-family:" + UI_FONT,
            "font-size:0.82rem",
            "font-weight:600",
            "letter-spacing:0.05em",
            "line-height:1",
            "white-space:nowrap",
            "text-transform:uppercase",
            "user-select:none",
        ].join(";"));
        button.textContent = label;
        if (onClick) {
            button.addEventListener("click", (event) => {
                if (event) {
                    if (event.preventDefault) event.preventDefault();
                    if (event.stopPropagation) event.stopPropagation();
                    if (event.stopImmediatePropagation) event.stopImmediatePropagation();
                }
                onClick();
            });
        }
        return button;
    }

    function setPopupStatus(text) {
        if (!popup) return;
        const status = popup.querySelector(".acevo-player-status");
        if (status) status.textContent = text || "";
    }

    function setActionsEnabled(enabled) {
        if (!popup) return;
        popup.querySelectorAll(".acevo-player-action").forEach((button) => {
            button.style.opacity = enabled ? "1" : "0.45";
            button.style.pointerEvents = enabled ? "auto" : "none";
        });
    }

    function closePopup() {
        popupToken += 1;
        if (popup && popup.parentNode) popup.parentNode.removeChild(popup);
        popup = null;
        openCar = null;
        openPguid = null;
    }

    function placePopup(anchor) {
        if (!popup || !anchor) return;
        let rect;
        try {
            rect = anchor.getBoundingClientRect();
        } catch (error) {
            return;
        }
        const width = 220;
        const height = 150;
        const vw = window.innerWidth || 1280;
        const vh = window.innerHeight || 720;
        let left = Math.min(Math.max(8, rect.left), vw - width - 8);
        let top = rect.bottom + 8;
        if (top + height > vh - 8) top = Math.max(8, rect.top - height - 8);
        popup.style.left = Math.round(left) + "px";
        popup.style.top = Math.round(top) + "px";
    }

    function openPlayerPopup(car, anchor) {
        if (!car || car.is_player) {
            closePopup();
            return;
        }
        closePopup();
        if (!document.getElementById("panelPlayers")) return;
        const token = popupToken;
        openCar = car;

        const panel = document.createElement("div");
        panel.id = POPUP_ID;
        panel.className = "poi-popup acevo-player-popup";
        panel.setAttribute("style", [
            "position:fixed",
            "z-index:2147483646",
            "min-width:13rem",
            "max-width:16rem",
            "padding:0.75rem",
            "background:rgba(15,16,18,0.98)",
            "border:1px solid rgba(255,255,255,0.22)",
            "box-shadow:0 8px 24px rgba(0,0,0,0.55)",
            "font-family:" + UI_FONT,
            "color:#f2f4f8",
            "pointer-events:auto",
        ].join(";"));

        const name = document.createElement("div");
        name.className = "poi-popup-name acevo-player-name";
        name.setAttribute("style", [
            "margin-bottom:0.15rem",
            "font-family:" + UI_FONT,
            "font-size:0.95rem",
            "font-weight:700",
            "letter-spacing:0.03em",
            "white-space:nowrap",
            "overflow:hidden",
            "text-overflow:ellipsis",
        ].join(";"));
        const label = String(car.player_name || "").trim();
        const number = car.car_number !== undefined && car.car_number !== null && String(car.car_number).trim()
            ? " #" + String(car.car_number).trim()
            : "";
        name.textContent = (label || translate("lblPlayer", "Player")) + number;
        panel.appendChild(name);

        const status = document.createElement("div");
        status.className = "acevo-player-status";
        status.setAttribute("style", [
            "min-height:0.9rem",
            "margin-bottom:0.45rem",
            "font-family:" + UI_FONT,
            "font-size:0.75rem",
            "letter-spacing:0.03em",
            "color:#a2a9b4",
        ].join(";"));
        status.textContent = translate("lblLoading", "Loading...");
        panel.appendChild(status);

        const controls = document.createElement("div");
        controls.className = "poi-popup-controls acevo-player-controls";
        controls.setAttribute("style", "display:flex;gap:0.45rem;pointer-events:auto;");

        const teleport = makeButton(translate("btnTeleport", "Teleport"), () => {
            if (!openCar || !openPguid) return;
            const pguid = openPguid;
            closePopup();
            sendCommand("NavigateTo", {
                dest_type: "FreeRoamNavigationDest_TO_DRIVER",
                type: "FreeRoamNavigationType_FAST",
                poi_id: fixed64Text(TELEPORT_MAGIC_DEC),
                chase_car_id: pguid,
            });
            log("teleport request", label, pguid);
        });
        const navigate = makeButton(translate("btnNavigate", "Navigate"), () => {
            if (!openCar || !openPguid) return;
            const pguid = openPguid;
            closePopup();
            sendCommand("NavigateTo", {
                dest_type: "FreeRoamNavigationDest_TO_DRIVER",
                type: "FreeRoamNavigationType_FAST",
                poi_id: fixed64Text("0"),
                chase_car_id: pguid,
            });
            log("navigate request", label, pguid);
        });
        controls.appendChild(teleport);
        controls.appendChild(navigate);
        panel.appendChild(controls);

        panel.addEventListener("click", (event) => {
            if (event && event.stopPropagation) event.stopPropagation();
        });

        document.body.appendChild(panel);
        popup = panel;
        openPguid = null;
        setActionsEnabled(false);
        placePopup(anchor);
        window.setTimeout(() => {
            if (popup === panel) placePopup(anchor);
        }, 60);

        const cachedEntries = Date.now() - driversCache.at <= DRIVERS_CACHE_MS && driversCache.entries.length > 0
            ? driversCache.entries
            : null;
        const applyEntries = (entries) => {
            if (popup !== panel || token !== popupToken) return;
            const pguid = findPguid(car, entries);
            if (pguid) {
                openPguid = pguid;
                setPopupStatus("");
                setActionsEnabled(true);
            } else {
                setPopupStatus(translate("lblPlayerNotFound", "Player not found"));
                setActionsEnabled(false);
            }
        };
        if (cachedEntries) {
            applyEntries(cachedEntries);
        }
        requestDrivers((entries) => {
            if (popup !== panel || token !== popupToken) return;
            applyEntries(entries && entries.length ? entries : (driversCache.entries || []));
        });
    }

    function carsVisible() {
        const state = window.ModelUIFreeRoamState;
        const cars = state && Array.isArray(state.cars_on_freeroam) ? state.cars_on_freeroam : [];
        return cars.filter((car) => car && car.coord_x != 0 && car.coord_y != 0);
    }

    function carForMarker(marker) {
        const cars = carsVisible();
        const match = /(?:^|\s)driver-(\d+)(?:\s|$)/.exec(marker.className || "");
        if (match) {
            const index = Number(match[1]);
            if (cars[index]) return cars[index];
        }
        const parent = marker.parentElement;
        if (parent) {
            const index = Array.prototype.indexOf.call(parent.children, marker);
            if (index >= 0 && cars[index]) return cars[index];
        }
        return null;
    }

    function carFromNode(node) {
        let current = node;
        for (let depth = 0; current && depth < 7; depth += 1, current = current.parentElement) {
            let messages = null;
            try {
                messages = current.messages || null;
            } catch (error) {
                messages = null;
            }
            if (!messages) continue;
            if (messages.CarOnFreeRoam) return messages.CarOnFreeRoam;
            try {
                for (const key of Object.keys(messages)) {
                    if (key.toLowerCase().includes("caronfreeroam")) return messages[key];
                }
            } catch (error) {
                /* ignore */
            }
        }
        return null;
    }

    document.addEventListener("click", (event) => {
        const target = event && event.target;
        if (!target || !target.closest) return;
        if (target.closest("#" + POPUP_ID)) return;
        if (target.closest(".acevo-admin-btn") || target.closest(".acevo-admin-menu")) {
            closePopup();
            return;
        }
        const marker = target.closest("#driverMarkers .drivermarker");
        if (marker) {
            const car = carForMarker(marker);
            if (car && !car.is_player) {
                if (event.preventDefault) event.preventDefault();
                if (event.stopPropagation) event.stopPropagation();
                openPlayerPopup(car, marker);
                return;
            }
            closePopup();
            return;
        }
        const row = target.closest("#panelPlayers .player .poi-item-header");
        if (row) {
            const playerRow = row.closest(".player") || row;
            const car = carFromNode(playerRow);
            if (car && !car.is_player) {
                openPlayerPopup(car, row);
                return;
            }
        }
        closePopup();
    }, true);

    document.addEventListener("keydown", (event) => {
        if (event && event.key === "Escape") closePopup();
    }, true);

    window.setInterval(() => {
        if (popup && !document.querySelector("#panelPlayers")) closePopup();
    }, 500);
})();
