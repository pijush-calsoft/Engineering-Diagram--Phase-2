# Domain pack: residential

Floor plans (OD-79; [ADR-0014](../../docs/adr/0014-floor-plans-and-design-chat.md)). A domain pack carries what is specific to one family (deck slide 34; ADR-0010). This one sizes the walls, doors, windows, corridors and storeys of floor plans that the design chat lays out.

| File | What it holds | Source of the values | Status |
|---|---|---|---|
| `rules.json` | Room and layout rules: minimum areas and widths by room type, door and entrance widths, window-to-floor ratio, clear height, room types for daylight, bedrooms and wet rooms | None: no building code has been chosen | **Illustrative only**; replace with the project's code (OD-80) |
| `structure.json` | Slab check: concrete (C25/30 values), self weight, finishes and imposed loads, the span/250 deflection limit, mesh settings and the CalculiX time limit | The Eurocode clauses named in its `source` fields; finishes are a placeholder | **Illustrative only**: not project loads, and no code chosen (OD-81) |
| `flows.json` | Load path and routes (stage D2): masonry density, the one-way span ratio, when a room edge or a wall above gets a beam, footing and pad drawing sizes, lintel bearing, private room types, stair flight length, the route note | EN 1991-1-1 Table A.1 (masonry range) and EN 1992-1-1 5.3.1(5) (one-way slabs) where named; the rest are placeholders | **Illustrative only**; no code chosen (OD-80, OD-85) |
| `sequence.json` | Build order (stage D3): site conventions (each can be turned off), curing waits after slabs and foundations, one crew's output rates | None: placeholders, no programme or contractor behind them | **Illustrative only** (OD-80, OD-86) |
| `requirements.json` | Requirements register (stage D6): what a plan and the platform must do, each with the evidence that verifies it in a run and the tests that verify that evidence | None: the platform's own statements, standing on the illustrative rules | **Illustrative only** (OD-80, OD-89) |
| `knowledge.json` | Rule base (stage D5): what every rule and setting in the other files means, its unit, what it applies to and why; room types; relations between the files that must hold | None of its own: it holds no values; a reference is a source a value was compared with, not a code | **Illustrative only** (OD-80, OD-88) |
| `reading.json` | Reading floor-plan DXF drawings: layer names by role, words that name each room type, grid size, wall thickness range, how far a wall is joined across an opening, the gap between level plans | None: starting settings | Extend the layer lists for a client's standard (OD-82) |
| `layout.json` | Wall thicknesses, corridor, door and window sizes, window-to-floor ratio, storey height, slab thickness, stair size, layout thresholds and default room areas by room type | None: no building code has been chosen | **Illustrative only** (`"illustrative": true`); replace with the project's code values (OD-80) |

Used by `edp_floorplan` (block `fp_design`). Every plan element cites the settings that sized it by this file's SHA-256 and the setting's name (for example `settings.door_width`), and every run flags `ILLUSTRATIVE_SETTINGS`.

Used by `fp_checks` (`rules.json`) and `fp_structure` (`structure.json`) too, and `flows.json` (with `structure.json`'s loads) by `fp_design` and `fp_read` for the load path and routes (stage D2, OD-85), `sequence.json` for the build order (stage D3, OD-86), and `knowledge.json` for the rule base (stage D5, OD-88); `requirements.json` is read by `fp_verify` (stage D6, OD-89); each result cites its rule or setting by the file's SHA-256 and the key.

Not yet in the pack: beam and wall checks, project loads, and a glossary or prompt library.
