# Photo mode: photographer panel

Replaces the stock free-camera settings panel with a single panel organised
around how a photographer works, in five tabs.

## What changes

Every stock slider row is hidden and replaced by this panel. All values use
the game's existing `FreeCameraSettings` fields and the same command path the
stock panel uses, so the engine handles them exactly like the built-in
controls. Nothing outside the UI file changes.

- **LENS** — the photography core:
  - **DOF** — turns the depth-of-field pass on or off. While it is off the
    Aperture and Bokeh rows stay dimmed, but dragging them switches DOF on.
  - **Lens (focal length)** — 7–274 mm, replacing the stock FOV slider. The
    engine has no focal-length field — FOV is its only lens parameter — so the
    control writes the matching FOV through the same `FreeCameraSettings`
    field, using a full-frame 36×24 mm sensor model. The range covers the
    stock slider's full 5–120°. Log slider stepping in whole millimetres,
    −/+ buttons for 1 mm, mouse wheel for 1 mm (Shift for 10 mm), and a
    type-in field: click the mm readout and type a value.
  - **Aperture** — the full 1/3-stop ladder real lens rings use, f/1.2 to
    f/22 in 26 steps (1.2, 1.4, 1.6, 1.8, 2, 2.2, 2.5, 2.8, 3.2, 3.5, 4,
    4.5, 5, 5.6, 6.3, 7.1, 8, 9, 10, 11, 13, 14, 16, 18, 20, 22), converted
    to an aperture diameter in millimetres from the focal length above. The
    wheel cycles one third of a stop per notch.
  - **Bokeh** — maximum foreground/background blur strength.
  - **Focus / Focus Distance** — MF or **AF Car** (the game's *Focused*
    mode), and a logarithmic 0.3 m to 1000 m slider with fine −/+ nudges plus
    **Hyperfocal** and **∞** buttons. The stock slider stopped at 75 m and was
    linear, making close focus hard to set. The distance readout sits on the
    Distance row; in AF mode it shows the live engine distance.
  - **Focus guide** — near limit, far limit, hyperfocal distance and a live
    scale with the sharp zone shaded.
- **IMAGE** — exposure compensation, gamma (midtones) and sharpening.
- **COLOR** — saturation, white balance (warmth) and tint.
- **FX** — vignette, vignette radius, chromatic aberration, fisheye and veil
  type (Soft / Natural / Cinematic), with a Reset FX button.
- **CAM** — camera tracking mode (Free / Look At / Follow / Orbit) and roll.
  Roll is disabled in Look At and Orbit, matching the stock panel.
- **Guide** — an optional centre-screen focus overlay showing focal length,
  focus distance, f-number, near/far limits and hyperfocal distance.

The selected tab is remembered between sessions. Every slider has a
full-row-height invisible hit area, so dragging never depends on clicking the
thin track line exactly.

## Keyboard behaviour

The game uses the keyboard for the free camera, so the panel deliberately
never takes keyboard focus: every control is a plain element that cannot hold
focus, and nothing in the panel listens for keys. The fold chevron at the top
of the window is also removed from the game's spatial navigation, so it no
longer catches the arrow keys. The only exception is the focal-length type-in
field — while you are typing in it, keys go to the field (not the camera),
and it closes on Enter, Escape or any click elsewhere, handing focus straight
back to the game.

## Look and feel

The panel follows the stock free-camera styling: grey `#2F3132CC` rows at the
stock 2.35rem height, thin teal slider tracks with round cyan handles that
turn red on row hover (the track/hover reaction the stock panel keeps), the
game's Rajdhani font and button states, and values left-aligned right after
the track like stock. The panel body is a fixed 25.5rem so it lines up with
the stock title bar. The tab strip and the focus guide are the only additions
to the stock visual language.

## Notes

- The guide assumes a full-frame sensor and treats the game's camera FOV as
  vertical, matching the Assetto Corsa convention. Focal length and FOV are
  exact inverses under that model (`fov = 2·atan(12 mm / focal)`).
- The engine's aperture value is clamped to 64 mm, so very long lenses at
  f/1.2–f/1.4 (e.g. 85 mm f/1.2 needs 70.8 mm) clamp to just below the exact
  f-number; 85 mm f/1.4 (60.7 mm) and shorter lenses are unaffected.
- Focal length is clamped to 7–274 mm so the derived FOV always stays inside
  the stock slider's 5–120° range.
- Poll responses are never written back to the engine; engine-side changes
  (for example an external zoom) are ingested so the readouts stay truthful.
- Revert restores the original interface script and removes the loose file.

Needs **Core: Loose file support** (`prefer-loose-overrides`) so the new
script `uiresources/js/photo-mode-pro.js` can be loaded.
