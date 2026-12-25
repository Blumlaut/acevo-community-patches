/*
 * AC Evo Community Patches: Photo Mode Pro.
 *
 * The stock free-camera panel (ks-freecam in components.js) drives a
 * FreeCameraSettings protobuf through FreeCameraRequestSetOptions: every
 * slider change writes one field on the shared FreeCamera model and sends
 * the whole object back to the engine.
 *
 * This module hides the stock slider rows and rebuilds the panel around a
 * photographer's workflow, in five tabs:
 *
 *   LENS   focal length (drives the engine FOV, the engine's only lens
 *          parameter), f-number aperture, bokeh, manual/AF focus with a
 *          logarithmic distance slider, hyperfocal/DoF guide
 *   IMAGE  exposure compensation, gamma, sharpening
 *   COLOR  saturation, white balance (warmth), tint
 *   FX     vignette, vignette radius, chromatic aberration, fisheye, veil
 *   CAM    camera mode (Free / Look At / Follow / Orbit) and roll
 *
 * All values use the same FreeCameraSettings fields as the stock controls
 * and travel the same command path, so the engine handles them exactly like
 * the built-in controls. Poll responses are never written back to the
 * engine; engine-side changes are ingested for display only.
 */
(() => {
    "use strict";

    // ---------------------------------------------------------------------
    // Constants and state
    // ---------------------------------------------------------------------

    // Full 1/3-stop ladder, the sequence real lens rings use: one notch per
    // third of a stop, f/1.2 to f/22.
    const STOPS = [
        1.2, 1.4, 1.6, 1.8, 2, 2.2, 2.5, 2.8, 3.2, 3.5, 4, 4.5, 5, 5.6,
        6.3, 7.1, 8, 9, 10, 11, 13, 14, 16, 18, 20, 22,
    ];
    const FOCUS_MIN = 0.3;          // metres
    const FOCUS_MAX = 1000;         // metres
    const FOCAL_MIN = 7;            // mm — the stock FOV slider's 120° end
    const FOCAL_MAX = 274;          // mm — the stock FOV slider's 5° end
    const FOV_MIN = 5;              // stock FOV slider range
    const FOV_MAX = 120;
    const GUIDE_MIN = 0.25;         // metres shown on the focus scale
    const GUIDE_MAX = 1000;         // metres shown on the focus scale
    const SENSOR_HEIGHT_MM = 24;    // full-frame 36x24 mm, FOV is vertical
    const COC_MM = 0.03;            // standard full-frame circle of confusion
    const MAX_APERTURE_MM = 64;     // keep engine values in a sane range
    const INF_FALLOFF_M = 250;      // falloff used when far limit is infinity
    const POLL_MS = 500;

    const TABS = ["lens", "image", "color", "fx", "cam"];
    const CAMERA_MODES = ["Free", "Look At", "Follow", "Orbit"];
    const VEIL_MODES = ["Soft", "Natural", "Cinematic"];
    const ROLL_DISABLED_MODES = [1, 3];   // stock CSS disables roll in these

    function loadTab() {
        const saved = loadString("acevoPhotoTab", "lens");
        return TABS.includes(saved) ? saved : "lens";
    }

    const state = {
        primed: false,
        userTouched: false,
        dofEnabled: false,
        tab: loadTab(),
        showOverlay: loadBool("acevoPhotoOverlay", true),
        interacting: false,
        lastFov: null,
        // lens and focus
        focalMm: null,
        fNumber: 2.8,
        focusMode: 0,
        focusDistance: 5,
        autoDistance: 0,
        bokeh: 1,
        // engine-mirrored groups
        camera: {mode: 0, rollDeg: 0},
        image: {exposure: 0, gamma: 0, sharpening: 0},
        color: {saturation: 0, temperature: 0, tint: 0},
        fx: {vignette: 0, radius: 0, chromatic: 0, fisheye: 0, veil: 0},
    };

    // Continuous sliders shared by the generic binder: drag, -/+ buttons and
    // wheel nudge all funnel through read/write/clamp here.
    const SLIDERS = [
        {
            bar: "bokeh", min: 0.05, max: 1, fine: 0.05, coarse: 0.2, round: 0.01,
            target: "bokeh",
            read: () => state.bokeh,
            write: (value) => { state.bokeh = value; writeDofToEngine(); },
            format: (value) => Math.round(value * 100) + "%",
        },
        {
            bar: "exposure", min: -2.5, max: 2.5, bipolar: true,
            fine: 0.05, coarse: 0.25, round: 0.01,
            target: "image",
            read: () => state.image.exposure,
            write: (value) => { state.image.exposure = value; applyImage(); },
            format: (value) => signed(value.toFixed(2)),
        },
        {
            bar: "gamma", min: -0.6, max: 0.6, bipolar: true,
            fine: 0.02, coarse: 0.1, round: 0.01,
            target: "image",
            read: () => state.image.gamma,
            write: (value) => { state.image.gamma = value; applyImage(); },
            format: (value) => value.toFixed(2),
        },
        {
            bar: "sharpening", min: 0, max: 1,
            fine: 0.05, coarse: 0.2, round: 0.01,
            target: "image",
            read: () => state.image.sharpening,
            write: (value) => { state.image.sharpening = value; applyImage(); },
            format: (value) => Math.round(value * 100) + "%",
        },
        {
            bar: "saturation", min: -1.2, max: 0.5, bipolar: true,
            fine: 0.05, coarse: 0.2, round: 0.01,
            target: "color",
            read: () => state.color.saturation,
            write: (value) => { state.color.saturation = value; applyColor(); },
            format: (value) => signed(value.toFixed(2)),
        },
        {
            bar: "temperature", min: -100, max: 100,
            fine: 1, coarse: 10, round: 1,
            target: "color",
            read: () => state.color.temperature,
            write: (value) => { state.color.temperature = value; applyColor(); },
            format: (value) => String(Math.round(value)),
        },
        {
            bar: "tint", min: -100, max: 100,
            fine: 1, coarse: 10, round: 1,
            target: "color",
            read: () => state.color.tint,
            write: (value) => { state.color.tint = value; applyColor(); },
            format: (value) => String(Math.round(value)),
        },
        {
            bar: "vignette", min: 0, max: 1,
            fine: 0.05, coarse: 0.2, round: 0.01,
            target: "fx",
            read: () => state.fx.vignette,
            write: (value) => { state.fx.vignette = value; applyFx(); },
            format: (value) => Math.round(value * 100) + "%",
        },
        {
            bar: "vignette-radius", min: 0, max: 1,
            fine: 0.05, coarse: 0.2, round: 0.01,
            target: "fx",
            read: () => state.fx.radius,
            write: (value) => { state.fx.radius = value; applyFx(); },
            format: (value) => Math.round(value * 100) + "%",
        },
        {
            bar: "chromatic", min: 0, max: 1,
            fine: 0.05, coarse: 0.2, round: 0.01,
            target: "fx",
            read: () => state.fx.chromatic,
            write: (value) => { state.fx.chromatic = value; applyFx(); },
            format: (value) => Math.round(value * 100) + "%",
        },
        {
            bar: "fisheye", min: 0, max: 1,
            fine: 0.05, coarse: 0.2, round: 0.01,
            target: "fx",
            read: () => state.fx.fisheye,
            write: (value) => { state.fx.fisheye = value; applyFx(); },
            format: (value) => Math.round(value * 100) + "%",
        },
        {
            bar: "roll", min: -90, max: 90,
            fine: 0.5, coarse: 5, round: 0.1,
            target: "roll",
            read: () => state.camera.rollDeg,
            write: (value) => {
                if (rollDisabled()) return;
                state.camera.rollDeg = value;
                applyRoll();
            },
            format: (value) => value.toFixed(1) + "°",
        },
    ];

    let root = null;            // our controls inside .freecam-controls
    let overlay = null;         // optional centre-screen focus guide
    let refs = null;
    let focalInput = null;      // type-in focal length field, created on demand
    let drag = null;            // active slider drag: {bar, apply, finish}
    let sendTimer = null;
    let pollTimer = null;
    let pollBusy = false;
    let optionsListener = null;

    // ---------------------------------------------------------------------
    // Small utilities
    // ---------------------------------------------------------------------

    function clamp(value, min, max) {
        return Math.min(max, Math.max(min, value));
    }

    function lerp(a, b, t) {
        return a + (b - a) * t;
    }

    function signed(text) {
        return text.startsWith("-") ? text : "+" + text;
    }

    function loadBool(key, fallback) {
        try {
            const value = localStorage.getItem(key);
            if (value === "0") return false;
            if (value === "1") return true;
        } catch (error) {
            /* localStorage is optional */
        }
        return fallback;
    }

    function saveBool(key, value) {
        try {
            localStorage.setItem(key, value ? "1" : "0");
        } catch (error) {
            /* localStorage is optional */
        }
    }

    function loadString(key, fallback) {
        try {
            const value = localStorage.getItem(key);
            if (value) return value;
        } catch (error) {
            /* localStorage is optional */
        }
        return fallback;
    }

    function saveString(key, value) {
        try {
            localStorage.setItem(key, value);
        } catch (error) {
            /* localStorage is optional */
        }
    }

    function log(...args) {
        try {
            console.log("[ACEVO-PHOTO]", ...args);
        } catch (error) {
            /* logging is optional */
        }
    }

    function rollDisabled() {
        return ROLL_DISABLED_MODES.includes(state.camera.mode);
    }

    // ---------------------------------------------------------------------
    // Lens math
    // ---------------------------------------------------------------------

    function focalFromFov(fovDeg) {
        const safeFov = clamp(isFinite(fovDeg) ? fovDeg : 50, 1, 179);
        return (SENSOR_HEIGHT_MM / 2) / Math.tan(safeFov * Math.PI / 360);
    }

    function focalLengthMm() {
        const fc = window.FreeCamera;
        const fov = fc ? Number(fc.fov) : 50;
        return focalFromFov(fov);
    }

    function fovFromFocal(focalMm) {
        const safe = clamp(isFinite(focalMm) ? focalMm : 50, FOCAL_MIN, FOCAL_MAX);
        const fov = (2 * Math.atan(SENSOR_HEIGHT_MM / 2 / safe)) * 180 / Math.PI;
        return clamp(fov, FOV_MIN, FOV_MAX);
    }

    function currentFocalMm() {
        if (isFinite(state.focalMm) && state.focalMm > 0) return state.focalMm;
        return focalLengthMm();
    }

    function activeFocusDistance() {
        if (state.focusMode === 1 && state.autoDistance > 0.05) {
            return state.autoDistance;
        }
        return clamp(state.focusDistance, FOCUS_MIN, FOCUS_MAX);
    }

    function lensMath(fNumber, focusDistance) {
        const focalMm = focalLengthMm();
        const focalM = focalMm / 1000;
        const n = Math.max(0.5, fNumber);
        const hyperfocal = (focalMm * focalMm / (n * COC_MM) + focalMm) / 1000;
        const focus = Math.max(0.05, focusDistance);
        const nearDenominator = hyperfocal + focus - 2 * focalM;
        let near = nearDenominator > 0
            ? focus * (hyperfocal - focalM) / nearDenominator
            : focus * 0.5;
        near = Math.max(0.01, near);
        let far;
        if (focus >= hyperfocal - focalM) {
            far = Infinity;
        } else {
            far = focus * (hyperfocal - focalM) / (hyperfocal - focus);
            far = Math.max(near, far);
        }
        return {focalMm, hyperfocal, near, far};
    }

    function logFraction(value, min, max) {
        const lo = Math.log(min);
        const hi = Math.log(max);
        return clamp((Math.log(clamp(value, min, max)) - lo) / (hi - lo), 0, 1);
    }

    function logValue(fraction, min, max) {
        const lo = Math.log(min);
        const hi = Math.log(max);
        return Math.exp(lerp(lo, hi, clamp(fraction, 0, 1)));
    }

    function roundFocus(value) {
        const v = clamp(value, FOCUS_MIN, FOCUS_MAX);
        if (v < 1) return Math.round(v * 100) / 100;
        if (v < 10) return Math.round(v * 10) / 10;
        if (v < 100) return Math.round(v * 2) / 2;
        return Math.round(v);
    }

    function formatDistance(value) {
        if (!isFinite(value)) return "Inf";
        if (value < 1) return value.toFixed(2) + " m";
        if (value < 10) return value.toFixed(1) + " m";
        if (value < 100) return value.toFixed(1) + " m";
        return Math.round(value) + " m";
    }

    function formatFNumber(value) {
        if (!isFinite(value) || value <= 0) return "--";
        for (const stop of STOPS) {
            if (Math.abs(value - stop) < 0.015) return String(stop);
        }
        return value.toFixed(1);
    }

    function nearestStopIndex(value) {
        let best = 0;
        let bestDelta = Infinity;
        STOPS.forEach((stop, index) => {
            const delta = Math.abs(stop - value);
            if (delta < bestDelta) {
                bestDelta = delta;
                best = index;
            }
        });
        return best;
    }

    // ---------------------------------------------------------------------
    // Engine bridge
    //
    // Send the live FreeCamera model itself, exactly like the stock panel.
    // Do not clone it and do not call engine.updateWholeModel here: that can
    // overwrite fields changed by the game's built-in sliders.
    // ---------------------------------------------------------------------

    function ensureOptionsListener() {
        if (optionsListener || typeof engine === "undefined" || !engine.on) return;
        optionsListener = engine.on("FreeCameraResponseOptions", (data) => {
            pollBusy = false;
            if (!data || !data.free_camera_settings) return;
            ingestSettings(data.free_camera_settings);
        });
    }

    function sendOptionsRequest() {
        if (pollBusy || !window.ksUI || !window.ksUI.triggerUICommand) return;
        pollBusy = true;
        window.ksUI.triggerUICommand("FreeCameraRequestOptions", {}, true);
        setTimeout(() => { pollBusy = false; }, 1500);
    }

    function sendSetOptions() {
        const fc = window.FreeCamera;
        if (!fc || !window.ksUI || !window.ksUI.triggerUICommand) return;
        window.ksUI.triggerUICommand("FreeCameraRequestSetOptions", {
            free_camera_settings: fc,
        }, true);
    }

    function scheduleSend() {
        if (sendTimer) return;
        sendTimer = setTimeout(() => {
            sendTimer = null;
            sendSetOptions();
        }, 50);
    }

    // Focal length is the engine's only lens parameter: write the matching
    // FOV — the same field and send path the stock slider uses — and let the
    // DOF math pick the new focal length up from it.
    function applyFocal(value) {
        state.focalMm = clamp(Math.round(value), FOCAL_MIN, FOCAL_MAX);
        const fc = window.FreeCamera;
        if (fc) {
            fc.fov = fovFromFocal(state.focalMm);
            state.lastFov = fc.fov;
        }
        writeDofToEngine();
    }

    function writeDofToEngine() {
        const fc = window.FreeCamera;
        if (!fc) return;

        const focusDistance = state.focusMode === 1 ? activeFocusDistance() : state.focusDistance;
        const lens = lensMath(state.fNumber, focusDistance);

        fc.dof_type = state.focusMode;
        fc.dof_focus_distance_fixed = state.focusDistance;

        if (state.dofEnabled) {
            fc.dof_aperture = clamp(lens.focalMm / Math.max(0.5, state.fNumber), 0.05, MAX_APERTURE_MM);
            fc.dof_foreground_blur = state.bokeh;
            fc.dof_background_blur = state.bokeh;
            fc.dof_foreground_distance = clamp(focusDistance - lens.near, 0.05, 250);
            fc.dof_background_distance = isFinite(lens.far)
                ? clamp(lens.far - focusDistance, 0.05, 250)
                : INF_FALLOFF_M;
        } else {
            fc.dof_aperture = 0;
            fc.dof_foreground_blur = 0;
            fc.dof_background_blur = 0;
            fc.dof_foreground_distance = 8;
            fc.dof_background_distance = 16;
        }

        scheduleSend();
    }

    function applyImage() {
        const fc = window.FreeCamera;
        if (!fc) return;
        if (typeof fc.exposure_compensation === "number") {
            fc.exposure_compensation = state.image.exposure;
        }
        if (fc.color_grading_master_gamma) {
            fc.color_grading_master_gamma.w = state.image.gamma;
        }
        if (typeof fc.sharpening_strength === "number") {
            fc.sharpening_strength = state.image.sharpening;
        }
        scheduleSend();
    }

    function applyColor() {
        const fc = window.FreeCamera;
        if (!fc) return;
        if (fc.color_grading_master_saturation) {
            fc.color_grading_master_saturation.w = state.color.saturation;
        }
        if (typeof fc.color_grading_white_balance_temperature === "number") {
            fc.color_grading_white_balance_temperature = state.color.temperature;
        }
        if (typeof fc.color_grading_white_balance_tint === "number") {
            fc.color_grading_white_balance_tint = state.color.tint;
        }
        scheduleSend();
    }

    function applyFx() {
        const fc = window.FreeCamera;
        if (!fc) return;
        fc.vignette_intensity = state.fx.vignette;
        fc.vignette_radius = state.fx.radius;
        fc.chromatic_aberration = state.fx.chromatic;
        fc.fisheye_strength = state.fx.fisheye;
        if (typeof fc.veil_type === "number") fc.veil_type = state.fx.veil;
        scheduleSend();
    }

    function applyRoll() {
        const fc = window.FreeCamera;
        if (!fc || typeof fc.roll_deg !== "number") return;
        fc.roll_deg = state.camera.rollDeg;
        scheduleSend();
    }

    function setCameraMode(mode) {
        if (!isFinite(mode) || mode < 0 || mode >= CAMERA_MODES.length) return;
        state.camera.mode = Math.round(mode);
        const fc = window.FreeCamera;
        if (fc) {
            fc.mode = state.camera.mode;
            // Mirror the stock panel's mode conversion: switching mode
            // re-syncs the engine roll angle from the roll slider value.
            if (typeof fc.roll_deg === "number") fc.roll_angle = fc.roll_deg;
            scheduleSend();
        }
        render();
    }

    function setVeil(veil) {
        state.fx.veil = clamp(Math.round(veil), 0, VEIL_MODES.length - 1);
        applyFx();
        render();
    }

    // ---------------------------------------------------------------------
    // Styles and DOM
    // ---------------------------------------------------------------------

    function injectStyles() {
        if (document.getElementById("acevo-photo-pro-style")) return;
        const style = document.createElement("style");
        style.id = "acevo-photo-pro-style";
        style.textContent = `
            .acevo-pm-hidden { display: none !important; }
            .acevo-pm-root {
                display: flex;
                flex-direction: column;
                margin-top: 0.5rem;
                /* Match the stock panel: fixed width so the body lines up with
                   the 26.5rem title bar, and the game font. */
                width: 25.5rem;
                font-family: rajdhani, sans-serif;
                font-size: 1rem;
                font-weight: 400;
                color: #fff;
                user-select: none;
            }
            .acevo-pm-root > * + * { margin-top: 0.15rem; }
            .acevo-pm-view { display: flex; flex-direction: column; }
            .acevo-pm-view > * + * { margin-top: 0.15rem; }
            .acevo-pm-view.collapsed { display: none; }
            .acevo-pm-head, .acevo-pm-row, .acevo-pm-tabs {
                display: flex;
                align-items: center;
            }
            .acevo-pm-head {
                justify-content: space-between;
                min-height: 1.75rem;
            }
            .acevo-pm-head > * + *,
            .acevo-pm-row > * + *, .acevo-pm-tabs > * + * { margin-left: 0.35rem; }
            .acevo-pm-title {
                font-size: 1.125rem;
                font-weight: 400;
                color: #fff;
            }
            .acevo-pm-tabs { margin-top: 0.1rem; }
            .acevo-pm-tabs .acevo-pm-btn { flex: 1 1 0; }
            .acevo-pm-row {
                box-sizing: border-box;
                min-height: 2.35rem;
                padding: 0 0.5rem;
                background-color: #2F3132CC;
            }
            .acevo-pm-row:hover .acevo-pm-fill { background-color: #bd0000; }
            .acevo-pm-row:hover .acevo-pm-thumb { background-color: #bd0000; }
            .acevo-pm-btn {
                box-sizing: border-box;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                min-width: 0;
                height: 1.6rem;
                padding: 0 0.5rem;
                border: 1px solid transparent;
                border-radius: 0;
                background-color: #151717;
                color: #fff;
                font-family: rajdhani, sans-serif;
                font-size: 0.95rem;
                font-weight: 400;
                line-height: 1;
                cursor: pointer;
                pointer-events: auto;
                white-space: nowrap;
                flex-shrink: 0;
            }
            .acevo-pm-btn:hover, .acevo-pm-btn:focus { border-color: #bd0000; }
            .acevo-pm-btn.active {
                background-color: #ffffff;
                color: #000;
                font-weight: 600;
                border-color: #ffffff;
            }
            .acevo-pm-btn.small { height: 1.5rem; padding: 0 0.4rem; font-size: 0.9rem; }
            .acevo-pm-btn.push { margin-left: auto; }
            .acevo-pm-btn.wide { min-width: 3.4rem; }
            .acevo-pm-label {
                flex: 0 0 6.5rem;
                font-size: 1.125rem;
                font-weight: 400;
                color: #fff;
                white-space: nowrap;
            }
            /* Stock freecam rows put the value left-aligned right after the
               track, not at the panel edge. */
            .acevo-pm-value {
                flex: 0 0 5.5rem;
                margin-left: 0.5rem;
                font-size: 1.125rem;
                font-weight: 400;
                text-align: left;
                white-space: nowrap;
                color: #fff;
            }
            .acevo-pm-value.off { color: #adb8b8; }
            .acevo-pm-value.editable { cursor: text; }
            .acevo-pm-focal-input {
                box-sizing: border-box;
                width: 100%;
                height: 1.5rem;
                padding: 0 0.25rem;
                border: 0;
                background-color: #151717;
                color: #fff;
                font-family: rajdhani, sans-serif;
                font-size: 1rem;
                text-align: left;
            }
            .acevo-pm-row.dim { opacity: 0.45; }
            /* Tall transparent hit area; the 5px track is drawn inside it so
               dragging never depends on hitting the thin line exactly. */
            .acevo-pm-bar {
                position: relative;
                display: flex;
                align-items: center;
                flex: 1 1 auto;
                min-width: 2rem;
                height: 1.5rem;
                cursor: ew-resize;
                pointer-events: auto;
            }
            .acevo-pm-track {
                position: relative;
                width: 100%;
                height: 0.3125rem;
                background-color: rgba(0, 0, 0, 0.3);
            }
            .acevo-pm-fill {
                position: absolute;
                left: 0;
                top: 0;
                bottom: 0;
                width: 0%;
                background-color: #0085a7;
                pointer-events: none;
            }
            .acevo-pm-thumb {
                position: absolute;
                top: 50%;
                left: 0%;
                width: 1.25rem;
                height: 1.25rem;
                transform: translate(-50%, -50%);
                border-radius: 50%;
                background-color: #00ccff;
                z-index: 2;
                pointer-events: none;
            }
            .acevo-pm-guide {
                position: relative;
                flex: 1 1 auto;
                min-width: 3rem;
                height: 0.75rem;
                background-color: rgba(0, 0, 0, 0.35);
                overflow: hidden;
            }
            .acevo-pm-band {
                position: absolute;
                top: 0;
                bottom: 0;
                background-color: rgba(189, 0, 0, 0.55);
                pointer-events: none;
            }
            .acevo-pm-focus-line {
                position: absolute;
                top: 0;
                bottom: 0;
                width: 2px;
                margin-left: -1px;
                background-color: #fff;
                pointer-events: none;
            }
            .acevo-pm-hyper-line {
                position: absolute;
                top: 0;
                bottom: 0;
                width: 1px;
                margin-left: -0.5px;
                background-color: #ccc;
                pointer-events: none;
            }
            .acevo-pm-guide-readout {
                flex: 0 0 auto;
                display: flex;
                align-items: center;
                margin-left: 0.6rem;
                font-size: 0.8rem;
                color: #ccc;
                white-space: nowrap;
            }
            .acevo-pm-guide-readout > span + span { margin-left: 0.5rem; }
            .acevo-pm-guide-readout .hyper { color: #fff; }
            .acevo-pm-footer { margin-top: 0.1rem; background-color: transparent; padding-left: 0; padding-right: 0; }
            .acevo-pm-focus-overlay {
                position: fixed;
                left: 50%;
                top: 50%;
                width: 9rem;
                height: 9rem;
                margin-left: -4.5rem;
                margin-top: -4.5rem;
                pointer-events: none;
                z-index: 40;
                color: #fff;
                font-family: rajdhani, sans-serif;
                font-weight: 400;
                text-shadow: 0 1px 3px rgba(0,0,0,0.95);
                display: none;
            }
            .acevo-pm-focus-overlay.visible { display: block; }
            .acevo-pm-corner {
                position: absolute;
                width: 1.1rem;
                height: 1.1rem;
                border-color: #fff;
                border-style: solid;
                border-width: 0;
            }
            .acevo-pm-corner.tl { left: 0; top: 0; border-left-width: 2px; border-top-width: 2px; }
            .acevo-pm-corner.tr { right: 0; top: 0; border-right-width: 2px; border-top-width: 2px; }
            .acevo-pm-corner.bl { left: 0; bottom: 0; border-left-width: 2px; border-bottom-width: 2px; }
            .acevo-pm-corner.br { right: 0; bottom: 0; border-right-width: 2px; border-bottom-width: 2px; }
            .acevo-pm-overlay-center {
                position: absolute;
                left: 50%;
                top: 50%;
                width: 0.4rem;
                height: 0.4rem;
                margin-left: -0.2rem;
                margin-top: -0.2rem;
                border: 1px solid #fff;
                border-radius: 50%;
            }
            .acevo-pm-overlay-readout {
                position: absolute;
                left: 50%;
                top: 100%;
                transform: translate(-50%, 0.35rem);
                padding: 0.2rem 0.5rem;
                background-color: #1C1E1FCC;
                text-align: center;
                white-space: nowrap;
                font-size: 0.95rem;
                font-weight: 400;
            }
            .acevo-pm-overlay-readout .sub {
                display: block;
                margin-top: 0.12rem;
                font-size: 0.8rem;
                color: #ccc;
            }
        `;
        document.head.appendChild(style);
    }

    function sliderRowMarkup(cfg, label, title) {
        const titleAttr = title ? ` title="${title}"` : "";
        return `
            <div class="acevo-pm-row" data-role="${cfg.bar}-row">
                <div class="acevo-pm-label">${label}</div>
                <div class="acevo-pm-bar" data-role="${cfg.bar}-bar"${titleAttr}>
                    <div class="acevo-pm-track">
                        <div class="acevo-pm-fill" data-role="${cfg.bar}-fill"></div>
                        <div class="acevo-pm-thumb" data-role="${cfg.bar}-thumb"></div>
                    </div>
                </div>
                <div class="acevo-pm-value" data-role="${cfg.bar}-value">--</div>
            </div>
        `;
    }

    function panelMarkup() {
        const tabs = TABS.map((tab) => {
            const label = tab === "fx" ? "FX" : tab.toUpperCase();
            return `<div class="acevo-pm-btn small" data-role="tab-${tab}">${label}</div>`;
        }).join("");

        const rowsByBar = {};
        for (const cfg of SLIDERS) rowsByBar[cfg.bar] = sliderRowMarkup(cfg, SLIDER_LABELS[cfg.bar], SLIDER_TITLES[cfg.bar]);

        return `
            <div class="acevo-pm-head">
                <div class="acevo-pm-title">Photo Mode Pro</div>
                <div class="acevo-pm-btn small" data-role="overlay-toggle">Guide</div>
            </div>

            <div class="acevo-pm-tabs">${tabs}</div>

            <div class="acevo-pm-view" data-role="view-lens">
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Lens</div>
                    <div class="acevo-pm-btn small" data-role="focal-minus">-</div>
                    <div class="acevo-pm-bar" data-role="focal-bar" title="Focal length — wheel: 1 mm, Shift+wheel: 10 mm">
                        <div class="acevo-pm-track">
                            <div class="acevo-pm-fill" data-role="focal-fill"></div>
                            <div class="acevo-pm-thumb" data-role="focal-thumb"></div>
                        </div>
                    </div>
                    <div class="acevo-pm-btn small" data-role="focal-plus">+</div>
                    <div class="acevo-pm-value editable" data-role="focal-value" title="Click to type a focal length">
                        <span data-role="focal-text">--</span>
                    </div>
                </div>

                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">DOF</div>
                    <div class="acevo-pm-btn small wide push" data-role="dof-toggle">Off</div>
                </div>

                <div class="acevo-pm-row" data-role="aperture-row">
                    <div class="acevo-pm-label">Aperture</div>
                    <div class="acevo-pm-bar" data-role="aperture-bar" title="Standard f-numbers — wheel cycles stops">
                        <div class="acevo-pm-track">
                            <div class="acevo-pm-fill" data-role="aperture-fill"></div>
                            <div class="acevo-pm-thumb" data-role="aperture-thumb"></div>
                        </div>
                    </div>
                    <div class="acevo-pm-value" data-role="aperture-value">f/2.8</div>
                </div>

                ${rowsByBar["bokeh"]}

                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Focus</div>
                    <div class="acevo-pm-btn small wide active" data-role="mode-mf">MF</div>
                    <div class="acevo-pm-btn small wide" data-role="mode-af">AF Car</div>
                </div>

                <div class="acevo-pm-row" data-role="focus-row">
                    <div class="acevo-pm-label">Distance</div>
                    <div class="acevo-pm-btn small" data-role="focus-minus">-</div>
                    <div class="acevo-pm-bar" data-role="focus-bar">
                        <div class="acevo-pm-track">
                            <div class="acevo-pm-fill" data-role="focus-fill"></div>
                            <div class="acevo-pm-thumb" data-role="focus-thumb"></div>
                        </div>
                    </div>
                    <div class="acevo-pm-btn small" data-role="focus-plus">+</div>
                    <div class="acevo-pm-value" data-role="focus-value">5.0 m</div>
                </div>

                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Guide</div>
                    <div class="acevo-pm-guide" data-role="focus-guide">
                        <div class="acevo-pm-band" data-role="dof-band"></div>
                        <div class="acevo-pm-hyper-line" data-role="hyper-line"></div>
                        <div class="acevo-pm-focus-line" data-role="focus-line"></div>
                    </div>
                    <div class="acevo-pm-guide-readout">
                        <span data-role="guide-near">Near --</span>
                        <span data-role="guide-far">Far --</span>
                        <span class="hyper" data-role="guide-hyper">Hyper --</span>
                    </div>
                </div>

                <div class="acevo-pm-row acevo-pm-footer">
                    <div class="acevo-pm-btn small" data-role="hyperfocus">Hyperfocal</div>
                    <div class="acevo-pm-btn small" data-role="set-infinity">Inf</div>
                    <div class="acevo-pm-value" data-role="lens-value" style="flex:1 1 auto;font-weight:400;font-size:0.8rem;color:#ccc"></div>
                </div>
            </div>

            <div class="acevo-pm-view collapsed" data-role="view-image">
                ${rowsByBar["exposure"]}
                ${rowsByBar["gamma"]}
                ${rowsByBar["sharpening"]}
            </div>

            <div class="acevo-pm-view collapsed" data-role="view-color">
                ${rowsByBar["saturation"]}
                ${rowsByBar["temperature"]}
                ${rowsByBar["tint"]}
            </div>

            <div class="acevo-pm-view collapsed" data-role="view-fx">
                ${rowsByBar["vignette"]}
                ${rowsByBar["vignette-radius"]}
                ${rowsByBar["chromatic"]}
                ${rowsByBar["fisheye"]}
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Veil</div>
                    ${VEIL_MODES.map((name, index) => `
                        <div class="acevo-pm-btn small" data-role="veil-${index}">${name}</div>
                    `).join("")}
                </div>
                <div class="acevo-pm-row acevo-pm-footer">
                    <div class="acevo-pm-btn small" data-role="reset-fx">Reset FX</div>
                </div>
            </div>

            <div class="acevo-pm-view collapsed" data-role="view-cam">
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Mode</div>
                    ${CAMERA_MODES.map((name, index) => `
                        <div class="acevo-pm-btn small" data-role="cam-mode-${index}">${name}</div>
                    `).join("")}
                </div>
                ${rowsByBar["roll"]}
            </div>
        `;
    }

    const SLIDER_LABELS = {
        bokeh: "Bokeh",
        exposure: "Exposure",
        gamma: "Gamma",
        sharpening: "Sharpen",
        saturation: "Saturation",
        temperature: "Warmth",
        tint: "Tint",
        vignette: "Vignette",
        "vignette-radius": "Radius",
        chromatic: "Chromatic",
        fisheye: "Fisheye",
        roll: "Roll",
    };

    const SLIDER_TITLES = {
        bokeh: "Maximum foreground/background blur strength",
        exposure: "Override scene exposure",
        gamma: "Brightens or darkens midtones, blacks and whites unchanged",
        sharpening: "Whole-image sharpening filter",
        saturation: "Global saturation",
        temperature: "White balance: colder (negative) to warmer (positive)",
        tint: "Global tint: green (negative) to magenta (positive)",
        vignette: "Corner darkening intensity",
        "vignette-radius": "Vignette radius",
        chromatic: "Chromatic aberration",
        fisheye: "Fisheye distortion strength",
        roll: "Rolls the camera left (negative) or right (positive)",
    };

    function ensureOverlay() {
        if (!overlay) {
            overlay = document.createElement("div");
            overlay.className = "acevo-pm-focus-overlay";
            overlay.innerHTML = `
                <div class="acevo-pm-corner tl"></div>
                <div class="acevo-pm-corner tr"></div>
                <div class="acevo-pm-corner bl"></div>
                <div class="acevo-pm-corner br"></div>
                <div class="acevo-pm-overlay-center"></div>
                <div class="acevo-pm-overlay-readout">
                    <span data-role="overlay-main"></span>
                    <span class="sub" data-role="overlay-sub"></span>
                </div>
            `;
            document.body.appendChild(overlay);
        }
        refs = refs || {};
        refs.overlayMain = overlay.querySelector('[data-role="overlay-main"]');
        refs.overlaySub = overlay.querySelector('[data-role="overlay-sub"]');
        return overlay;
    }

    function collectRefs() {
        const map = {};
        const nodes = root.querySelectorAll("[data-role]");
        for (let i = 0; i < nodes.length; i += 1) {
            map[nodes[i].getAttribute("data-role")] = nodes[i];
        }
        refs = Object.assign(refs || {}, map);
    }

    function enhancePanel(panel) {
        const controls = panel.querySelector(".freecam-controls");
        if (!controls || controls.getAttribute("data-acevo-photo-pro") === "1") return;

        injectStyles();
        // Hide every stock slider row; this module replaces all of them.
        const oldRows = controls.querySelectorAll("ks-slider");
        for (let i = 0; i < oldRows.length; i += 1) {
            oldRows[i].classList.add("acevo-pm-hidden");
        }

        // The framework's spatial navigation focuses .focusable elements on
        // hover and auto-focuses the first navigable one. With the stock
        // sliders hidden, the fold chevron is the only candidate left in the
        // panel, and it would then swallow the arrow keys the free camera
        // needs. Clicking works without focus, so drop the class (and release
        // focus if something already gave it to the chevron).
        const fold = panel.querySelector("#btnFold");
        if (fold) {
            fold.classList.remove("focusable");
            if (document.activeElement === fold && fold.blur) fold.blur();
        }

        root = document.createElement("div");
        root.className = "acevo-pm-root";
        root.setAttribute("data-acevo-photo-pro", "1");
        root.innerHTML = panelMarkup();
        controls.appendChild(root);
        controls.setAttribute("data-acevo-photo-pro", "1");
        refs = {};
        collectRefs();
        ensureOverlay();
        bindControls();
        render();
        ensureOptionsListener();
        sendOptionsRequest();
        log("panel enhanced");
    }

    // ---------------------------------------------------------------------
    // Interaction
    // ---------------------------------------------------------------------

    function onDocumentMouseMove(event) {
        if (!drag || drag.stop) return;
        const rect = drag.bar.getBoundingClientRect();
        if (rect.width <= 0) return;
        const fraction = clamp((event.clientX - rect.left) / rect.width, 0, 1);
        drag.apply(fraction);
    }

    function onDocumentMouseUp() {
        if (!drag) return;
        const finish = drag.finish;
        drag = null;
        state.interacting = false;
        if (finish) finish();
        render();
    }

    function startDrag(bar, apply, finish, event) {
        if (event) {
            if (event.preventDefault) event.preventDefault();
            if (event.stopPropagation) event.stopPropagation();
        }
        // preventDefault on mousedown blocks the normal focus change, so an
        // open type-in field would otherwise linger focused and swallow the
        // game's keyboard controls. Commit it before starting any other drag.
        commitFocalInput();
        state.userTouched = true;
        drag = {bar, apply, finish};
        state.interacting = true;
        const rect = bar.getBoundingClientRect();
        if (rect.width > 0 && event) {
            const fraction = clamp((event.clientX - rect.left) / rect.width, 0, 1);
            apply(fraction);
        }
    }

    function bindSlider(barRole, apply, finish) {
        const bar = refs[barRole];
        if (!bar) return;
        bar.addEventListener("mousedown", (event) => startDrag(bar, apply, finish, event));
    }

    function bindButton(role, handler) {
        const node = refs[role];
        if (!node) return;
        node.addEventListener("mousedown", (event) => {
            if (event.stopPropagation) event.stopPropagation();
            commitFocalInput();
        });
        node.addEventListener("click", (event) => {
            if (event.stopPropagation) event.stopPropagation();
            if (event.preventDefault) event.preventDefault();
            state.userTouched = true;
            handler(event);
        });
    }

    function clampSlider(cfg, value) {
        let v = clamp(value, cfg.min, cfg.max);
        if (cfg.round) v = Math.round(v / cfg.round) * cfg.round;
        return Math.round(v * 10000) / 10000;
    }

    function bindAllSliders() {
        for (const cfg of SLIDERS) {
            bindSlider(cfg.bar + "-bar", (fraction) => {
                cfg.write(clampSlider(cfg, cfg.min + fraction * (cfg.max - cfg.min)));
                render();
            });
            bindWheelNudge(cfg);
        }
    }

    function bindWheelNudge(cfg) {
        const bar = refs[cfg.bar + "-bar"];
        if (!bar) return;
        bar.addEventListener("wheel", (event) => {
            if (event.preventDefault) event.preventDefault();
            if (event.stopPropagation) event.stopPropagation();
            commitFocalInput();
            const step = event.shiftKey ? cfg.coarse : cfg.fine;
            cfg.write(clampSlider(cfg, cfg.read() + (event.deltaY < 0 ? step : -step)));
            render();
        }, { passive: false });
    }

    function bindApertureWheel() {
        const bar = refs["aperture-bar"];
        if (!bar) return;
        bar.addEventListener("wheel", (event) => {
            if (event.preventDefault) event.preventDefault();
            if (event.stopPropagation) event.stopPropagation();
            commitFocalInput();
            // Scroll up opens up (lower f-number), scroll down stops down.
            const dir = event.deltaY < 0 ? 1 : -1;
            const index = clamp(nearestStopIndex(state.fNumber) - dir, 0, STOPS.length - 1);
            state.fNumber = STOPS[index];
            state.dofEnabled = true;
            writeDofToEngine();
            render();
        }, { passive: false });
    }

    function bindFocalWheel() {
        const bar = refs["focal-bar"];
        if (!bar) return;
        bar.addEventListener("wheel", (event) => {
            if (event.preventDefault) event.preventDefault();
            if (event.stopPropagation) event.stopPropagation();
            const step = event.shiftKey ? 10 : 1;
            commitFocalInput();
            applyFocal(currentFocalMm() + (event.deltaY < 0 ? step : -step));
            render();
        }, { passive: false });
    }

    function bindFocalEdit() {
        const cell = refs["focal-value"];
        if (!cell) return;
        cell.addEventListener("mousedown", (event) => {
            if (event.stopPropagation) event.stopPropagation();
        });
        cell.addEventListener("click", (event) => {
            if (event.stopPropagation) event.stopPropagation();
            if (event.preventDefault) event.preventDefault();
            startFocalEdit();
        });
    }

    function ensureFocalInput() {
        if (focalInput) return focalInput;
        focalInput = document.createElement("input");
        focalInput.type = "text";
        focalInput.inputMode = "numeric";
        focalInput.className = "acevo-pm-focal-input";
        focalInput.addEventListener("mousedown", (event) => {
            if (event.stopPropagation) event.stopPropagation();
        });
        focalInput.addEventListener("keydown", (event) => {
            if (event.stopPropagation) event.stopPropagation();
            if (event.key === "Enter") {
                if (event.preventDefault) event.preventDefault();
                commitFocalInput();
            } else if (event.key === "Escape") {
                if (event.preventDefault) event.preventDefault();
                cancelFocalInput();
            } else if (event.preventDefault) {
                // Keep typing from reaching the game's camera controls.
                event.preventDefault();
            }
        });
        focalInput.addEventListener("blur", () => commitFocalInput());
        return focalInput;
    }

    function startFocalEdit() {
        const cell = refs["focal-value"];
        if (!cell || cell.querySelector("input")) return;
        state.userTouched = true;
        const input = ensureFocalInput();
        input.value = String(Math.round(currentFocalMm()));
        if (refs["focal-text"]) refs["focal-text"].style.display = "none";
        cell.appendChild(input);
        input.focus();
        input.select();
    }

    function closeFocalEdit() {
        const cell = refs["focal-value"];
        if (!cell) return;
        const input = cell.querySelector("input");
        if (input) {
            input.remove();
            // Removing the field should hand keyboard focus back to the game;
            // make sure nothing inside the panel keeps it.
            const active = document.activeElement;
            if (active && root && root.contains(active) && active.blur) active.blur();
        }
        if (refs["focal-text"]) refs["focal-text"].style.display = "";
    }

    function commitFocalInput() {
        const cell = refs["focal-value"];
        const input = cell ? cell.querySelector("input") : null;
        if (!input) return;
        const value = parseInt(input.value, 10);
        closeFocalEdit();
        if (isFinite(value)) applyFocal(value);
        render();
    }

    function cancelFocalInput() {
        closeFocalEdit();
        render();
    }

    function nudgeFocus(factor) {
        state.focusMode = 0;
        state.focusDistance = roundFocus(clamp(state.focusDistance * factor, FOCUS_MIN, FOCUS_MAX));
        writeDofToEngine();
        render();
    }

    function bindControls() {
        bindButton("overlay-toggle", () => {
            state.showOverlay = !state.showOverlay;
            saveBool("acevoPhotoOverlay", state.showOverlay);
            render();
        });

        for (const tab of TABS) {
            bindButton("tab-" + tab, () => {
                state.tab = tab;
                saveString("acevoPhotoTab", tab);
                render();
            });
        }

        bindButton("dof-toggle", () => {
            state.dofEnabled = !state.dofEnabled;
            writeDofToEngine();
            render();
        });
        bindButton("mode-mf", () => {
            state.focusMode = 0;
            writeDofToEngine();
            render();
        });
        bindButton("mode-af", () => {
            state.focusMode = 1;
            writeDofToEngine();
            render();
            sendOptionsRequest();
        });
        bindButton("hyperfocus", () => {
            const lens = lensMath(state.fNumber, 5);
            state.focusMode = 0;
            state.dofEnabled = true;
            state.focusDistance = roundFocus(clamp(lens.hyperfocal, FOCUS_MIN, FOCUS_MAX));
            writeDofToEngine();
            render();
        });
        bindButton("set-infinity", () => {
            state.focusMode = 0;
            state.dofEnabled = true;
            state.focusDistance = 1000;
            writeDofToEngine();
            render();
        });
        bindButton("reset-fx", () => {
            state.fx.vignette = 0;
            state.fx.radius = 0;
            state.fx.chromatic = 0;
            state.fx.fisheye = 0;
            applyFx();
            render();
        });

        CAMERA_MODES.forEach((name, index) => {
            bindButton("cam-mode-" + index, () => setCameraMode(index));
        });
        VEIL_MODES.forEach((name, index) => {
            bindButton("veil-" + index, () => setVeil(index));
        });

        bindButton("focal-minus", () => {
            applyFocal(currentFocalMm() - 1);
            render();
        });
        bindButton("focal-plus", () => {
            applyFocal(currentFocalMm() + 1);
            render();
        });
        bindSlider("focal-bar", (fraction) => {
            applyFocal(logValue(fraction, FOCAL_MIN, FOCAL_MAX));
            render();
        });
        bindFocalWheel();
        bindFocalEdit();
        bindApertureWheel();

        bindSlider("aperture-bar", (fraction) => {
            const index = Math.round(fraction * (STOPS.length - 1));
            state.fNumber = STOPS[clamp(index, 0, STOPS.length - 1)];
            state.dofEnabled = true;
            writeDofToEngine();
            render();
        });

        bindSlider("focus-bar", (fraction) => {
            const value = logValue(fraction, FOCUS_MIN, FOCUS_MAX);
            state.focusMode = 0;
            state.focusDistance = roundFocus(value);
            writeDofToEngine();
            render();
        });
        bindButton("focus-minus", () => nudgeFocus(0.94));
        bindButton("focus-plus", () => nudgeFocus(1.06));

        bindAllSliders();
    }

    // ---------------------------------------------------------------------
    // Engine state ingestion (read-only after the user starts editing)
    // ---------------------------------------------------------------------

    function syncField(raw, min, max, assign) {
        const value = Number(raw);
        if (isFinite(value)) assign(clamp(value, min, max));
    }

    function syncGroupsFromSettings(settings) {
        syncField(settings.mode, 0, CAMERA_MODES.length - 1, (v) => { state.camera.mode = Math.round(v); });
        syncField(settings.roll_deg, -90, 90, (v) => { state.camera.rollDeg = v; });
        syncField(settings.exposure_compensation, -2.5, 2.5, (v) => { state.image.exposure = v; });
        const gamma = settings.color_grading_master_gamma
            ? Number(settings.color_grading_master_gamma.w) : NaN;
        syncField(gamma, -0.6, 0.6, (v) => { state.image.gamma = v; });
        syncField(settings.sharpening_strength, 0, 1, (v) => { state.image.sharpening = v; });
        const saturation = settings.color_grading_master_saturation
            ? Number(settings.color_grading_master_saturation.w) : NaN;
        syncField(saturation, -1.2, 0.5, (v) => { state.color.saturation = v; });
        syncField(settings.color_grading_white_balance_temperature, -100, 100, (v) => { state.color.temperature = v; });
        syncField(settings.color_grading_white_balance_tint, -100, 100, (v) => { state.color.tint = v; });
        syncField(settings.vignette_intensity, 0, 1, (v) => { state.fx.vignette = v; });
        syncField(settings.vignette_radius, 0, 1, (v) => { state.fx.radius = v; });
        syncField(settings.chromatic_aberration, 0, 1, (v) => { state.fx.chromatic = v; });
        syncField(settings.fisheye_strength, 0, 1, (v) => { state.fx.fisheye = v; });
        syncField(settings.veil_type, 0, VEIL_MODES.length - 1, (v) => { state.fx.veil = Math.round(v); });
    }

    function primeStateFrom(settings) {
        state.focalMm = focalFromFov(Number(settings.fov));
        syncGroupsFromSettings(settings);

        const fixed = Number(settings.dof_focus_distance_fixed);
        state.focusDistance = isFinite(fixed) && fixed > 0.05
            ? clamp(fixed, FOCUS_MIN, FOCUS_MAX)
            : 5;
        state.focusMode = Number(settings.dof_type) === 1 ? 1 : 0;

        const aperture = Number(settings.dof_aperture);
        const fgBlur = Number(settings.dof_foreground_blur) || 0;
        const bgBlur = Number(settings.dof_background_blur) || 0;
        state.dofEnabled = isFinite(aperture) && aperture > 0.001 && (fgBlur > 0 || bgBlur > 0);
        if (state.dofEnabled) {
            const focalMm = focalFromFov(Number(settings.fov));
            const derived = focalMm / aperture;
            if (isFinite(derived) && derived > 0.3 && derived < 100) state.fNumber = derived;
            const maxBlur = Math.max(fgBlur, bgBlur);
            if (maxBlur > 0.01) state.bokeh = clamp(maxBlur, 0, 1);
        }
    }

    function ingestSettings(settings) {
        if (!settings) return;

        const auto = Number(settings.dof_focus_distance_focused);
        if (isFinite(auto) && auto > 0.05) state.autoDistance = auto;

        const fov = Number(settings.fov);
        if (!state.primed) {
            if (!state.userTouched) primeStateFrom(settings);
            state.primed = true;
            state.lastFov = isFinite(fov) && fov > 0 ? fov : state.lastFov;
            render();
            return;
        }

        // Never write back to the engine from a poll response. While the user
        // is dragging, keep our state authoritative; otherwise mirror the
        // engine so external changes stay visible.
        if (!state.interacting) {
            if (isFinite(fov) && fov > 0) {
                if (state.lastFov !== null && Math.abs(fov - state.lastFov) > 0.05 && state.dofEnabled) {
                    // The FOV changed outside our controls: re-derive the
                    // f-number from the aperture the engine kept so the guide
                    // still matches the engine aperture diameter.
                    const aperture = Number(settings.dof_aperture);
                    if (isFinite(aperture) && aperture > 0.001) {
                        const derived = focalFromFov(fov) / aperture;
                        if (isFinite(derived) && derived > 0.2 && derived < 100) {
                            state.fNumber = derived;
                        }
                    }
                }
                state.focalMm = focalFromFov(fov);
                state.lastFov = fov;
            }
            syncGroupsFromSettings(settings);
        }

        render();
    }

    // ---------------------------------------------------------------------
    // Rendering
    // ---------------------------------------------------------------------

    function setBar(fillRole, thumbRole, fraction) {
        const percent = clamp(fraction, 0, 1) * 100;
        if (refs[fillRole]) refs[fillRole].style.width = percent + "%";
        if (refs[thumbRole]) refs[thumbRole].style.left = percent + "%";
    }

    function guidePercent(distance) {
        return logFraction(distance, GUIDE_MIN, GUIDE_MAX) * 100;
    }

    function render() {
        if (!refs || !refs["dof-toggle"]) return;

        renderTabs();
        renderLens();
        renderSliders();
        renderCam();
        renderOverlay();
    }

    function renderTabs() {
        for (const tab of TABS) {
            const button = refs["tab-" + tab];
            const view = refs["view-" + tab];
            const active = state.tab === tab;
            if (button) button.classList.toggle("active", active);
            if (view) view.classList.toggle("collapsed", !active);
        }
    }

    function renderLens() {
        const enabled = state.dofEnabled;
        const focus = activeFocusDistance();
        const lens = lensMath(state.fNumber, focus);

        refs["overlay-toggle"].classList.toggle("active", state.showOverlay);
        refs["dof-toggle"].textContent = enabled ? "On" : "Off";
        refs["dof-toggle"].classList.toggle("active", enabled);

        const focal = currentFocalMm();
        if (refs["focal-text"]) refs["focal-text"].textContent = Math.round(focal) + "mm";
        setBar("focal-fill", "focal-thumb", logFraction(focal, FOCAL_MIN, FOCAL_MAX));

        refs["mode-mf"].classList.toggle("active", state.focusMode === 0);
        refs["mode-af"].classList.toggle("active", state.focusMode === 1);

        const focusRow = refs["focus-row"];
        if (focusRow) focusRow.classList.toggle("dim", state.focusMode === 1);
        refs["focus-value"].textContent = state.focusMode === 1
            ? (state.autoDistance > 0.05 ? formatDistance(state.autoDistance) : "--")
            : formatDistance(state.focusDistance);

        setBar("focus-fill", "focus-thumb", logFraction(
            state.focusMode === 1 ? Math.max(FOCUS_MIN, focus) : state.focusDistance,
            FOCUS_MIN, FOCUS_MAX
        ));

        const apertureRow = refs["aperture-row"];
        if (apertureRow) apertureRow.classList.toggle("dim", !enabled);
        const bokehRow = refs["bokeh-row"];
        if (bokehRow) bokehRow.classList.toggle("dim", !enabled);
        const stopIndex = nearestStopIndex(state.fNumber);
        setBar("aperture-fill", "aperture-thumb", stopIndex / (STOPS.length - 1));
        refs["aperture-value"].textContent = enabled ? "f/" + formatFNumber(state.fNumber) : "OFF";
        refs["aperture-value"].classList.toggle("off", !enabled);

        renderGuide(enabled, focus, lens);
    }

    function renderGuide(enabled, focus, lens) {
        const band = refs["dof-band"];
        const focusLine = refs["focus-line"];
        const hyperLine = refs["hyper-line"];
        if (!band || !focusLine || !hyperLine) return;

        if (!enabled) {
            band.style.display = "none";
            hyperLine.style.display = "none";
            focusLine.style.display = "none";
            refs["guide-near"].textContent = "Near --";
            refs["guide-far"].textContent = "Far --";
            refs["guide-hyper"].textContent = "Hyper --";
            refs["lens-value"].textContent = "DOF off";
            return;
        }

        band.style.display = "block";
        focusLine.style.display = "block";

        const nearPct = guidePercent(lens.near);
        const farPct = isFinite(lens.far) ? guidePercent(lens.far) : 100;
        band.style.left = nearPct + "%";
        band.style.width = Math.max(0.5, farPct - nearPct) + "%";
        focusLine.style.left = guidePercent(focus) + "%";
        hyperLine.style.left = clamp(guidePercent(lens.hyperfocal), 0, 100) + "%";
        hyperLine.style.display = lens.hyperfocal <= GUIDE_MAX ? "block" : "none";

        refs["guide-near"].textContent = "Near " + formatDistance(lens.near);
        refs["guide-far"].textContent = "Far " + formatDistance(lens.far);
        refs["guide-hyper"].textContent = "Hyper " + formatDistance(lens.hyperfocal);
        const fc = window.FreeCamera;
        const fcFov = fc ? Number(fc.fov) : NaN;
        refs["lens-value"].textContent = isFinite(fcFov) && fcFov > 0
            ? "FOV " + fcFov.toFixed(1) + "°"
            : "FOV --";
    }

    function renderSliders() {
        for (const cfg of SLIDERS) {
            const value = cfg.read();
            const fraction = (value - cfg.min) / (cfg.max - cfg.min);
            const fillRole = cfg.bar + "-fill";
            const thumbRole = cfg.bar + "-thumb";
            if (cfg.bipolar) {
                const zeroFraction = (0 - cfg.min) / (cfg.max - cfg.min);
                const left = Math.min(fraction, zeroFraction) * 100;
                const width = Math.abs(fraction - zeroFraction) * 100;
                if (refs[fillRole]) {
                    refs[fillRole].style.left = left + "%";
                    refs[fillRole].style.width = width + "%";
                }
                if (refs[thumbRole]) refs[thumbRole].style.left = clamp(fraction, 0, 1) * 100 + "%";
            } else {
                setBar(fillRole, thumbRole, fraction);
            }
            const readout = refs[cfg.bar + "-value"];
            if (readout) readout.textContent = cfg.format(value);
        }
    }

    function renderCam() {
        CAMERA_MODES.forEach((name, index) => {
            const button = refs["cam-mode-" + index];
            if (button) button.classList.toggle("active", state.camera.mode === index);
        });
        VEIL_MODES.forEach((name, index) => {
            const button = refs["veil-" + index];
            if (button) button.classList.toggle("active", state.fx.veil === index);
        });
        const rollRow = refs["roll-row"];
        if (rollRow) rollRow.classList.toggle("dim", rollDisabled());
    }

    function freecamVisible() {
        const panel = document.querySelector("ks-freecam");
        if (!panel) return false;
        try {
            const style = getComputedStyle(panel);
            if (style.display === "none" || style.visibility === "hidden") return false;
        } catch (error) {
            return false;
        }
        const rect = panel.getBoundingClientRect();
        return rect.width > 0 && rect.height > 0;
    }

    function renderOverlay() {
        if (!overlay || !refs || !refs.overlayMain) return;
        const visible = state.showOverlay && state.dofEnabled && freecamVisible();
        overlay.classList.toggle("visible", visible);
        if (!visible) return;
        const focus = activeFocusDistance();
        const lens = lensMath(state.fNumber, focus);
        const mode = state.focusMode === 1 ? "AF" : "MF";
        refs.overlayMain.textContent = Math.round(currentFocalMm()) + "mm  |  "
            + mode + " " + formatDistance(focus)
            + "  |  f/" + formatFNumber(state.fNumber);
        refs.overlaySub.textContent = "DOF " + formatDistance(lens.near)
            + " - " + formatDistance(lens.far)
            + "  |  H " + formatDistance(lens.hyperfocal);
    }

    // ---------------------------------------------------------------------
    // Lifecycle
    // ---------------------------------------------------------------------

    function primeFromModel() {
        const fc = window.FreeCamera;
        if (!fc || typeof fc.fov !== "number") return false;
        ingestSettings(fc);
        return true;
    }

    function tick() {
        const panel = document.querySelector("ks-freecam");
        if (!panel) {
            if (overlay) overlay.classList.remove("visible");
            return;
        }
        enhancePanel(panel);
        if (!state.primed) primeFromModel();
        if (freecamVisible()) sendOptionsRequest();
        render();
    }

    function start() {
        injectStyles();
        try {
            ensureOptionsListener();
        } catch (error) {
            log("cannot listen for options", error);
        }
        document.addEventListener("mousemove", onDocumentMouseMove);
        document.addEventListener("mouseup", onDocumentMouseUp);
        // Safety net: if the release happens over an element that swallows
        // the event, the window listener still ends the drag.
        window.addEventListener("mouseup", onDocumentMouseUp);
        pollTimer = setInterval(tick, POLL_MS);
        tick();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
