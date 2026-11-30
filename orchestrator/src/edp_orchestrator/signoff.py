"""Locked signed copies of a report (deck slide 77 "Signed copies are locked"; OD-61, OD-77).

Block 8 ends every report in a review stop with the flag ``SIGN_OFF_REQUIRED``. When a person
approves that stop, ``Orchestrator.review`` calls ``SignOff.sign`` before it records the decision:

1. The block that stopped renders the signed copy (``render_signed``; for the real block 8,
   ``edp_b8_report.signed``): the same report JSON and document metadata the draft was written from,
   with "Signed off by <reviewer> on <date>" in place of the draft line. ``reviewer`` is the text the
   person typed (a role); the wording is a placeholder pending OD-40.
2. The DOCX, the PDF and a manifest are written once to the run's dataset in the Data Fabric. The
   manifest holds the SHA-256 of the report JSON, the signed DOCX and PDF, the draft DOCX and PDF the
   reviewer saw, every input block 8 read (the documents the report cites) and the domain-pack files
   the solver used, with the reviewer text, the time (UTC) and the run id.
3. The three files are registered in the Data Catalogue under block 8 (kinds ``signed_docx``,
   ``signed_pdf``, ``signed_manifest``) with the report's source locators, which records them in
   the lineage tables and publishes ``catalogue.lineage.recorded``; the lineage export lists them
   with block 8's review (approve, reviewer, time).
4. The orchestrator keeps the manifest URI and its SHA-256 in the review entry of the checkpoint, a
   second record of the manifest beside the Fabric and the Catalogue.

Locked: a run is signed at most once. A second sign-off of the same run id is refused
(``SignOffError``), and so is a new run started under a run id that has a signed copy
(``Orchestrator.start``). Fabric commits never overwrite a file (``FabricStore``). ``verify``
recomputes every hash in the manifest from the stored bytes, and the manifest's own hash against
the checkpoint's record, and lists each mismatch: a changed file is reported, never repaired.

A rejection signs nothing. A sign-off that fails (no document metadata, an unreadable report, an
empty reviewer) raises ``SignOffError`` and the decision is not recorded: the run stays at review.

Not decided here (OD-77): whether signed copies must be PDF/A, who may sign (today anyone who can
reach the local console), promotion to the Fabric's ``final`` zone and branch protection when
lakeFS replaces the local adapter, and the signing wording (OD-40).
"""

import hashlib
import json
import re
import threading
from collections.abc import Sequence
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel

from edp_catalogue import Catalogue
from edp_catalogue.catalogue import ArtifactRecord
from edp_contracts import Artifact, Block, SourceLocator
from edp_fabric import FabricStore

SIGN_OFF_FLAG = "SIGN_OFF_REQUIRED"
SIGNED_DOCX = "signed_docx"
SIGNED_PDF = "signed_pdf"
SIGNED_MANIFEST = "signed_manifest"
SIGNED_KINDS = (SIGNED_DOCX, SIGNED_PDF, SIGNED_MANIFEST)
MANIFEST_VERSION = "signoff-manifest-0.1"
# Fabric file names (FabricStore.write prefixes the block name): b8_report.signed.docx, ...
NAMES = {SIGNED_DOCX: "signed.docx", SIGNED_PDF: "signed.pdf", SIGNED_MANIFEST: "signed.manifest.json"}


class SignOffError(ValueError):
    """A sign-off that is refused or cannot be written. Nothing is recorded for the decision."""


@runtime_checkable
class SignsReports(Protocol):
    """A block whose review stop is a sign-off renders its own signed copy (block 8)."""

    def render_signed(
        self, report_json: bytes, meta: dict[str, Any], reviewer: str, date: str
    ) -> tuple[bytes, bytes, str]:
        """(signed DOCX, signed PDF, the status line they print)."""
        ...


class HashedFile(BaseModel):
    uri: str
    sha256: str


class CitedInput(BaseModel):
    kind: str | None
    uri: str
    sha256: str | None  # None for a placeholder input (a stub or skipped block): no file to hash
    note: str | None = None


class Manifest(BaseModel):
    manifest_version: str = MANIFEST_VERSION
    run_id: str
    block: str
    block_version: str | None
    reviewer: str  # the text the person typed when approving (a role)
    signed_at: str  # ISO 8601, UTC
    status_line: str  # the line that replaced the draft line; placeholder wording pending OD-40
    report: HashedFile
    docx: HashedFile
    pdf: HashedFile
    draft_docx: HashedFile | None = None
    draft_pdf: HashedFile | None = None
    cited_inputs: list[CitedInput] = []
    domain_pack: dict[str, str] = {}  # name and the pack files' hashes recorded by the solver run


class SignedRecord(BaseModel):
    manifest_uri: str
    manifest_sha256: str
    manifest: Manifest


class Check(BaseModel):
    item: str
    uri: str | None = None
    expected: str | None = None
    actual: str | None = None
    ok: bool


