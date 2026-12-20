# Photo mode: photographer controls and focus guide

Expands the free-camera / photo-mode settings panel with controls a photographer
expects instead of the stock single DOF slider.

## What changes

The stock **DOF**, **Focus** and **Focus Distance** rows are replaced by:

- **Aperture** — standard f-numbers from f/1.2 to f/22. The patch converts the
  f-number to an aperture diameter in millimetres using the current FOV and a
  full-frame 36×24 mm sensor model, the same scale the camera presets use.
- **Focus** — manual focus or **AF Car** (the game's *Focused* mode, which focuses
  on the car). In AF mode the live focus distance reported by the engine is shown.
- **Focus Distance** — a logarithmic 0.3 m to 1000 m slider with fine −/+ nudges
  and **Hyperfocal** and **∞** buttons. The old slider stopped at 75 m and was
  linear, making close focus hard to set.
- **Focus guide** — near limit, far limit, hyperfocal distance and a live scale
  with the sharp zone shaded, based on the selected f-number and focus distance.
- **Advanced** — bokeh strength plus the engine's hidden lens-effect fields:
  vignette, vignette radius, chromatic aberration and fisheye. This opens as
  its own view with a Back button in the same panel, so the panel height stays
  compact.
- **Guide** — an optional centre-screen focus overlay showing focus distance,
  f-number, near/far limits and hyperfocal distance.

All values use the game's existing `FreeCameraSettings` fields, so the engine
handles them exactly like the stock controls. Nothing outside the UI file changes.

Needs **Core: Loose file support** (`prefer-loose-overrides`) so the new script
`uiresources/js/photo-mode-pro.js` can be loaded.

## Notes

- The guide assumes a full-frame sensor and treats the game's camera FOV as
  vertical, matching the Assetto Corsa convention.
- The engine's aperture value is clamped to 64 mm so extreme wide-angle / low
  f-number combinations stay in a safe range.
- Revert restores the original interface script and removes the loose file.
