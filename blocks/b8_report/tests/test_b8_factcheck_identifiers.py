"""Identifiers in block 8's fact check and narrative masking are matched as whole tokens only, and leaving
them out can never create or change a number. The identifiers and texts are test inputs, not plan values.
"""

import pytest
from test_b8_envelope_pdf import envelopes, store_with
from test_b8_report import documents

from edp_b8_report import RunStore, check, compose
from edp_b8_report.compose import compose_parts
from edp_b8_report.factcheck import NUMBER, identifier_spans, numbers
from edp_b8_report.narrative import NARRATABLE, mask, problem


def with_title(docs: dict, part: str, revision: str) -> dict:
    docs["title_block"] = {"part_number": {"value": part}, "revision": {"value": revision}}
    return docs


@pytest.mark.parametrize("revision", ["C", "A", "-", "D"])
def test_a_one_letter_revision_does_not_break_the_envelope_section(revision):
    # Revision "C" used to blank every "C" in the text, so "TBD-AC-5" read as the number -5. The default
    # revision "-" (no revision read) blanked every hyphen, so "TBD-AC-5" read as 5.
    docs = with_title(documents(), "EDP-BP-0001", revision)
    store = store_with(envelopes())
    store.documents["title_block"] = docs["title_block"]
    report, identifiers, _ = compose("run-1", store)
    envelope = next(s.text for s in report.sections if s.key == "envelope")
    assert "TBD-AC-5" in envelope and "AC-P5-02" in envelope
    assert revision in identifiers
    assert check(report, store, identifiers) == []
    summary = next(s.text for s in report.sections if s.key == "summary")
    assert f"revision {revision}," in summary


def test_a_one_letter_revision_still_lets_a_typed_number_through_to_the_check():
    store = store_with(envelopes())
    store.documents["title_block"] = with_title(documents(), "EDP-BP-0001", "C")["title_block"]
    report, identifiers, _ = compose("run-1", store)
    next(s for s in report.sections if s.key == "envelope").text += " Revision C allows 7 mm."
    assert check(report, store, identifiers) == ["section envelope: number 7 is not a cited Run Store value"]


def test_an_identifier_that_holds_digits_hides_only_its_own_digits():
    docs = with_title(documents(), "2024-17", "2")
    store = RunStore(docs)
    report, identifiers, _ = compose("run-1", store)
    summary = next(s for s in report.sections if s.key == "summary")
    assert summary.text.startswith("Column base plate 2024-17, revision 2,")
    assert check(report, store, identifiers) == []
    summary.text += " It has 17 bolts."  # the 17 inside the part number does not cover this one
    assert check(report, store, identifiers) == ["section summary: number 17 is not a cited Run Store value"]
    # A number is skipped only when an identifier occurrence holds all of it.
    assert numbers("Column HEA 200 on 200 mm, part 2024-17 and 2024.", ["HEA 200", "2024-17"]) == [
        "200",
        "2024",
    ]


def test_an_identifier_that_is_a_prefix_of_another_token():
    idents = ["LC-1", "LC-10", "EN 1993", "EN 1993-1-1"]
    # "LC-1" is not found inside "LC-12" (str.replace used to leave the number 2 behind) ...
    assert numbers("Load cases LC-12, LC-10 and LC-1 to EN 1993-1-1 and EN 1993.", idents) == []
    # ... and the longest identifier wins where several start at the same place.
    text = "EN 1993-1-1 and LC-10"
    assert [text[a:b] for a, b in identifier_spans(text, idents)] == ["EN 1993-1-1", "LC-10"]
    # a shorter identifier never covers part of a longer number
    assert numbers("A ratio of 10.5 and 1.", ["1", "5", "0.5"]) == ["10.5"]


@pytest.mark.parametrize(
    ("text", "identifiers"),
    [
        ("TBD-AC-5 and C3D10", ["C"]),
        ("TBD-AC-5", ["-"]),
        ("3x4 plates", ["x"]),
        ("a ratio of 0.5", ["5"]),
        ("1e5 cycles", ["e"]),
        ("LC-12 at 7", ["LC-1"]),
        ("gamma_M0 1.0", ["M"]),
        ("S355JR, f_y 345", ["S", "JR", "f_y"]),
    ],
)
def test_leaving_out_identifiers_never_creates_or_changes_a_number(text, identifiers):
    as_written = [m.group() for m in NUMBER.finditer(text)]
    found = numbers(text, identifiers)
    assert all(n in as_written for n in found)
    assert found == [n for n in as_written if n in found]  # same numbers, same order, none altered


def test_masking_matches_identifiers_as_whole_tokens():
    m = mask({"summary": "Load cases LC-12 and LC-1 on HEA 200."}, ["summary"], ["LC-1", "HEA 200"])
    assert m.texts["summary"] == "Load cases {t1} and {t2} on {t3}."
    assert m.literal_of == {"t1": "LC-12", "t2": "LC-1", "t3": "HEA 200"}


@pytest.mark.parametrize(
    ("text", "glued"),
    [
        ("Margin {c1}{t1}.", "{c1}{"),
        ("Margin -{c1} at {t1}.", "-{c1}"),
        ("Load case LC-{c1} at {t1}.", "-{c1}"),
        ("Margin {c1}.{t1} here.", "{c1}."),
        ("Margin {c1}0 and {t1}.", "{c1}0"),
        ("Margin {c1}mm at {t1}.", "{c1}m"),
        ("Margin x{c1} at {t1}.", "x{c1}"),
    ],
)
def test_a_placeholder_joined_to_its_neighbour_is_rejected(text, glued):
    assert problem(text, {"c1", "t1"}) == f"placeholder joined to the text beside it: {glued!r}"


@pytest.mark.parametrize("text", ["Margin {c1} at {t1}.", "At {t1}: margin {c1}, low.", "({c1}) at {t1}"])
def test_a_placeholder_next_to_punctuation_is_accepted(text):
    assert problem(text, {"c1", "t1"}) is None


def test_every_masked_template_passes_its_own_validation():
    store = store_with(envelopes())
    c = compose_parts("run-1", store)
    m = mask(c.templates, list(NARRATABLE), c.identifiers)
    for key in NARRATABLE:
        assert problem(m.texts[key], m.used(key)) is None, (key, m.texts[key])