class Verification(BaseModel):
    run_id: str
    signed: bool
    intact: bool
    manifest_uri: str | None = None
    manifest_sha256: str | None = None
    checks: list[Check] = []
    problems: list[str] = []


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class SignOff:
    def __init__(self, fabric: FabricStore, catalogue: Catalogue) -> None:
        self.fabric = fabric
        self.catalogue = catalogue
        self._lock = threading.Lock()

    # --- state ------------------------------------------------------------------------

    def records(self, run_id: str) -> dict[str, ArtifactRecord]:
        """The run's signed artifacts in the Data Catalogue, by kind (empty before sign-off)."""
        return {r.artifact.kind: r for r in self.catalogue.by_run(run_id) if r.artifact.kind in SIGNED_KINDS}

    def is_signed(self, run_id: str) -> bool:
        """True when the Catalogue lists a signed copy, or the run's Fabric dataset holds one (a
        Catalogue rebuilt or lost does not unlock a run)."""
        if self.records(run_id):
            return True
        # The dataset name FabricStore.write gives the run (ASCII letters, digits and ._- kept).
        dataset = "run-" + re.sub(r"[^A-Za-z0-9._-]", "_", run_id)
        try:
            files = self.fabric.latest("cleaned", dataset).files
        except KeyError:
            return False
        return any(n.endswith("." + NAMES[SIGNED_MANIFEST]) for n in files)

    def required(self, values: dict[str, Any]) -> bool:
        """Whether the run's current review stop is a sign-off (the stopped block's flags)."""
        results = values.get("results") or []
        if not results:
            return False
        return any(f.get("code") == SIGN_OFF_FLAG for f in results[-1].get("flags") or [])

    # --- sign -------------------------------------------------------------------------

    def sign(
        self, run_id: str, values: dict[str, Any], blocks: Sequence[Block], reviewer: str, at: str
    ) -> dict[str, str]:
        """Write the signed copy of the run's report once. Returns what the review entry keeps."""
        reviewer = " ".join(reviewer.split())
        if not reviewer:
            raise SignOffError("sign-off needs the reviewer (a role) typed by the person approving")
        result = (values.get("results") or [{}])[-1]
        name = result.get("block", "")
        block = next((b for b in blocks if b.name == name), None)
        if not isinstance(block, SignsReports):
            raise SignOffError(f"{name} asks for sign-off but cannot render a signed copy")
        meta = (result.get("metrics") or {}).get("document_meta")
        if not isinstance(meta, dict):
            raise SignOffError(
                f"{name} kept no document metadata for this run; run the drawing again to sign"
            )
        own = {a["artifact"]["kind"]: a for a in values.get("artifacts") or [] if a.get("block") == name}
        report = own.get("report")
        if report is None or not str(report["artifact"]["uri"]).startswith("fabric://"):
            raise SignOffError(f"{name} wrote no report for run {run_id}")
        report_art = Artifact.model_validate(report["artifact"])
        with self._lock:
            if self.is_signed(run_id):
                raise SignOffError(f"run {run_id} already has a signed copy; it is locked")
            report_bytes = self.fabric.read(report_art.uri)
            docx, pdf, status_line = block.render_signed(report_bytes, meta, reviewer, at[:10])
            docx_uri = self.fabric.write(run_id, name, NAMES[SIGNED_DOCX], docx)
            pdf_uri = self.fabric.write(run_id, name, NAMES[SIGNED_PDF], pdf)
            manifest = Manifest(
                run_id=run_id,
                block=name,
                block_version=result.get("version"),
                reviewer=reviewer,
                signed_at=at,
                status_line=status_line,
                report=HashedFile(uri=report_art.uri, sha256=sha256(report_bytes)),
                docx=HashedFile(uri=docx_uri, sha256=sha256(docx)),
                pdf=HashedFile(uri=pdf_uri, sha256=sha256(pdf)),
                draft_docx=self._hashed(own.get("docx")),
                draft_pdf=self._hashed(own.get("pdf")),
                cited_inputs=self._cited(result.get("inputs") or [], values.get("artifacts") or []),
                domain_pack={
                    k: str(meta[k])
                    for k in ("domain_pack", "materials_sha256", "load_cases_sha256")
                    if k in meta
                },
            )
            raw = (json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True) + "\n").encode()
            manifest_uri = self.fabric.write(run_id, name, NAMES[SIGNED_MANIFEST], raw)
            version = result.get("version") or getattr(block, "version", "")
            sources: list[SourceLocator] = report_art.sources
            for kind, uri, schema in (
                (SIGNED_DOCX, docx_uri, "file"),
                (SIGNED_PDF, pdf_uri, "file"),
                (SIGNED_MANIFEST, manifest_uri, MANIFEST_VERSION),
            ):
                art = Artifact(kind=kind, uri=uri, schema_version=schema, sources=sources)
                self.catalogue.register(run_id, name, version, art)
        return {"manifest_uri": manifest_uri, "manifest_sha256": sha256(raw)}

    def _hashed(self, entry: dict[str, Any] | None) -> HashedFile | None:
        if entry is None:
            return None
        uri = str(entry["artifact"]["uri"])
        if not uri.startswith("fabric://"):
            return None
        return HashedFile(uri=uri, sha256=sha256(self.fabric.read(uri)))

    def _cited(self, uris: list[str], artifacts: list[dict[str, Any]]) -> list[CitedInput]:
        kinds = {a["artifact"]["uri"]: a["artifact"]["kind"] for a in artifacts}
        out = []
        for uri in uris:
            if uri.startswith("fabric://"):
                out.append(CitedInput(kind=kinds.get(uri), uri=uri, sha256=sha256(self.fabric.read(uri))))
            else:
                out.append(CitedInput(kind=kinds.get(uri), uri=uri, sha256=None, note="placeholder; no file"))
        return out

    # --- read and verify --------------------------------------------------------------

    def signed(self, run_id: str) -> SignedRecord | None:
        rec = self.records(run_id).get(SIGNED_MANIFEST)
        if rec is None:
            return None
        raw = self.fabric.read(rec.artifact.uri)
        return SignedRecord(
            manifest_uri=rec.artifact.uri,
            manifest_sha256=sha256(raw),
            manifest=Manifest.model_validate_json(raw),
        )

    def signed_file(
        self, run_id: str, which: Literal["docx", "pdf"], recorded_manifest_sha256: str | None = None
    ) -> bytes | None:
        """The signed DOCX or PDF, only when its bytes still match the manifest and the manifest
        still matches ``recorded_manifest_sha256`` (the hash kept in the checkpoint's review entry,
        ``Orchestrator.signed_record``); ``SignOffError`` otherwise (a changed signed copy, or a
        manifest rewritten to match a changed copy, is never served as signed)."""
        try:
            record = self.signed(run_id)
        except (OSError, ValueError) as exc:
            raise SignOffError(f"the sign-off manifest of run {run_id} is unreadable") from exc
        if record is None:
            return None
        if recorded_manifest_sha256 is not None and record.manifest_sha256 != recorded_manifest_sha256:
            raise SignOffError(f"the sign-off manifest of run {run_id} does not match the checkpoint record")
        if record.manifest.run_id != run_id:
            raise SignOffError(f"the sign-off manifest of run {run_id} names run {record.manifest.run_id}")
        entry = record.manifest.docx if which == "docx" else record.manifest.pdf
        try:
            data = self.fabric.read(entry.uri)
        except (OSError, ValueError) as exc:
            raise SignOffError(f"the signed {which.upper()} of run {run_id} is missing") from exc
        if sha256(data) != entry.sha256:
            raise SignOffError(f"the signed {which.upper()} of run {run_id} does not match its manifest")
        return data

    def verify(self, run_id: str, recorded_manifest_sha256: str | None = None) -> Verification:
        """Recompute every hash of the signed copy. ``recorded_manifest_sha256`` is the manifest
        hash the orchestrator kept in the review entry (``Orchestrator.signed_record``)."""
        rec = self.records(run_id).get(SIGNED_MANIFEST)
        if rec is None:
            return Verification(run_id=run_id, signed=False, intact=False, problems=["not signed off"])
        out = Verification(run_id=run_id, signed=True, intact=True, manifest_uri=rec.artifact.uri)
        try:
            raw = self.fabric.read(rec.artifact.uri)
        except (OSError, ValueError) as exc:
            out.intact = False
            out.problems.append(f"manifest unreadable: {type(exc).__name__}")
            return out
        out.manifest_sha256 = sha256(raw)
        if recorded_manifest_sha256 is not None:
            self._check(out, "manifest", rec.artifact.uri, recorded_manifest_sha256, out.manifest_sha256)
        try:
            manifest = Manifest.model_validate_json(raw)
        except ValueError:
            out.intact = False
            out.problems.append("manifest is not a sign-off manifest")
            return out
        if manifest.run_id != run_id:
            out.intact = False
            out.problems.append(f"manifest names run {manifest.run_id}, not {run_id}")
        listed = self.records(run_id)
        for kind, entry in ((SIGNED_DOCX, manifest.docx), (SIGNED_PDF, manifest.pdf)):
            if kind in listed and listed[kind].artifact.uri != entry.uri:
                out.intact = False
                out.problems.append(f"{kind}: the Catalogue and the manifest name different files")
        files: list[tuple[str, HashedFile | None]] = [
            ("report", manifest.report),
            ("signed docx", manifest.docx),
            ("signed pdf", manifest.pdf),
            ("draft docx", manifest.draft_docx),
            ("draft pdf", manifest.draft_pdf),
        ]
        files += [
            (f"input {c.kind or c.uri}", HashedFile(uri=c.uri, sha256=c.sha256))
            for c in manifest.cited_inputs
            if c.sha256 is not None
        ]
        for item, hashed in files:
            if hashed is None:
                continue
            try:
                actual: str | None = sha256(self.fabric.read(hashed.uri))
            except (OSError, ValueError):
                actual = None
            self._check(out, item, hashed.uri, hashed.sha256, actual)
        return out

    @staticmethod
    def _check(out: Verification, item: str, uri: str, expected: str, actual: str | None) -> None:
        ok = actual == expected
        out.checks.append(Check(item=item, uri=uri, expected=expected, actual=actual, ok=ok))
        if not ok:
            out.intact = False
            out.problems.append(f"{item}: " + ("missing" if actual is None else "hash differs (changed)"))
