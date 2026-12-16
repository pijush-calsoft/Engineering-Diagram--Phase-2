"""Domain knowledge (stage D5): the pack's rule base, checked against the pack and applied to a plan.

``knowledge.json`` describes, without holding any value itself:

- the **room types**: their plain names, and whether each is habitable, private, wet and how it is lit;
- the **rules**: each family's title, category, what it applies to, quantity, unit, comparison, reason,
  clause (empty until a code is chosen, OD-80) and reference;
- the **settings**: every value in the pack's other files, with its unit, meaning and the stages using it;
- the **relations** between files that must hold: a drawn door at least the least door width, the storey
  height less the slab at least the clear height, the type lists of different files agreeing.

``domain_knowledge`` resolves it for a plan (each rule with its value and the parts it applies to) and
lists what does not fit: a value nothing describes, a description of a value that is missing, a unit that
does not match a key's name, an unknown room type, a relation that does not hold. See
``edp_contracts.artifacts.domain_knowledge``.
"""

import ast
import operator
import re
from typing import Any

from edp_contracts import SourceLocator
from edp_contracts.artifacts.domain_knowledge import (
    CodeStatus,
    DomainKnowledge,
    KnowledgeIssue,
    KnowledgeRule,
    PackFile,
    Relation,
    RoomTypeInfo,
    Setting,
)
from edp_contracts.artifacts.floor_plan import FloorPlan
from edp_floorplan.components import level_id
from edp_floorplan.pack import PackError, PackJson, load_json, packs_root

KNOWLEDGE_FILE = "knowledge.json"
REF = re.compile(r"([a-z_]+\.json):([A-Za-z0-9_.{}]+)")
# The unit a key's name promises, longest suffix first.
SUFFIX_UNITS = [
    ("_kN_m3", "kN/m3"),
    ("_kN_m2", "kN/m2"),
    ("_MPa", "MPa"),
    ("_mm", "mm"),
    ("_m2", "m2"),
    ("_m", "m"),
    ("_s", "s"),
    ("_days", "days"),
]
OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}
CMP = {
    ast.GtE: (operator.ge, "≥"),
    ast.LtE: (operator.le, "≤"),
    ast.Eq: (operator.eq, "="),
    ast.Gt: (operator.gt, ">"),
    ast.Lt: (operator.lt, "<"),
}
TOL = 1e-9


def unit_of_key(key: str) -> str | None:
    last = key.rsplit(".", 1)[-1]
    for suffix, unit in SUFFIX_UNITS:
        if last.endswith(suffix):
            return unit
    return None


def _fmt(v: float) -> str:
    return f"{v:g}"


