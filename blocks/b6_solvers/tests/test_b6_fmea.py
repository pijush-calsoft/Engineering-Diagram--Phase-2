import hashlib
from pathlib import Path

import pytest

from edp_b6_solvers import fmea, packs
from edp_contracts import SourceLocator
from edp_contracts.artifacts.margins import Margin

HEADER = (
    "id,item,failure_mode,effect,cause,severity,occurrence,detection,rpn,recommended_action,"
    "load_case_id,quantity,illustrative"
)


def _sheet(tmp_path: Path, *rows: str, header: str = HEADER, name: str = "fmea.csv") -> Path:
    path = tmp_path / name
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return path


def _margin(case: str, quantity: str = "stress", computed: float = 100.0) -> Margin:
    loc = SourceLocator(file_id="f", version="v", confidence=1.0)
    return Margin(
        load_case_id=case,
        quantity=quantity,  # type: ignore[arg-type]
        allowable=355.0,
        computed=computed,
        governing_location=loc,
        solver_run_id="ccx-1",
        load_case_row=loc,
        model_version="m",
    )


def test_csv_rows_parse_with_a_locator_per_row(tmp_path):
    path = _sheet(
        tmp_path,
        "FM-1,Plate,Yields,Bends,Overload,8,3,4,96,Check stress,LC-1,stress,no",
        "FM-2,Plate,Deflects,Lifts,Flexible,,,,,,LC-1,Displacement,yes",
    )
    sheet = fmea.parse(path)
    first, second = sheet.modes
    assert (first.severity, first.occurrence, first.detection, first.rpn) == (8, 3, 4, 96)
    assert (first.load_case_id, first.quantity, first.illustrative) == ("LC-1", "stress", False)
    assert second.severity is None and second.rpn is None and second.quantity == "displacement"
    assert second.illustrative and sheet.illustrative
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    assert sheet.sha256 == sha
    assert first.locator.file_id == sha and first.locator.handle == "row 2"
    assert second.locator.handle == "row 3" and second.row == 3
    assert first.locator.version == f"{tmp_path.name}/fmea.csv@{sha[:12]}"


def test_rpn_is_computed_when_empty_and_blank_rows_keep_sheet_row_numbers(tmp_path):
    path = _sheet(tmp_path, "", "FM-1,Plate,Yields,,,5,2,3,,,,,")
    (mode,) = fmea.parse(path).modes
    assert mode.rpn == 30 and mode.row == 3 and mode.locator.handle == "row 3"
    assert mode.load_case_id is None and mode.quantity is None


def test_common_header_spellings_and_missing_id(tmp_path):
    header = (
        "Item / Function,Potential Failure Mode,Effect of Failure,Cause of Failure,SEV,OCC,DET,RPN,"
        "Recommended Action,Load case,Check quantity"
    )
    path = _sheet(tmp_path, "Plate,Yields,Bends,Overload,2,2,2,8,,LC-1,stress", header=header)
    (mode,) = fmea.parse(path).modes
    assert (mode.id, mode.item, mode.rpn, mode.illustrative) == ("row 2", "Plate", 8, False)


def test_missing_columns_are_named(tmp_path):
    path = _sheet(tmp_path, "Plate,Yields", header="item,failure_mode")
    with pytest.raises(fmea.FmeaError, match="missing columns.*'effect'.*'quantity'"):
        fmea.parse(path)


def test_two_columns_for_one_field_are_rejected(tmp_path):
    path = _sheet(tmp_path, header=HEADER + ",Severity")
    with pytest.raises(fmea.FmeaError, match="two columns map to 'severity'"):
        fmea.parse(path)


def test_bad_numbers_are_reported_with_their_rows(tmp_path):
    path = _sheet(
        tmp_path,
        "FM-1,Plate,Yields,,,high,3,4,,,,,",
        "FM-2,Plate,Cracks,,,2,0,4,,,,,",
        "FM-3,Plate,Bends,,,2,3,4,99,,,,",
        "FM-4,Plate,Buckles,,,1.5,,,,,,,",
    )
    with pytest.raises(fmea.FmeaError) as err:
        fmea.parse(path)
    text = str(err.value)
    assert "row 2: severity 'high' is not a whole number" in text
    assert "row 3: occurrence 0 is not positive" in text
    assert "row 4: rpn 99 is not severity x occurrence x detection (24)" in text
    assert "row 5: severity '1.5' is not a whole number" in text


