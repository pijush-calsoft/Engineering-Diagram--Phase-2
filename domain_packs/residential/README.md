# Domain pack: residential

Floor plans (OD-79; [ADR-0014](../../docs/adr/0014-floor-plans-and-design-chat.md)). A domain pack carries what is specific to one family (deck slide 34; ADR-0010). This one sizes the walls, doors, windows, corridors and storeys of floor plans that the design chat lays out.

| File | What it holds | Source of the values | Status |
|---|---|---|---|
| `layout.json` | Wall thicknesses, corridor, door and window sizes, window-to-floor ratio, storey height, slab thickness, stair size, layout thresholds and default room areas by room type | None: no building code has been chosen | **Illustrative only** (`"illustrative": true`); replace with the project's code values (OD-80) |

Used by `edp_floorplan` (block `fp_design`). Every plan element cites the settings that sized it by this file's SHA-256 and the setting's name (for example `settings.door_width`), and every run flags `ILLUSTRATIVE_SETTINGS`.

Not yet in the pack: room and layout rules as checks, structural loads for slabs and beams (floor-plan phase B), and a glossary or prompt library.
