/* AC Evo Community Patches: teleport and navigate to players from the free-roam map. */
(() => {
    "use strict";

    const COORD_SENTINEL = 0xACE1;
    const COORD_SCALE = 2; // encoded units per metre (0.5 m precision)
    const COORD_MIN_UNITS = -131072;
    const COORD_MAX_UNITS = 131071;
    const TELEPORT_OFFSET_M = 8;
    const ROAD_SNAP_MAX_DISTANCE_M = 150;
    const ROAD_NETWORK_TIMEOUT_MS = 900;
    const ROAD_RETRY_DELAY_MS = 30000;
    const POPUP_ID = "acevo-player-popup";
    const UI_FONT = "rajdhani,sans-serif";

    let popup = null;
    let popupToken = 0;
    let openTarget = null;
    let roadNetworkCache = null;
    let roadNetworkPromise = null;
    let roadNetworkRetryAfter = 0;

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

    function triggerUICommand(command, payload) {
        const engine = window.engine;
        if (!engine || typeof engine.trigger !== "function") {
            log("engine unavailable");
            return false;
        }
        const data = Object.assign({}, payload || {});
        data.__Type = command;
        try {
            engine.trigger("OnUICommand", command, data);
            return true;
        } catch (error) {
            log("command failed", command, error);
            return false;
        }
    }

    function sendCommand(name, payload) {
        return triggerUICommand("FreeRoamRequest" + name, payload);
    }

    function resumeGameMode() {
        // The map pauses the game mode when it opens; teleport closes the map
        // through the game's loading-page event, so resume it explicitly like
        // the normal map close and Reset Car paths do.
        triggerUICommand("GameModeRequestResume");
    }

    function fixed64Value(value) {
        try {
            const state = window.ModelUIFreeRoamState;
            const poi = state && Array.isArray(state.poi) && state.poi[0];
            if (poi && poi.guid !== undefined && poi.guid !== null) {
                if (typeof poi.guid === "number") return Number(value);
                if (typeof poi.guid === "bigint") return BigInt(Math.round(value));
                if (typeof poi.guid === "string") return String(Math.round(value));
            }
        } catch (error) {
            /* use the string form */
        }
        return String(Math.round(value));
    }

    function normalize(value) {
        return String(value === undefined || value === null ? "" : value)
            .trim()
            .toLowerCase()
            .replace(/\s+/g, " ");
    }

    function toArray(value) {
        if (!value) return [];
        if (Array.isArray(value)) return value;
        const out = [];
        const length = Number(value.length) || 0;
        for (let i = 0; i < length; i += 1) {
            out.push(value[i]);
        }
        return out;
    }

    function collectCars() {
        const carsModel = window.ModelUIFreeRoamCars;
        if (carsModel && carsModel.positions != null) {
            const positions = toArray(carsModel.positions);
            const details = toArray(carsModel.details);
            if (positions.length || details.length) {
                const count = Math.max(positions.length, details.length);
                const out = [];
                for (let index = 0; index < count; index += 1) {
                    out.push({
                        index: index,
                        pos: positions[index] || null,
                        detail: details[index] || positions[index] || null,
                    });
                }
                return out;
            }
        }
        const state = window.ModelUIFreeRoamState;
        if (state && state.cars_on_freeroam != null) {
            const cars = toArray(state.cars_on_freeroam);
            return cars.map((car, index) => ({index: index, pos: car, detail: car}));
        }
        return [];
    }

    function hasPosition(pos) {
        if (!pos) return false;
        const x = Number(pos.coord_x);
        const z = Number(pos.coord_y);
        return Number.isFinite(x) && Number.isFinite(z) && (x !== 0 || z !== 0);
    }

    function isPlayerEntry(entry) {
        if (!entry) return false;
        return !!((entry.pos && entry.pos.is_player) || (entry.detail && entry.detail.is_player));
    }

    function detailIdentity(detail) {
        if (!detail) return null;
        return {
            car_number: detail.car_number,
            player_name: detail.player_name,
            car_guid: detail.car_guid,
            car_name: detail.car_name,
        };
    }

    function identityScore(detail, identity) {
        if (!detail || !identity) return -1;
        let matched = 0;
        for (const key of ["car_number", "player_name", "car_guid", "car_name"]) {
            const wanted = identity[key];
            if (wanted === undefined || wanted === null || String(wanted).trim() === "") continue;
            const actual = detail[key];
            if (actual === undefined || actual === null) continue;
            if (normalize(actual) !== normalize(wanted)) return -1;
            matched += 1;
        }
        return matched;
    }

    function findEntry(identity, hintIndex) {
        const entries = collectCars();
        let best = null;
        let bestScore = -1;
        for (const entry of entries) {
            const score = identityScore(entry.detail, identity);
            if (score < 0) continue;
            if (score > bestScore || (score === bestScore && entry.index === hintIndex)) {
                best = entry;
                bestScore = score;
            }
        }
        if (best && bestScore > 0) return best;
        if (hintIndex !== undefined && entries[hintIndex]) return entries[hintIndex];
        return null;
    }

    function currentTargetEntry() {
        if (!openTarget) return null;
        const entry = findEntry(openTarget.identity, openTarget.hintIndex);
        return entry && hasPosition(entry.pos) ? entry : null;
    }

    function packCoordinates(x, z) {
        const unitsX = Math.round(x * COORD_SCALE);
        const unitsZ = Math.round(z * COORD_SCALE);
        if (!Number.isFinite(unitsX) || !Number.isFinite(unitsZ)) return null;
        if (unitsX < COORD_MIN_UNITS || unitsX > COORD_MAX_UNITS) return null;
        if (unitsZ < COORD_MIN_UNITS || unitsZ > COORD_MAX_UNITS) return null;
        const encodedX = unitsX < 0 ? unitsX + 0x40000 : unitsX;
        const encodedZ = unitsZ < 0 ? unitsZ + 0x40000 : unitsZ;
        // 16-bit sentinel + two signed 18-bit coordinates: 52 bits, exact as a JS number
        return COORD_SENTINEL * 0x1000000000 + encodedX * 0x40000 + encodedZ;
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

    function refreshPopupTarget() {
        if (!popup) return false;
        const entry = currentTargetEntry();
        if (entry) {
            setPopupStatus("");
            setActionsEnabled(true);
            return true;
        }
        setPopupStatus(translate("lblPlayerNotFound", "Player not found"));
        setActionsEnabled(false);
        return false;
    }

    function closePopup() {
        popupToken += 1;
        if (popup && popup.parentNode) popup.parentNode.removeChild(popup);
        popup = null;
        openTarget = null;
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

    function headingOffset(x, z, angle) {
        const radians = Number(angle) * Math.PI / 180;
        if (!Number.isFinite(radians)) return {x: x, z: z + TELEPORT_OFFSET_M};
        // Map markers are drawn with CSS rotate(car_angle); the arrow points up (-y).
        return {
            x: x - Math.sin(radians) * TELEPORT_OFFSET_M,
            z: z + Math.cos(radians) * TELEPORT_OFFSET_M,
        };
    }

    function normalizeRoads(response) {
        if (!response) return null;
        const roads = [];
        for (const road of toArray(response.roads)) {
            if (!road) continue;
            const points = [];
            for (const point of toArray(road.points)) {
                if (!point) continue;
                const x = Number(point.x);
                const z = Number(point.y);
                if (Number.isFinite(x) && Number.isFinite(z)) points.push({x: x, z: z});
            }
            if (points.length < 2) continue;
            const cumulative = [0];
            let total = 0;
            for (let index = 1; index < points.length; index += 1) {
                total += Math.hypot(points[index].x - points[index - 1].x, points[index].z - points[index - 1].z);
                cumulative.push(total);
            }
            if (total > 0.01) roads.push({points: points, cumulative: cumulative, total: total});
        }
        return roads.length ? roads : null;
    }

    function requestRoadNetwork() {
        if (roadNetworkCache) return Promise.resolve(roadNetworkCache);
        if (roadNetworkPromise) return roadNetworkPromise;
        if (Date.now() < roadNetworkRetryAfter) return Promise.resolve(null);
        const engine = window.engine;
        if (!engine || typeof engine.on !== "function" || typeof engine.trigger !== "function") {
            return Promise.resolve(null);
        }
        roadNetworkPromise = new Promise((resolve) => {
            let handler = null;
            let timeoutId = 0;
            let settled = false;
            const finish = (roads) => {
                if (settled) return;
                settled = true;
                if (timeoutId) window.clearTimeout(timeoutId);
                try {
                    if (handler && typeof handler.clear === "function") handler.clear();
                    else if (typeof engine.off === "function") engine.off("FreeRoamResponseRoadNetwork");
                } catch (error) {
                    /* listener cleanup is best effort */
                }
                roadNetworkPromise = null;
                if (roads) {
                    roadNetworkCache = roads;
                    roadNetworkRetryAfter = 0;
                } else {
                    roadNetworkRetryAfter = Date.now() + ROAD_RETRY_DELAY_MS;
                }
                resolve(roads);
            };
            timeoutId = window.setTimeout(() => finish(null), ROAD_NETWORK_TIMEOUT_MS);
            try {
                handler = engine.on("FreeRoamResponseRoadNetwork", (response) => {
                    const roads = normalizeRoads(response);
                    log("road network response", roads ? roads.length + " road(s)" : "unusable");
                    finish(roads);
                }, window);
                sendCommand("RoadNetwork", {request: true});
            } catch (error) {
                log("road network request failed", error);
                finish(null);
            }
        });
        return roadNetworkPromise;
    }

    function nearestRoadPoint(roads, x, z) {
        let best = null;
        for (const road of roads) {
            const points = road.points;
            for (let index = 0; index < points.length - 1; index += 1) {
                const a = points[index];
                const b = points[index + 1];
                const dx = b.x - a.x;
                const dz = b.z - a.z;
                const lengthSq = dx * dx + dz * dz;
                if (lengthSq <= 1e-6) continue;
                let t = ((x - a.x) * dx + (z - a.z) * dz) / lengthSq;
                t = Math.max(0, Math.min(1, t));
                const px = a.x + dx * t;
                const pz = a.z + dz * t;
                const distanceSq = (x - px) * (x - px) + (z - pz) * (z - pz);
                if (!best || distanceSq < best.distanceSq) {
                    const length = Math.sqrt(lengthSq);
                    best = {
                        distanceSq: distanceSq,
                        arc: road.cumulative[index] + length * t,
                        tx: dx / length,
                        tz: dz / length,
                        road: road,
                    };
                }
            }
        }
        return best;
    }

    function roadPointAt(road, arc) {
        const points = road.points;
        if (arc <= 0) return {x: points[0].x, z: points[0].z};
        if (arc >= road.total) return {x: points[points.length - 1].x, z: points[points.length - 1].z};
        let low = 0;
        let high = road.cumulative.length - 1;
        while (low + 1 < high) {
            const middle = (low + high) >> 1;
            if (road.cumulative[middle] <= arc) low = middle;
            else high = middle;
        }
        const a = points[low];
        const b = points[low + 1];
        const span = road.cumulative[low + 1] - road.cumulative[low];
        const t = span > 0 ? (arc - road.cumulative[low]) / span : 0;
        return {x: a.x + (b.x - a.x) * t, z: a.z + (b.z - a.z) * t};
    }

    function roadSnapPosition(roads, x, z, angle) {
        if (!roads || !roads.length) return null;
        const nearest = nearestRoadPoint(roads, x, z);
        if (!nearest || nearest.distanceSq > ROAD_SNAP_MAX_DISTANCE_M * ROAD_SNAP_MAX_DISTANCE_M) return null;
        let arc = nearest.arc - TELEPORT_OFFSET_M;
        const radians = Number(angle) * Math.PI / 180;
        if (Number.isFinite(radians)) {
            const forwardX = Math.sin(radians);
            const forwardZ = -Math.cos(radians);
            if (forwardX * nearest.tx + forwardZ * nearest.tz < 0) arc = nearest.arc + TELEPORT_OFFSET_M;
        }
        let point = roadPointAt(nearest.road, arc);
        if (Math.hypot(point.x - x, point.z - z) < TELEPORT_OFFSET_M * 0.5) {
            const other = roadPointAt(nearest.road, nearest.arc * 2 - arc);
            if (Math.hypot(other.x - x, other.z - z) > Math.hypot(point.x - x, point.z - z)) point = other;
        }
        return point;
    }

    function sendTargetCommand(label, mode) {
        const entry = currentTargetEntry();
        if (!entry) {
            refreshPopupTarget();
            return;
        }
        const teleport = mode === "teleport";
        const capturedX = Number(entry.pos.coord_x);
        const capturedZ = Number(entry.pos.coord_y);
        if (!Number.isFinite(capturedX) || !Number.isFinite(capturedZ)) {
            refreshPopupTarget();
            return;
        }
        const send = (x, z, placement) => {
            const packed = packCoordinates(x, z);
            if (packed === null) {
                refreshPopupTarget();
                return;
            }
            closePopup();
            sendCommand("NavigateTo", {
                dest_type: "FreeRoamNavigationDest_TO_POI",
                type: teleport ? "FreeRoamNavigationType_SHORT" : "FreeRoamNavigationType_FAST",
                poi_id: fixed64Value(packed),
            });
            if (teleport) resumeGameMode();
            log(teleport ? "teleport request" : "navigate request", label, x, z, packed, placement);
        };
        if (!teleport) {
            send(capturedX, capturedZ, "direct");
            return;
        }
        setPopupStatus(translate("lblLoading", "Loading..."));
        setActionsEnabled(false);
        requestRoadNetwork().then((roads) => {
            const current = currentTargetEntry() || entry;
            let x = Number(current.pos.coord_x);
            let z = Number(current.pos.coord_y);
            if (!Number.isFinite(x) || !Number.isFinite(z)) {
                x = capturedX;
                z = capturedZ;
            }
            const angle = current.pos.car_angle;
            const snapped = roads ? roadSnapPosition(roads, x, z, angle) : null;
            if (snapped) {
                send(snapped.x, snapped.z, "road");
            } else {
                const offset = headingOffset(x, z, angle);
                send(offset.x, offset.z, "heading");
            }
        });
    }

    function openPlayerPopup(entry, anchor) {
        if (!entry || !entry.detail || isPlayerEntry(entry)) {
            closePopup();
            return;
        }
        closePopup();
        if (!document.getElementById("panelPlayers")) return;
        const token = popupToken;
        const detail = entry.detail;
        openTarget = {
            identity: detailIdentity(detail),
            hintIndex: entry.index,
        };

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
        const label = String(detail.player_name || "").trim();
        const number = detail.car_number !== undefined && detail.car_number !== null && String(detail.car_number).trim()
            ? " #" + String(detail.car_number).trim()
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
            sendTargetCommand(label, "teleport");
        });
        const navigate = makeButton(translate("btnNavigate", "Navigate"), () => {
            sendTargetCommand(label, "navigate");
        });
        controls.appendChild(teleport);
        controls.appendChild(navigate);
        panel.appendChild(controls);

        panel.addEventListener("click", (event) => {
            if (event && event.stopPropagation) event.stopPropagation();
        });

        document.body.appendChild(panel);
        popup = panel;
        setActionsEnabled(false);
        placePopup(anchor);
        requestRoadNetwork();
        window.setTimeout(() => {
            if (popup === panel) placePopup(anchor);
        }, 60);

        if (token === popupToken) refreshPopupTarget();
    }

    function carForMarker(marker) {
        const entries = collectCars();
        const match = /(?:^|\s)driver-(\d+)(?:\s|$)/.exec(marker.className || "");
        if (match) {
            const index = Number(match[1]);
            if (entries[index]) return entries[index];
        }
        const parent = marker.parentElement;
        if (parent) {
            const index = Array.prototype.indexOf.call(parent.children, marker);
            if (index >= 0 && entries[index]) return entries[index];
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
            const entry = carForMarker(marker);
            if (entry && !isPlayerEntry(entry)) {
                if (event.preventDefault) event.preventDefault();
                if (event.stopPropagation) event.stopPropagation();
                openPlayerPopup(entry, marker);
                return;
            }
            closePopup();
            return;
        }
        const row = target.closest("#panelPlayers .player .poi-item-header");
        if (row) {
            const playerRow = row.closest(".player") || row;
            const detail = carFromNode(playerRow);
            if (detail && !detail.is_player) {
                const entry = findEntry(detailIdentity(detail));
                openPlayerPopup(
                    entry || {index: undefined, pos: null, detail: detail},
                    row
                );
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
        else if (popup) refreshPopupTarget();
    }, 500);
})();