def test_bad_quantity_flag_value_and_missing_mode_are_rejected(tmp_path):
    path = _sheet(
        tmp_path,
        "FM-1,Plate,Yields,,,,,,,,LC-1,strain,",
        "FM-2,Plate,Yields,,,,,,,,,,maybe",
        "FM-3,Plate,,,,,,,,,,,",
    )
    with pytest.raises(fmea.FmeaError) as err:
        fmea.parse(path)
    text = str(err.value)
    assert "row 2: quantity 'strain'" in text
    assert "row 3: illustrative 'maybe'" in text
    assert "row 4: no failure mode" in text


def test_xlsx_and_empty_sheets_are_refused(tmp_path):
    xlsx = tmp_path / "fmea.xlsx"
    xlsx.write_bytes(b"PK")
    with pytest.raises(fmea.FmeaError, match="XLSX is not read"):
        fmea.parse(xlsx)
    empty = tmp_path / "empty.csv"
    empty.write_bytes(b"")
    with pytest.raises(fmea.FmeaError, match="empty sheet"):
        fmea.parse(empty)


def test_coverage_maps_modes_to_margins_and_flags_the_rest(tmp_path):
    path = _sheet(
        tmp_path,
        "FM-1,Plate,Yields,,,,,,,,LC-1,stress,",
        "FM-2,Plate,Deflects,,,,,,,,LC-1,displacement,",
        "FM-3,Anchor,Pulls out,,,,,,,,,,",
        "FM-4,Plate,Yields elsewhere,,,,,,,,LC-9,stress,",
    )
    sheet = fmea.parse(path)
    checks = fmea.coverage(sheet, [_margin("LC-1", computed=500.0)], ["LC-1"])
    assert [c.status for c in checks] == ["checked", "not_checked", "not_checked", "unknown_load_case"]
    assert checks[0].margins[0].margin == pytest.approx(0.71)
    flags = fmea.coverage_flags(checks)
    assert [(f.code, f.severity) for f in flags] == [
        ("FMEA_MODE_NOT_CHECKED", "info"),
        ("FMEA_MODE_NOT_CHECKED", "info"),
        ("FMEA_LOAD_CASE_UNKNOWN", "review"),
    ]
    assert flags[0].target is not None and flags[0].target.handle == "row 3"
    assert "failure mode not checked" in flags[0].message and "displacement" in flags[0].message
    summary = fmea.summary(checks)
    assert summary[0]["status"] == "checked" and summary[0]["margins"] == [pytest.approx(0.71)]


def test_construction_pack_fmea_links_to_its_own_load_case():
    sheet = fmea.load_pack("construction")
    assert sheet is not None and sheet.modes
    cases = packs.load("construction", "load_cases.json")
    ids = [lc["id"] for lc in cases.data["load_cases"]]
    assert all(m.illustrative for m in sheet.modes)
    assert all(m.severity is None and m.occurrence is None and m.detection is None for m in sheet.modes)
    assert {m.load_case_id for m in sheet.modes} <= set(ids)
    checks = fmea.coverage(sheet, [_margin("BP-UPLIFT-ILLUSTRATIVE")], ids)
    by_quantity = {c.mode.quantity: c.status for c in checks}
    assert by_quantity == {"stress": "checked", "displacement": "not_checked"}


def test_pack_without_fmea_sheet_gives_none():
    assert fmea.load_pack("sheet_metal") is None


def test_a_row_shifted_by_an_unquoted_comma_is_rejected(tmp_path):
    """An unquoted comma in a text cell moves every later cell one column right; without this check
    the load case would be read from the quantity column and so on."""
    # Read without the check as load case "then LC-1", quantity "stress".
    shifted = "FM-1,plate,yields,e,c,,,,,check the bolts, then LC-1,stress,,"
    with pytest.raises(fmea.FmeaError, match="row 2: 14 cells but the header has 13"):
        fmea.parse(_sheet(tmp_path, shifted))
