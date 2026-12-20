/*
 * AC Evo Community Patches: Photo Mode Pro.
 *
 * The stock free-camera panel (ks-freecam in components.js) drives a
 * FreeCameraSettings protobuf through FreeCameraRequestSetOptions. Its DOF UI
 * is a single 0..1 slider that clamps aperture to 0..8, plus a linear 0..75 m
 * focus slider, and it hides the lens-effect fields entirely.
 *
 * The engine accepts these DOF fields per camera frame:
 *   dof_aperture             aperture diameter in mm (engine presets use 0.1..27.4)
 *   dof_foreground_blur      max foreground blur (0..1)
 *   dof_background_blur      max background blur (0..1)
 *   dof_foreground_distance  blur falloff distance in front of focus (m)
 *   dof_background_distance  blur falloff distance behind focus (m)
 *   dof_type                 0 = manual focus, 1 = focus on car (auto)
 *   dof_focus_distance_fixed manual focus distance (m)
 *   dof_focus_distance_focused  read-only auto-focus distance from the engine
 *
 * This module replaces the three weak DOF rows with photographer controls:
 * f-numbers mapped to aperture diameter from the current FOV, a logarithmic
 * focus-distance slider, live auto-focus readout, hyperfocal/DoF guide,
 * bokeh strength, lens effects (vignette/CA/fisheye) and an optional HUD guide.
 */
