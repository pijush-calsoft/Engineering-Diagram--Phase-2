"""FMEA sheets as a block 6 input: failure modes parsed and mapped to the checks block 6 runs.

Plan §2.1 lists FMEA sheets among the Data Fabric input types (I4), and block 6 takes "FMEA
sheets parsed for failure modes" (acceptance-criteria.md §6, block 6 inputs). Neither the plan
nor the deck gives a sheet format, an owner, or how a failure mode maps to a check; this module's
answers are starting values recorded under OD-76.

Format: a CSV file with one row per failure mode and the usual FMEA columns (item or function,
failure mode, effect, cause, severity, occurrence, detection, RPN, recommended action), plus two
columns that link the mode to a block 6 check: ``load_case_id`` (a row of the pack's
``load_cases.json``) and ``quantity`` (a ``Margin.quantity``: stress, displacement, buckling,
fatigue). XLSX is not read: openpyxl is not a workspace dependency; save the sheet as CSV.

Every row carries a ``SourceLocator``: the file's SHA-256 as ``file_id`` (as the domain-pack
loader does, ``packs.PackFile.locator``) and ``row N`` as ``handle``, where N is the row number in
the sheet (the header is row 1).

Severity, occurrence and detection must be positive integers when given and may be left empty;
the rating scale is not checked (OD-76). RPN, when given with all three ratings, must equal their
product; when left empty it is computed.

Mapping (``coverage``): a failure mode is *checked* when block 6 produced a margin for its load
case and quantity; otherwise it is *not checked*, and ``coverage_flags`` raises an ``info`` flag
``FMEA_MODE_NOT_CHECKED`` that points at the FMEA row, so the report can list it. A load case id
that is not in the pack is a ``review`` flag ``FMEA_LOAD_CASE_UNKNOWN``.
"""

import csv
import hashlib
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, get_args

from edp_b6_solvers import packs
from edp_contracts import Flag, SourceLocator
from edp_contracts.artifacts.margins import Margin, Quantity

FILENAME = "fmea.csv"
QUANTITIES: tuple[str, ...] = get_args(Quantity)

# Canonical column -> header spellings accepted (compared after lower-casing and collapsing
# spaces, underscores, hyphens and slashes to one space).
COLUMNS: dict[str, tuple[str, ...]] = {
    "item": ("item", "function", "item function", "item or function", "component"),
    "failure_mode": ("failure mode", "potential failure mode"),
    "effect": ("effect", "effects", "failure effect", "potential effect", "effect of failure"),
    "cause": ("cause", "causes", "failure cause", "potential cause", "cause of failure"),
    "severity": ("severity", "sev", "s"),
    "occurrence": ("occurrence", "occ", "o"),
    "detection": ("detection", "det", "d"),
    "rpn": ("rpn", "risk priority number"),
    "recommended_action": ("recommended action", "recommended actions"),
    "load_case_id": ("load case id", "load case", "load case row"),
    "quantity": ("quantity", "check quantity", "checked quantity"),
}
OPTIONAL: dict[str, tuple[str, ...]] = {
    "id": ("id", "row id", "fmea id"),
    "illustrative": ("illustrative",),
}
REQUIRED = tuple(COLUMNS)
TRUE = {"yes", "y", "true", "1"}
FALSE = {"", "no", "n", "false", "0"}


class FmeaError(ValueError):
    pass


@dataclass(frozen=True)
class FailureMode:
    row: int
    id: str
    item: str
    failure_mode: str
    effect: str
    cause: str
    severity: int | None
    occurrence: int | None
    detection: int | None
    rpn: int | None
    recommended_action: str
    load_case_id: str | None
    quantity: str | None
    illustrative: bool
    locator: SourceLocator


@dataclass(frozen=True)
class FmeaSheet:
    path: Path
    sha256: str
    modes: list[FailureMode]

    @property
    def illustrative(self) -> bool:
        return any(m.illustrative for m in self.modes)


def _norm(header: str) -> str:
    return re.sub(r"[\s_\-/]+", " ", header.strip().lower()).strip()


def _columns(header: list[str], path: Path) -> dict[str, int]:
    lookup = {spelling: name for name, sp in {**COLUMNS, **OPTIONAL}.items() for spelling in sp}
    found: dict[str, int] = {}
    for i, h in enumerate(header):
        name = lookup.get(_norm(h))
        if name is None:
            continue
        if name in found:
            raise FmeaError(f"{path.name}: two columns map to {name!r} ({header[found[name]]!r}, {h!r})")
        found[name] = i
    missing = [c for c in REQUIRED if c not in found]
    if missing:
        raise FmeaError(f"{path.name}: missing columns {missing} (header {header})")
    return found


def _rating(value: str, column: str, where: str, problems: list[str]) -> int | None:
    v = value.strip()
    if not v:
        return None
    try:
        n = int(v)
    except ValueError:
        problems.append(f"{where}: {column} {v!r} is not a whole number")
        return None
    if n < 1:
        problems.append(f"{where}: {column} {n} is not positive")
        return None
    return n


def _locator(path: Path, sha256: str, row: int) -> SourceLocator:
    return SourceLocator(
        file_id=sha256,
        version=f"{path.parent.name}/{path.name}@{sha256[:12]}",
        handle=f"row {row}",
        confidence=1.0,
    )


