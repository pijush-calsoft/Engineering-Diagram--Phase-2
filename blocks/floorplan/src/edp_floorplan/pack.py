"""The ``residential`` domain pack's layout settings (``domain_packs/residential/layout.json``).

Every value there is **illustrative** (OD-80): no building code has been chosen, so the settings are
placeholders that make a generated plan drawable, not checked values. Each element of a plan cites
the settings that sized it by the file's SHA-256 and the setting's name, the same way block 6 cites
load-case rows (``edp_b6_solvers.packs``).
"""

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from edp_contracts import SourceLocator

REPO_PACKS = Path(__file__).resolve().parents[4] / "domain_packs"
PACK = "residential"
LAYOUT_FILE = "layout.json"
REQUIRED = (
    "exterior_wall_thickness",
    "interior_wall_thickness",
    "corridor_clear_width",
    "door_width",
    "entrance_door_width",
    "door_height",
    "window_height",
    "window_sill",
    "small_window_width",
    "window_to_floor_ratio",
    "opening_end_clearance",
    "storey_height",
    "slab_thickness",
    "stair_clear_width",
    "stair_clear_length",
    "stair_opening",
    "stair_landing_depth",
    "stair_flights",
    "single_row_max_rooms",
    "min_row_clear_depth",
    "target_area_tolerance",
)


class PackError(ValueError):
    pass


def packs_root() -> Path:
    env = os.environ.get("EDP_DOMAIN_PACKS", "").strip()
    return Path(env) if env else REPO_PACKS


@dataclass(frozen=True)
class LayoutPack:
    path: Path
    sha256: str
    illustrative: bool
    settings: dict[str, float]
    default_area_m2: dict[str, float]
    windowed_types: frozenset[str]
    small_window_types: frozenset[str]
    # Stage D10 (OD-93): room types whose door goes near an end of its wall, leaving the rest of the wall free
    # (for a bed or a desk), unless the brief says where.
    door_at_end_types: frozenset[str] = frozenset()

    def __getitem__(self, name: str) -> float:
        return self.settings[name]

    def locator(self, *names: str) -> SourceLocator:
        """The pack file, with the settings used named in ``handle`` (e.g. ``settings.door_width``)."""
        return SourceLocator(
            file_id=self.sha256,
            version=f"{self.path.parent.name}/{self.path.name}@{self.sha256[:12]}",
            handle=",".join(f"settings.{n}" for n in names) if names else None,
            confidence=1.0,
        )


@dataclass(frozen=True)
class PackJson:
    """Any JSON file of a pack, with its hash, for files whose values are read by name."""

    path: Path
    sha256: str
    data: dict[str, Any]

    @property
    def illustrative(self) -> bool:
        return bool(self.data.get("illustrative", True))

    def locator(self, handle: str | None = None) -> SourceLocator:
        return SourceLocator(
            file_id=self.sha256,
            version=f"{self.path.parent.name}/{self.path.name}@{self.sha256[:12]}",
            handle=handle,
            confidence=1.0,
        )


def load_json(pack: str, filename: str) -> PackJson:
    path = packs_root() / pack / filename
    if not path.is_file():
        raise PackError(f"domain pack file not found: {path}")
    raw = path.read_bytes()
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise PackError(f"{path} is not JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PackError(f"{path} does not hold a JSON object")
    return PackJson(path=path, sha256=hashlib.sha256(raw).hexdigest(), data=data)


def load_layout(pack: str = PACK) -> LayoutPack:
    path = packs_root() / pack / LAYOUT_FILE
    if not path.is_file():
        raise PackError(f"domain pack file not found: {path}")
    raw = path.read_bytes()
    try:
        data: dict[str, Any] = json.loads(raw)
    except ValueError as exc:
        raise PackError(f"{path} is not JSON: {exc}") from exc
    settings = data.get("settings") or {}
    missing = [k for k in REQUIRED if not isinstance(settings.get(k), int | float)]
    if missing:
        raise PackError(f"{path} lacks numeric settings: {', '.join(missing)}")
    return LayoutPack(
        path=path,
        sha256=hashlib.sha256(raw).hexdigest(),
        illustrative=bool(data.get("illustrative", True)),
        settings={k: float(v) for k, v in settings.items() if isinstance(v, int | float)},
        default_area_m2={k: float(v) for k, v in (data.get("default_area_m2") or {}).items()},
        windowed_types=frozenset(data.get("windowed_types") or []),
        small_window_types=frozenset(data.get("small_window_types") or []),
        door_at_end_types=frozenset(data.get("door_at_end_types") or []),
    )