class Pack:
    """The pack's files, read once, and the values they hold by ``file:path``."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.knowledge = load_json(name, KNOWLEDGE_FILE)
        self.files: dict[str, PackJson | None] = {}

    def file(self, filename: str) -> PackJson | None:
        if filename not in self.files:
            try:
                self.files[filename] = load_json(self.name, filename)
            except PackError:
                self.files[filename] = None
        return self.files[filename]

    def get(self, ref: str) -> tuple[bool, Any]:
        filename, path = ref.split(":", 1)
        pj = self.file(filename)
        if pj is None:
            return False, None
        node: Any = pj.data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return False, None
            node = node[part]
        return True, node

    def locator(self, ref: str) -> SourceLocator | None:
        filename, path = ref.split(":", 1)
        pj = self.file(filename)
        return pj.locator(path) if pj else None

    def all_files(self) -> list[str]:
        root = packs_root() / self.name
        return sorted(p.name for p in root.glob("*.json") if p.name != KNOWLEDGE_FILE)


def _leaves(node: Any, path: str = "") -> list[tuple[str, Any]]:
    """Every value a setting has to describe: numbers, switches and lists of numbers or room types."""
    out: list[tuple[str, Any]] = []
    if isinstance(node, dict):
        for k, v in node.items():
            if k in {"pack", "file", "illustrative", "status"}:
                continue
            out += _leaves(v, f"{path}.{k}" if path else k)
    elif isinstance(node, bool | int | float):
        out.append((path, node))
    elif isinstance(node, list) and node and all(isinstance(x, int | float) for x in node):
        out.append((path, node))
    return out


class _Resolve:
    def __init__(self, pack: Pack, plan: FloorPlan | None) -> None:
        self.pack, self.plan = pack, plan
        self.kb = pack.knowledge.data
        self.issues: list[KnowledgeIssue] = []
        self.types: dict[str, dict] = self.kb.get("room_types") or {}

    def issue(self, code: str, message: str, at: str | None = None) -> None:
        self.issues.append(KnowledgeIssue(code=code, message=message, at=at))

    def known_type(self, t: str, where: str) -> None:
        if t not in self.types:
            self.issue("UNKNOWN_ROOM_TYPE", f"{where} names a room type the pack does not know: {t}", where)

    # --- rules ---------------------------------------------------------------------------------

    def parts(self, applies_to: str, types: set[str] | None) -> list[str]:
        plan = self.plan
        if plan is None:
            return []
        if applies_to == "room":
            return [r.id for r in plan.rooms if types is None or r.type in types]
        if applies_to in {"door", "entrance"}:
            return [o.id for o in plan.openings if o.kind == applies_to]
        if applies_to == "level":
            return [level_id(lv.index) for lv in plan.levels]
        return []

    def rules(self) -> list[KnowledgeRule]:
        out: list[KnowledgeRule] = []
        rules_file = self.pack.file("rules.json")
        table = (rules_file.data.get("rules") if rules_file else None) or {}
        described: set[str] = set()
        for spec in self.kb.get("rules") or []:
            fam = spec["id"]
            described.add(fam)
            base = {
                k: spec.get(k)
                for k in (
                    "title",
                    "category",
                    "applies_to",
                    "quantity",
                    "unit",
                    "comparison",
                    "why",
                    "clause",
                    "reference",
                )
            }
            expected = unit_of_key(fam)
            if expected and spec.get("unit") != expected:
                self.issue(
                    "UNIT_MISMATCH", f"Rule {fam} is in {spec.get('unit')}, its name says {expected}", fam
                )
            if spec.get("per_type"):
                values = table.get(fam)
                if not isinstance(values, dict):
                    self.issue("RULE_NO_VALUE", f"rules.json has no values for {fam}", fam)
                    continue
                for t, v in values.items():
                    self.known_type(t, f"rules.json:rules.{fam}")
                    out.append(
                        KnowledgeRule(
                            id=f"{fam}.{t}",
                            family=fam,
                            room_type=t,
                            value=float(v),
                            parts=self.parts(spec["applies_to"], {t}),
                            source=self.pack.locator(f"rules.json:rules.{fam}.{t}"),
                            **base,
                        )
                    )
                continue
            types: set[str] | None = None
            if spec.get("types_from"):
                found, listed = self.pack.get(spec["types_from"])
                types = set(listed) if found and isinstance(listed, list) else set()
            value: float | None = None
            source: SourceLocator | None = self.pack.knowledge.locator(f"rules[{fam}]")
            if spec.get("comparison") != "exists":
                if fam not in table:
                    self.issue("RULE_NO_VALUE", f"rules.json has no value for {fam}", fam)
                else:
                    value = float(table[fam])
                    source = self.pack.locator(f"rules.json:rules.{fam}")
            out.append(
                KnowledgeRule(
                    id=fam,
                    family=fam,
                    value=value,
                    parts=self.parts(spec["applies_to"], types),
                    source=source,
                    **base,
                )
            )
        # A value in rules.json that no rule and no setting describes.
        set_ats = {s["at"] for s in self.kb.get("settings") or []}
        for key in table:
            if key not in described and f"rules.json:rules.{key}" not in set_ats:
                self.issue(
                    "RULE_UNDESCRIBED", f"rules.json has {key}, which no rule describes", f"rules.{key}"
                )
        return out

    # --- settings --------------------------------------------------------------------------------

    def settings(self) -> list[Setting]:
        out: list[Setting] = []
        for spec in self.kb.get("settings") or []:
            at = spec["at"]
            found, value = self.pack.get(at)
            if not found:
                self.issue("SETTING_MISSING", f"{at} is described but not in the pack", at)
                continue
            expected = unit_of_key(at)
            if expected and spec.get("unit") != expected:
                self.issue(
                    "UNIT_MISMATCH", f"{at} is described in {spec.get('unit')}, its name says {expected}", at
                )
            if spec.get("unit") == "room types" and isinstance(value, list):
                for t in value:
                    self.known_type(t, at)
            if spec.get("each") and isinstance(value, dict) and at.endswith("default_area_m2"):
                for t in value:
                    self.known_type(t, at)
            out.append(
                Setting(
                    at=at,
                    value=value,
                    unit=spec["unit"],
                    means=spec["means"],
                    used_by=spec.get("used_by") or [],
                    reference=spec.get("reference"),
                    source=self.pack.locator(at),
                )
            )
        # Every value in the pack's files is described by a setting (or, in rules.json, a rule).
        prefixes = [s["at"] for s in self.kb.get("settings") or []]
        for filename in self.pack.all_files():
            pj = self.pack.file(filename)
            if pj is None:
                continue
            for path, _ in _leaves(pj.data):
                ref = f"{filename}:{path}"
                if any(ref == p or ref.startswith(p + ".") for p in prefixes):
                    continue
                if filename == "rules.json" and path.startswith("rules."):  # rules are checked above
                    continue
                self.issue(
                    "SETTING_UNDESCRIBED", f"{ref} has a value that knowledge.json does not describe", ref
                )
        return out

    # --- relations -------------------------------------------------------------------------------

    def evaluate(self, expression: str) -> tuple[bool | None, str, str]:
        names: dict[str, float] = {}
        missing: list[str] = []

        def sub(m: re.Match) -> str:
            ref = m.group(0)
            found, v = self.pack.get(ref)
            if not found or not isinstance(v, int | float) or isinstance(v, bool):
                missing.append(ref)
                v = 0.0
            name = f"v{len(names)}"
            names[name] = float(v)
            return name

        code = REF.sub(sub, expression)
        if missing:
            return None, "", f"missing: {', '.join(missing)}"
        tree = ast.parse(code, mode="eval").body
        if not isinstance(tree, ast.Compare) or len(tree.ops) != 1 or type(tree.ops[0]) not in CMP:
            return None, "", "not a single comparison"

        def val(n: ast.AST) -> float:
            if isinstance(n, ast.Constant) and isinstance(n.value, int | float):
                return float(n.value)
            if isinstance(n, ast.Name) and n.id in names:
                return names[n.id]
            if isinstance(n, ast.BinOp) and type(n.op) in OPS:
                return float(OPS[type(n.op)](val(n.left), val(n.right)))
            raise ValueError(f"not allowed in a relation: {ast.dump(n)}")

        fn, sign = CMP[type(tree.ops[0])]
        left, right = val(tree.left), val(tree.comparators[0])
        if sign == "=":
            ok = abs(left - right) <= TOL
        elif sign == "≥":
            ok = left >= right - TOL
        else:
            ok = bool(fn(left, right))
        return ok, f"{_fmt(left)} {sign} {_fmt(right)}", ""

    def derived(self, rule: str) -> set[str]:
        if rule.startswith("daylight == "):
            want = rule.split("== ", 1)[1]
            return {t for t, info in self.types.items() if info.get("daylight") == want}
        return {t for t, info in self.types.items() if info.get(rule)}

    def relations(self) -> list[Relation]:
        out: list[Relation] = []
        for spec in self.kb.get("relations") or []:
            rid, why = spec["id"], spec.get("why", "")
            if "same" in spec:
                sets: dict[str, set[str]] = {}
                for ref in spec["same"]:
                    found, v = self.pack.get(ref)
                    sets[ref] = set(v) if found and isinstance(v, list) else set()
                want = self.derived(spec["derived"]) if spec.get("derived") else next(iter(sets.values()))
                odd = {ref: s for ref, s in sets.items() if s != want}
                detail = "; ".join(
                    f"{ref} {'adds ' + ', '.join(sorted(s - want)) if s - want else ''}"
                    f"{' and ' if s - want and want - s else ''}"
                    f"{'lacks ' + ', '.join(sorted(want - s)) if want - s else ''}"
                    for ref, s in odd.items()
                )
                out.append(
                    Relation(
                        id=rid,
                        expression=" = ".join([*spec["same"], f"room types where {spec.get('derived')}"]),
                        statement=", ".join(sorted(want)) or "none",
                        holds=not odd,
                        why=why,
                        detail=detail,
                    )
                )
                continue
            exprs = [(rid, spec["holds"])]
            if spec.get("for_each"):
                found, keys = self.pack.get(spec["for_each"])
                exprs = [(f"{rid}.{k}", spec["holds"].replace("{type}", k)) for k in (keys if found else {})]
            for eid, expr in exprs:
                try:
                    holds, statement, detail = self.evaluate(expr)
                except (ValueError, SyntaxError, ZeroDivisionError) as exc:
                    holds, statement, detail = None, "", str(exc)
                out.append(
                    Relation(
                        id=eid, expression=expr, statement=statement, holds=holds, why=why, detail=detail
                    )
                )
        for r in out:
            if r.holds is False:
                self.issue(
                    "RELATION_BROKEN",
                    f"{r.why}: {r.statement or r.expression} does not hold"
                    + (f" ({r.detail})" if r.detail else ""),
                    r.id,
                )
            elif r.holds is None:
                self.issue("RELATION_UNCHECKED", f"{r.id} could not be worked out: {r.detail}", r.id)
        return out

    def room_types(self, rules: list[KnowledgeRule]) -> list[RoomTypeInfo]:
        out = []
        for t, info in self.types.items():
            applies = [
                r.id for r in rules if r.applies_to == "room" and (r.room_type == t or r.room_type is None)
            ]
            # A rule over listed types (daylight, private bedrooms) applies only to the types listed.
            excluded: list[str] = []
            for spec in self.kb.get("rules") or []:
                if spec.get("types_from"):
                    found, v = self.pack.get(spec["types_from"])
                    if not (found and isinstance(v, list) and t in v):
                        excluded.append(spec["id"])
            out.append(
                RoomTypeInfo(
                    type=t,
                    name=info.get("name", t),
                    habitable=bool(info.get("habitable")),
                    private=bool(info.get("private")),
                    wet=bool(info.get("wet")),
                    daylight=str(info.get("daylight", "none")),
                    rules=[a for a in applies if a not in excluded],
                )
            )
            if info.get("habitable") and not any(a.startswith("min_area_m2.") for a in applies):
                self.issue(
                    "ROOM_TYPE_UNRULED", f"{info.get('name', t)} is habitable but has no least area", t
                )
        return out


def load_pack(name: str) -> Pack:
    """The pack with its ``knowledge.json``; ``PackError`` when the pack has none."""
    return Pack(name)


def domain_knowledge(
    pack: Pack, plan: FloorPlan | None = None, plan_uri: str | None = None
) -> DomainKnowledge:
    r = _Resolve(pack, plan)
    rules = r.rules()
    settings = r.settings()
    relations = r.relations()
    types = r.room_types(rules)
    code = pack.knowledge.data.get("code") or {}
    files = [PackFile(file=KNOWLEDGE_FILE, sha256=pack.knowledge.sha256)] + [
        PackFile(file=f, sha256=pj.sha256) for f in pack.all_files() if (pj := pack.file(f)) is not None
    ]
    return DomainKnowledge(
        plan_uri=plan_uri,
        pack=pack.name,
        illustrative=bool(pack.knowledge.data.get("illustrative", True)),
        files=files,
        code=CodeStatus(
            name=code.get("name"),
            status=str(code.get("status", "unknown")),
            decision=code.get("decision"),
            note=str(code.get("note", "")),
        ),
        room_types=types,
        rules=rules,
        settings=settings,
        relations=relations,
        issues=r.issues,
        sources=[pack.knowledge.locator()],
    )


def rule_for(dk: DomainKnowledge | None, rule_id: str) -> KnowledgeRule | None:
    if dk is None:
        return None
    return next((r for r in dk.rules if r.id == rule_id), None)


def summary(dk: DomainKnowledge) -> dict:
    return {
        "rules": len(dk.rules),
        "settings": len(dk.settings),
        "relations": len(dk.relations),
        "relations_holding": sum(1 for r in dk.relations if r.holds),
        "issues": len(dk.issues),
        "code": dk.code.status,
    }