def parse(path: Path) -> FmeaSheet:
    """Parse an FMEA sheet (CSV). Raises ``FmeaError`` listing every bad cell, with its row."""
    if path.suffix.lower() in (".xlsx", ".xlsm", ".xls"):
        raise FmeaError(f"{path.name}: XLSX is not read (openpyxl is not installed); save the sheet as CSV")
    raw = path.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise FmeaError(f"{path.name}: not UTF-8 text ({exc})") from exc
    rows = list(csv.reader(io.StringIO(text)))
    if not rows:
        raise FmeaError(f"{path.name}: empty sheet")
    cols = _columns(rows[0], path)
    modes: list[FailureMode] = []
    problems: list[str] = []
    for number, cells in enumerate(rows[1:], start=2):
        if not any(c.strip() for c in cells):
            continue

        def cell(name: str, cells: list[str] = cells) -> str:
            i = cols.get(name)
            return cells[i].strip() if i is not None and i < len(cells) else ""

        where = f"{path.name} row {number}"
        if len(cells) > len(rows[0]):
            # Cells past the header: an unquoted comma shifted the row, so every later column
            # (load case, quantity) would be read from the wrong cell.
            problems.append(f"{where}: {len(cells)} cells but the header has {len(rows[0])}")
            continue
        if not cell("failure_mode"):
            problems.append(f"{where}: no failure mode")
            continue
        s, o, d = (_rating(cell(c), c, where, problems) for c in ("severity", "occurrence", "detection"))
        rpn = _rating(cell("rpn"), "rpn", where, problems)
        if s is not None and o is not None and d is not None:
            if rpn is None and not cell("rpn"):
                rpn = s * o * d
            elif rpn is not None and rpn != s * o * d:
                problems.append(f"{where}: rpn {rpn} is not severity x occurrence x detection ({s * o * d})")
        quantity = cell("quantity").lower() or None
        if quantity is not None and quantity not in QUANTITIES:
            problems.append(f"{where}: quantity {quantity!r} is not one of {list(QUANTITIES)}")
        flag = cell("illustrative").lower()
        if flag not in TRUE | FALSE:
            problems.append(f"{where}: illustrative {flag!r} is not yes or no")
        modes.append(
            FailureMode(
                row=number,
                id=cell("id") or f"row {number}",
                item=cell("item"),
                failure_mode=cell("failure_mode"),
                effect=cell("effect"),
                cause=cell("cause"),
                severity=s,
                occurrence=o,
                detection=d,
                rpn=rpn,
                recommended_action=cell("recommended_action"),
                load_case_id=cell("load_case_id") or None,
                quantity=quantity,
                illustrative=flag in TRUE,
                locator=_locator(path, sha256, number),
            )
        )
    if problems:
        raise FmeaError("; ".join(problems))
    return FmeaSheet(path=path, sha256=sha256, modes=modes)


def load_pack(pack: str) -> FmeaSheet | None:
    """The pack's FMEA sheet, or None when the pack has none (block 6 then runs as before)."""
    path = packs.packs_root() / pack / FILENAME
    return parse(path) if path.is_file() else None


Status = Literal["checked", "not_checked", "unknown_load_case"]


@dataclass(frozen=True)
class ModeCheck:
    mode: FailureMode
    status: Status
    reason: str
    margins: tuple[Margin, ...] = ()


def coverage(sheet: FmeaSheet, margins: Iterable[Margin], pack_load_cases: Iterable[str]) -> list[ModeCheck]:
    """Map each failure mode to the margins block 6 produced for its load case and quantity."""
    known = set(pack_load_cases)
    done = list(margins)
    out: list[ModeCheck] = []
    for m in sheet.modes:
        if m.load_case_id is None or m.quantity is None:
            out.append(ModeCheck(m, "not_checked", "no load case and quantity given for this mode"))
            continue
        if m.load_case_id not in known:
            out.append(ModeCheck(m, "unknown_load_case", f"load case {m.load_case_id!r} is not in the pack"))
            continue
        hits = tuple(x for x in done if x.load_case_id == m.load_case_id and x.quantity == m.quantity)
        if hits:
            out.append(ModeCheck(m, "checked", f"{m.quantity} margin for {m.load_case_id}", hits))
        else:
            out.append(
                ModeCheck(m, "not_checked", f"block 6 produced no {m.quantity} margin for {m.load_case_id}")
            )
    return out


def coverage_flags(checks: Iterable[ModeCheck]) -> list[Flag]:
    """``FMEA_MODE_NOT_CHECKED`` (info) and ``FMEA_LOAD_CASE_UNKNOWN`` (review), each on its row."""
    flags: list[Flag] = []
    for c in checks:
        label = f"FMEA {c.mode.id} ({c.mode.item}: {c.mode.failure_mode})"
        if c.status == "not_checked":
            flags.append(
                Flag(
                    code="FMEA_MODE_NOT_CHECKED",
                    message=f"{label}: failure mode not checked; {c.reason}",
                    target=c.mode.locator,
                    severity="info",
                )
            )
        elif c.status == "unknown_load_case":
            flags.append(
                Flag(code="FMEA_LOAD_CASE_UNKNOWN", message=f"{label}: {c.reason}", target=c.mode.locator)
            )
    return flags


def summary(checks: Iterable[ModeCheck]) -> list[dict[str, object]]:
    """One JSON-ready entry per failure mode, for ``BlockResult.metrics``."""
    return [
        {
            "id": c.mode.id,
            "row": c.mode.row,
            "failure_mode": c.mode.failure_mode,
            "load_case_id": c.mode.load_case_id,
            "quantity": c.mode.quantity,
            "status": c.status,
            "margins": [round(x.margin, 4) for x in c.margins],
            "illustrative": c.mode.illustrative,
        }
        for c in checks
    ]
