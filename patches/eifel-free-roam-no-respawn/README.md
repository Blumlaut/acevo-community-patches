# Eifel free roam: no out-of-bounds respawn

Disables the out-of-bounds predicate that teleports you back when you leave the
Eifel free-roam map: its first instruction becomes `xor al, al; ret`, so the
engine always sees "in bounds".

The predicate is located by the shape of the function rather than an offset, and
two guards (`xor al, 1` and the stack restore) must also be present, so a
lookalike function cannot be patched by accident.

**Not included:** removing the red map-edge wall geometry. That lives inside
`content.kspkg`, which this tool cannot edit yet.

Known-good build: `6b1bdfe2` / 112,549,376 bytes. It also resolves on the build
this recipe was ported from (`acevo-eifel-boundarybreak`).
