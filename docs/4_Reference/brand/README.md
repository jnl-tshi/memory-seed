---
tags:
  - brand
  - logo
---

# Memory Seed logo

## Files
- `memory-seed-symbol-*.svg`: the bracket seed symbol alone.
- `memory-seed-lockup-*.svg`: symbol plus the "Memory Seed" wordmark on one line.
- `memory-seed-favicon-dark/light.svg`: small variant (round dot), transparent background.
- `memory-seed-favicon-tile.svg`: small variant on a forest rounded-square tile, for tabs where the theme is unknown.
Every colourway of a given file type uses byte-identical geometry; only `fill` values differ.
All shapes are filled paths (brackets are outlined, not stroked). No text, fonts, images or external references.

## Geometry
Symbol, `viewBox="0 0 48 48"`, the brackets touch all four edges (tight, no built-in margin):
- Bracket bar thickness 4.8 (10% of the height); arms 13.5 long from the outer edge; sharp mitred corners, square ends. (Chosen 2026-11-15 over 12.5%, 8.5% and 7% so the seed leads.)
- Seed: ellipse rx 9.2, ry 6, centred at (24, 24), rotated -35 degrees (leans up to the right).
Lockup, `viewBox="0 0 7443 974"` (1 unit = 1 font unit, 1000 per em):
- Symbol scaled 16x: 768 tall, bars 76.8 (between the font's thin strokes, about 63, and heavy stems, about 107).
- Symbol height = 1.15 x cap height (cap height 670); centred on the cap-height midline,
  so it runs from 49 below the baseline to 719 above it (just under the ascender, 732).
- Gap from symbol to the left edge of the M: 304 (about 0.4 x symbol height).
- Baseline at y = 732 from the top of the viewBox; the bottom edge is the descender of the "y".
Favicon, `viewBox="0 0 16 16"`, all bracket edges on whole pixels:
- Transparent versions: brackets fill 1..15, bars 2 px, arms 4 px; dot radius 3 centred at (8, 8).
- Tile: rounded square 16x16, corner radius 3; brackets fill 2..14, bars 2 px, arms 4 px; dot radius 2.
- The favicons deliberately keep 2 px bars (heavier than the 10% masters): on a 16 px grid the only crisp alternative is 1 px, which reads faint next to the dot.

## Clear space
Keep clear space on every side at least equal to one bracket arm (28% of the symbol height):
13.5 units around the symbol file, 216 units around the lockup file. The viewBoxes contain no margin,
so add this padding when placing the files.

## Minimum sizes and the small variant
- Symbol: 32 px tall or larger. At 24 px and below use the favicon (round-dot) variant.
- Favicon: designed for 16 px and 32 px; scale only by whole multiples of 16 for crisp edges.
- Lockup: at least 240 px wide on screen (symbol about 25 px tall). Below that, use the symbol alone.

## Colours
| Version | Brackets + wordmark | Seed / dot | Background |
|---|---|---|---|
| dark | cream `#f5efdf` | ochre `#c9ad70` | forest `#1f392b` |
| light | ink `#20251e` | deep ochre `#b9823a` | cream `#f1ecdf` |
| mono-forest | forest `#2f503d` | forest `#2f503d` | light backgrounds |
| mono-cream | cream `#f5efdf` | cream `#f5efdf` | dark backgrounds |
Favicon tile: forest `#1f392b` tile, cream brackets, ochre dot.

## Typeface
Wordmark: Source Serif 4, Medium (weight 500), title case, tracking -0.01 em, kerning on.
Licence: SIL Open Font License 1.1 (Adobe). The font is not needed to use these files.

## How the outlines were generated
A Node script read `source-serif-4-latin-500-normal.woff` from the `@fontsource/source-serif-4`
npm package (verified: usWeightClass 500, "Source Serif 4 Medium") with opentype.js, placed each
glyph with GPOS pair kerning (read directly, since opentype.js skips the font's extension lookups;
pairs applied: "Me" -21, "ry" +16) plus -10 units tracking, and wrote the glyph outlines as paths.
The same script draws the brackets and seed from one set of numbers and writes every colourway.
The font's contextual (chained) kerning lookup was not applied.

## Provenance
Adopted 2026-11-15. The concept (code brackets holding a tilted seed) was chosen over sprout, seed-file,
seed-trail, split-kernel, commit-node, core and prompt-seed marks; Source Serif 4 over Newsreader,
Fraunces and system Palatino; the 10% bar weight over 12.5%, 8.5% and 7%. The SVGs are generated from
one parameter file by a small Node script kept with the video project, so every colourway shares one
geometry. Rolling the mark out to the site header, favicon, README and PyPI page is a separate change.