(() => {
    "use strict";

    // ---------------------------------------------------------------------
    // Constants and state
    // ---------------------------------------------------------------------

    const STOPS = [1.2, 1.4, 1.8, 2, 2.8, 4, 5.6, 8, 11, 16, 22];
    const FOCUS_MIN = 0.3;          // metres
    const FOCUS_MAX = 1000;         // metres
    const GUIDE_MIN = 0.25;         // metres shown on the focus scale
    const GUIDE_MAX = 1000;         // metres shown on the focus scale
    const SENSOR_HEIGHT_MM = 24;    // full-frame 36x24 mm, FOV is vertical
    const COC_MM = 0.03;            // standard full-frame circle of confusion
    const MAX_APERTURE_MM = 64;     // keep engine values in a sane range
    const INF_FALLOFF_M = 250;      // falloff used when far limit is infinity
    const POLL_MS = 500;

    const state = {
        primed: false,
        userTouched: false,
        enabled: false,
        fNumber: 2.8,
        focusMode: 0,
        focusDistance: 5,
        autoDistance: 0,
        bokeh: 1,
        showOverlay: loadBool("acevoPhotoOverlay", true),
        advancedOpen: false,
        interacting: false,
        lastFov: null,
        lens: {
            vignetteIntensity: 0,
            vignetteRadius: 0,
            chromaticAberration: 0,
            fisheyeStrength: 0,
        },
    };

    let root = null;            // our controls inside .freecam-controls
    let overlay = null;         // optional centre-screen focus guide
    let refs = null;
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

    function log(...args) {
        try {
            console.log("[ACEVO-PHOTO]", ...args);
        } catch (error) {
            /* logging is optional */
        }
    }

    function focalFromFov(fovDeg) {
        const safeFov = clamp(isFinite(fovDeg) ? fovDeg : 50, 1, 179);
        return (SENSOR_HEIGHT_MM / 2) / Math.tan(safeFov * Math.PI / 360);
    }

    function focalLengthMm() {
        const fc = window.FreeCamera;
        const fov = fc ? Number(fc.fov) : 50;
        return focalFromFov(fov);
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

    function formatDistance(value, focus = false) {
        if (!isFinite(value)) return "Inf";
        if (focus) {
            if (value < 1) return value.toFixed(2) + " m";
            if (value < 10) return value.toFixed(1) + " m";
            if (value < 100) return value.toFixed(1) + " m";
            return Math.round(value) + " m";
        }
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

    // Send the live FreeCamera model itself, exactly like the stock panel.
    // Do not clone it and do not call engine.updateWholeModel here: that can
    // overwrite fields changed by the game's built-in sliders.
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

    function writeDofToEngine() {
        const fc = window.FreeCamera;
        if (!fc) return;

        const focusDistance = state.focusMode === 1 ? activeFocusDistance() : state.focusDistance;
        const lens = lensMath(state.fNumber, focusDistance);

        fc.dof_type = state.focusMode;
        fc.dof_focus_distance_fixed = state.focusDistance;

        if (state.enabled) {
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

    function applyLensToEngine() {
        const fc = window.FreeCamera;
        if (!fc) return;
        fc.vignette_intensity = state.lens.vignetteIntensity;
        fc.vignette_radius = state.lens.vignetteRadius;
        fc.chromatic_aberration = state.lens.chromaticAberration;
        fc.fisheye_strength = state.lens.fisheyeStrength;
        scheduleSend();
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
                font-family: inherit;
                font-size: calc(var(--multiplier) * 1rem);
                font-weight: 400;
                color: #fff;
                user-select: none;
            }
            .acevo-pm-root > * + * { margin-top: 0.15rem; }
            .acevo-pm-view { display: flex; flex-direction: column; }
            .acevo-pm-view > * + * { margin-top: 0.15rem; }
            .acevo-pm-view.collapsed { display: none; }
            .acevo-pm-head, .acevo-pm-subhead, .acevo-pm-row, .acevo-pm-guide-row {
                display: flex;
                align-items: center;
            }
            .acevo-pm-head {
                justify-content: space-between;
                min-height: 1.75rem;
            }
            .acevo-pm-head > * + *, .acevo-pm-subhead > * + *, .acevo-pm-row > * + * { margin-left: 0.35rem; }
            .acevo-pm-title {
                font-size: calc(var(--multiplier) * 1.125rem);
                font-weight: 400;
                color: #fff;
            }
            .acevo-pm-subhead {
                justify-content: space-between;
                padding: 0 0.4rem;
                min-height: 1.6rem;
            }
            .acevo-pm-subtitle {
                font-size: calc(var(--multiplier) * 1rem);
                font-weight: 400;
                color: #fff;
            }
            .acevo-pm-row {
                box-sizing: border-box;
                min-height: 2.05rem;
                padding: 0.15rem 0.4rem;
                background-color: #2F3132CC;
            }
            .acevo-pm-btn {
                box-sizing: border-box;
                display: inline-flex;
                align-items: center;
                justify-content: center;
                height: 1.7rem;
                padding: 0 0.65rem;
                border: 0;
                border-radius: 0;
                background-color: #151717;
                color: #fff;
                font-family: inherit;
                font-size: calc(var(--multiplier) * 1rem);
                font-weight: 400;
                line-height: 1;
                cursor: pointer;
                pointer-events: auto;
                white-space: nowrap;
            }
            .acevo-pm-btn:hover, .acevo-pm-btn:focus { background-color: #bd0000; color: #fff; }
            .acevo-pm-btn.active {
                background-color: #ffffff;
                color: #000;
                font-weight: 500;
            }
            .acevo-pm-btn.small { height: 1.55rem; padding: 0 0.45rem; font-size: calc(var(--multiplier) * 0.9rem); }
            .acevo-pm-btn.wide { min-width: 3.4rem; }
            .acevo-pm-label {
                flex: 0 0 5.6rem;
                font-size: calc(var(--multiplier) * 1rem);
                font-weight: 400;
                color: #fff;
                white-space: nowrap;
            }
            .acevo-pm-value {
                flex: 0 0 4.4rem;
                font-size: calc(var(--multiplier) * 1rem);
                font-weight: 400;
                text-align: right;
                white-space: nowrap;
                color: #fff;
            }
            .acevo-pm-value.off { color: #adb8b8; }
            .acevo-pm-row.dim { opacity: 0.45; }
            .acevo-pm-row.dim .acevo-pm-bar { pointer-events: none; }
            .acevo-pm-bar {
                position: relative;
                flex: 1 1 auto;
                height: 0.75rem;
                min-height: 4px;
                border-radius: 0.25rem;
                background-color: #151717;
                cursor: ew-resize;
                pointer-events: auto;
                overflow: hidden;
            }
            .acevo-pm-fill {
                position: absolute;
                left: 0;
                top: 0;
                bottom: 0;
                width: 0%;
                border-radius: 0.25rem;
                background-color: #ddd;
                pointer-events: none;
            }
            .acevo-pm-thumb {
                position: absolute;
                top: 50%;
                left: 0%;
                width: 1rem;
                height: 1rem;
                transform: translate(-50%, -50%);
                border-radius: 50%;
                background-color: #fff;
                filter: drop-shadow(0rem 0rem 0.25rem #000);
                pointer-events: none;
            }
            .acevo-pm-guide {
                position: relative;
                flex: 1 1 auto;
                height: 1.05rem;
                background-color: #151717;
                border-radius: 0.25rem;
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
                flex: 1 1 auto;
                display: flex;
                flex-direction: column;
                font-size: calc(var(--multiplier) * 0.8rem);
                color: #ccc;
                line-height: 1.18;
                white-space: nowrap;
            }
            .acevo-pm-guide-readout > span { display: block; }
            .acevo-pm-guide-readout .hyper { color: #fff; }
            .acevo-pm-guide-wrap { flex: 1 1 auto; display: flex; flex-direction: column; }
            .acevo-pm-guide-wrap > * + * { margin-top: 0.1rem; }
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
                font-family: var(--font-family-main);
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
                font-size: calc(var(--multiplier) * 0.95rem);
                font-weight: 400;
            }
            .acevo-pm-overlay-readout .sub {
                display: block;
                margin-top: 0.12rem;
                font-size: calc(var(--multiplier) * 0.8rem);
                color: #ccc;
            }
        `;
        document.head.appendChild(style);
    }

    function panelMarkup() {
        return `
            <div class="acevo-pm-head">
                <div class="acevo-pm-title">Photo Mode Pro</div>
                <div class="acevo-pm-btn small" data-role="overlay-toggle">Guide</div>
            </div>

            <div class="acevo-pm-view" data-role="main-view">
                <div class="acevo-pm-subhead">
                    <div class="acevo-pm-subtitle">Depth of Field</div>
                    <div class="acevo-pm-btn small wide" data-role="dof-toggle">Off</div>
                </div>

                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Focus</div>
                    <div class="acevo-pm-btn small wide active" data-role="mode-mf">MF</div>
                    <div class="acevo-pm-btn small wide" data-role="mode-af">AF Car</div>
                    <div class="acevo-pm-value" data-role="focus-value">5.0 m</div>
                </div>

                <div class="acevo-pm-row" data-role="focus-row">
                    <div class="acevo-pm-label">Distance</div>
                    <div class="acevo-pm-btn small" data-role="focus-minus">-</div>
                    <div class="acevo-pm-bar" data-role="focus-bar">
                        <div class="acevo-pm-fill" data-role="focus-fill"></div>
                        <div class="acevo-pm-thumb" data-role="focus-thumb"></div>
                    </div>
                    <div class="acevo-pm-btn small" data-role="focus-plus">+</div>
                </div>

                <div class="acevo-pm-row">
                    <div class="acevo-pm-label" style="flex-basis:3.4rem">Guide</div>
                    <div class="acevo-pm-guide-wrap">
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
                </div>

                <div class="acevo-pm-row" data-role="aperture-row">
                    <div class="acevo-pm-label">Aperture</div>
                    <div class="acevo-pm-bar" data-role="aperture-bar">
                        <div class="acevo-pm-fill" data-role="aperture-fill"></div>
                        <div class="acevo-pm-thumb" data-role="aperture-thumb"></div>
                    </div>
                    <div class="acevo-pm-value" data-role="aperture-value">f/2.8</div>
                </div>

                <div class="acevo-pm-row acevo-pm-footer">
                    <div class="acevo-pm-btn small" data-role="advanced-toggle">Advanced</div>
                    <div class="acevo-pm-btn small" data-role="hyperfocus">Hyperfocal</div>
                    <div class="acevo-pm-btn small" data-role="set-infinity">Inf</div>
                    <div class="acevo-pm-value" data-role="lens-value" style="flex:1 1 auto;font-weight:400;font-size:calc(var(--multiplier) * 0.8rem);color:#ccc"></div>
                </div>
            </div>

            <div class="acevo-pm-view collapsed" data-role="advanced-view">
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Bokeh</div>
                    <div class="acevo-pm-bar" data-role="bokeh-bar">
                        <div class="acevo-pm-fill" data-role="bokeh-fill"></div>
                        <div class="acevo-pm-thumb" data-role="bokeh-thumb"></div>
                    </div>
                    <div class="acevo-pm-value" data-role="bokeh-value">100%</div>
                </div>
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Vignette</div>
                    <div class="acevo-pm-bar" data-role="vignette-bar">
                        <div class="acevo-pm-fill" data-role="vignette-fill"></div>
                        <div class="acevo-pm-thumb" data-role="vignette-thumb"></div>
                    </div>
                    <div class="acevo-pm-value" data-role="vignette-value">0%</div>
                </div>
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Radius</div>
                    <div class="acevo-pm-bar" data-role="vignette-radius-bar">
                        <div class="acevo-pm-fill" data-role="vignette-radius-fill"></div>
                        <div class="acevo-pm-thumb" data-role="vignette-radius-thumb"></div>
                    </div>
                    <div class="acevo-pm-value" data-role="vignette-radius-value">0%</div>
                </div>
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Chromatic</div>
                    <div class="acevo-pm-bar" data-role="chromatic-bar">
                        <div class="acevo-pm-fill" data-role="chromatic-fill"></div>
                        <div class="acevo-pm-thumb" data-role="chromatic-thumb"></div>
                    </div>
                    <div class="acevo-pm-value" data-role="chromatic-value">0%</div>
                </div>
                <div class="acevo-pm-row">
                    <div class="acevo-pm-label">Fisheye</div>
                    <div class="acevo-pm-bar" data-role="fisheye-bar">
                        <div class="acevo-pm-fill" data-role="fisheye-fill"></div>
                        <div class="acevo-pm-thumb" data-role="fisheye-thumb"></div>
                    </div>
                    <div class="acevo-pm-value" data-role="fisheye-value">0%</div>
                </div>
                <div class="acevo-pm-row acevo-pm-footer">
                    <div class="acevo-pm-btn small" data-role="advanced-back">Back</div>
                    <div class="acevo-pm-btn small" data-role="reset-lens">Reset Lens</div>
                </div>
            </div>
        `;
    }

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
        const oldRows = controls.querySelectorAll(".dofslider, .dofmode, .dofdistance");
        for (let i = 0; i < oldRows.length; i += 1) {
            oldRows[i].classList.add("acevo-pm-hidden");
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
        });
        node.addEventListener("click", (event) => {
            if (event.stopPropagation) event.stopPropagation();
            if (event.preventDefault) event.preventDefault();
            state.userTouched = true;
            handler(event);
        });
    }

    function bindControls() {
        bindButton("overlay-toggle", () => {
            state.showOverlay = !state.showOverlay;
            saveBool("acevoPhotoOverlay", state.showOverlay);
            render();
        });
        bindButton("dof-toggle", () => {
            state.enabled = !state.enabled;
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
        bindButton("focus-minus", () => nudgeFocus(0.94));
        bindButton("focus-plus", () => nudgeFocus(1.06));
        bindButton("hyperfocus", () => {
            const lens = lensMath(state.fNumber, 5);
            state.focusMode = 0;
            state.enabled = true;
            state.focusDistance = roundFocus(clamp(lens.hyperfocal, FOCUS_MIN, FOCUS_MAX));
            writeDofToEngine();
            render();
        });
        bindButton("set-infinity", () => {
            state.focusMode = 0;
            state.enabled = true;
            state.focusDistance = 1000;
            writeDofToEngine();
            render();
        });
        bindButton("advanced-toggle", () => {
            state.advancedOpen = true;
            render();
        });
        bindButton("advanced-back", () => {
            state.advancedOpen = false;
            render();
        });
        bindButton("reset-lens", () => {
            state.lens.vignetteIntensity = 0;
            state.lens.vignetteRadius = 0;
            state.lens.chromaticAberration = 0;
            state.lens.fisheyeStrength = 0;
            applyLensToEngine();
            render();
        });

        bindSlider("focus-bar", (fraction) => {
            const value = logValue(fraction, FOCUS_MIN, FOCUS_MAX);
            state.focusMode = 0;
            state.focusDistance = roundFocus(value);
            writeDofToEngine();
            render();
        });

        bindSlider("aperture-bar", (fraction) => {
            const index = Math.round(fraction * (STOPS.length - 1));
            state.fNumber = STOPS[clamp(index, 0, STOPS.length - 1)];
            state.enabled = true;
            writeDofToEngine();
            render();
        });

        bindSlider("bokeh-bar", (fraction) => {
            state.bokeh = clamp(Math.round(fraction * 100) / 100, 0.05, 1);
            state.enabled = true;
            writeDofToEngine();
            render();
        });

        bindLensSlider("vignette-bar", "vignetteIntensity", 0, 1);
        bindLensSlider("vignette-radius-bar", "vignetteRadius", 0, 1);
        bindLensSlider("chromatic-bar", "chromaticAberration", 0, 1);
        bindLensSlider("fisheye-bar", "fisheyeStrength", 0, 1);
    }

    function bindLensSlider(barRole, key, min, max) {
        bindSlider(barRole, (fraction) => {
            state.lens[key] = Math.round(lerp(min, max, fraction) * 100) / 100;
            applyLensToEngine();
            render();
        });
    }

    function nudgeFocus(factor) {
        state.focusMode = 0;
        state.focusDistance = roundFocus(clamp(state.focusDistance * factor, FOCUS_MIN, FOCUS_MAX));
        writeDofToEngine();
        render();
    }

    // ---------------------------------------------------------------------
    // Engine state ingestion (read-only after the user starts editing)
    // ---------------------------------------------------------------------

    function primeStateFrom(settings) {
        const fixed = Number(settings.dof_focus_distance_fixed);
        state.focusDistance = isFinite(fixed) && fixed > 0.05
            ? clamp(fixed, FOCUS_MIN, FOCUS_MAX)
            : 5;
        state.focusMode = Number(settings.dof_type) === 1 ? 1 : 0;

        const aperture = Number(settings.dof_aperture);
        const fgBlur = Number(settings.dof_foreground_blur) || 0;
        const bgBlur = Number(settings.dof_background_blur) || 0;
        state.enabled = isFinite(aperture) && aperture > 0.001 && (fgBlur > 0 || bgBlur > 0);
        if (state.enabled) {
            const focalMm = focalFromFov(Number(settings.fov));
            const derived = focalMm / aperture;
            if (isFinite(derived) && derived > 0.3 && derived < 100) state.fNumber = derived;
            const maxBlur = Math.max(fgBlur, bgBlur);
            if (maxBlur > 0.01) state.bokeh = clamp(maxBlur, 0, 1);
        }

        state.lens.vignetteIntensity = Number(settings.vignette_intensity) || 0;
        state.lens.vignetteRadius = Number(settings.vignette_radius) || 0;
        state.lens.chromaticAberration = Number(settings.chromatic_aberration) || 0;
        state.lens.fisheyeStrength = Number(settings.fisheye_strength) || 0;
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

        // Never write back to the engine from a poll response. If the player
        // zooms with the game's FOV slider, only update our displayed f-number
        // so the guide still matches the engine aperture diameter.
        if (isFinite(fov) && fov > 0) {
            if (state.lastFov !== null && Math.abs(fov - state.lastFov) > 0.05 && state.enabled) {
                const aperture = Number(settings.dof_aperture);
                if (isFinite(aperture) && aperture > 0.001) {
                    const derived = focalFromFov(fov) / aperture;
                    if (isFinite(derived) && derived > 0.2 && derived < 100) {
                        state.fNumber = derived;
                    }
                }
            }
            state.lastFov = fov;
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

        const enabled = state.enabled;
        const focus = activeFocusDistance();
        const lens = lensMath(state.fNumber, focus);

        refs["dof-toggle"].textContent = enabled ? "On" : "Off";
        refs["dof-toggle"].classList.toggle("active", enabled);
        refs["overlay-toggle"].classList.toggle("active", state.showOverlay);

        refs["mode-mf"].classList.toggle("active", state.focusMode === 0);
        refs["mode-af"].classList.toggle("active", state.focusMode === 1);

        const focusRow = refs["focus-row"];
        if (focusRow) focusRow.classList.toggle("dim", state.focusMode === 1);
        refs["focus-value"].textContent = state.focusMode === 1
            ? (state.autoDistance > 0.05 ? formatDistance(state.autoDistance, true) : "--")
            : formatDistance(state.focusDistance, true);

        setBar("focus-fill", "focus-thumb", logFraction(
            state.focusMode === 1 ? Math.max(FOCUS_MIN, focus) : state.focusDistance,
            FOCUS_MIN, FOCUS_MAX
        ));

        const apertureRow = refs["aperture-row"];
        if (apertureRow) apertureRow.classList.toggle("dim", !enabled);
        const stopIndex = nearestStopIndex(state.fNumber);
        setBar("aperture-fill", "aperture-thumb", stopIndex / (STOPS.length - 1));
        refs["aperture-value"].textContent = enabled ? "f/" + formatFNumber(state.fNumber) : "OFF";
        refs["aperture-value"].classList.toggle("off", !enabled);

        refs["bokeh-value"].textContent = Math.round(state.bokeh * 100) + "%";
        setBar("bokeh-fill", "bokeh-thumb", state.bokeh);

        renderGuide(enabled, focus, lens);
        renderLens();
        renderOverlay(enabled, focus, lens);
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
        refs["lens-value"].textContent = "~" + Math.round(lens.focalMm) + "mm lens";
    }

    function renderLens() {
        const items = [
            ["vignette", "vignetteIntensity", 0, 1],
            ["vignette-radius", "vignetteRadius", 0, 1],
            ["chromatic", "chromaticAberration", 0, 1],
            ["fisheye", "fisheyeStrength", 0, 1],
        ];
        items.forEach(([prefix, key, min, max]) => {
            const value = clamp(state.lens[key], min, max);
            setBar(prefix + "-fill", prefix + "-thumb", (value - min) / (max - min));
            const readout = refs[prefix + "-value"];
            if (readout) readout.textContent = Math.round(value * 100) + "%";
        });
        if (refs["main-view"]) refs["main-view"].classList.toggle("collapsed", state.advancedOpen);
        if (refs["advanced-view"]) refs["advanced-view"].classList.toggle("collapsed", !state.advancedOpen);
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

    function renderOverlay(enabled, focus, lens) {
        if (!overlay || !refs || !refs.overlayMain) return;
        const visible = state.showOverlay && enabled && freecamVisible();
        overlay.classList.toggle("visible", visible);
        if (!visible) return;
        const mode = state.focusMode === 1 ? "AF" : "MF";
        refs.overlayMain.textContent = mode + " " + formatDistance(focus, true)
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
        pollTimer = setInterval(tick, POLL_MS);
        tick();
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", start);
    } else {
        start();
    }
})();
