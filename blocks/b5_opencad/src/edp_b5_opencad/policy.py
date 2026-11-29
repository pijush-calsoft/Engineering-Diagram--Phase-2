"""Static check of a generated script before it runs (plan Phase 6 hardening: "sandbox escape in
generated code"; docs/security/r1-security-review.md finding 4).

The check reads the script's syntax tree and refuses it before any process starts when it:

- imports anything but the modules the templates need (``ALLOWED_IMPORTS``), imports a submodule,
  uses a relative import or ``from ... import *``;
- names a builtin or module that opens a way out of the script (``REFUSED_NAMES``: ``open``,
  ``exec``, ``eval``, ``os``, ``subprocess``, ``socket`` and the like) or any name that starts with
  two underscores (``__import__``, ``__builtins__``);
- reads an attribute that starts with an underscore (``__class__``, ``__globals__``,
  ``__subclasses__``), one in ``REFUSED_ATTRIBUTES`` (frame and generator internals, CadQuery
  submodules such as ``cqgi`` that run code or ``exporters`` that write files, ``format``), or one
  that starts with ``export`` or ``import`` (CadQuery's file readers and writers);
- uses a ``match`` statement at all: a class pattern (``case object(__globals__=g)``) reads
  attributes by name through ``MatchClass.kwd_attrs``, outside any ``Attribute`` node, and the
  templates never use ``match`` (security review finding 4, reopened 2026-11-27);
- writes a string constant that starts with two underscores (``g["__builtins__"]``): a dunder
  lookup by key, defence in depth behind the name and attribute rules.

It is one layer, not a sandbox. A static check of Python is known to be incomplete: what it
refuses is a deny list over what CadQuery and the standard library offer today, so the separate
process, its minimal environment, the time limit on the whole process tree and the independent
STEP check (``block.py``) stay in place behind it. File and network isolation need an operating
system sandbox (container or AppContainer), out of POC scope (OD-21, OD-67).

The lists are block settings drawn from the two templates (block 4: ``plate``, ``bracket``), not
plan values. The plan's LLM code path is not built yet (Phase 4); if it needs more, widen the
allow list here deliberately.
"""

import ast

# Modules the templates import (block 4 ``render_plate``: cadquery; ``render_bracket``: cadquery, math).
ALLOWED_IMPORTS = frozenset({"cadquery", "math"})

# Builtins and module names that reach outside the script: code execution, files, processes,
# network, introspection that leads to the builtins or another module's globals.
REFUSED_NAMES = frozenset(
    {
        "breakpoint",
        "builtins",
        "compile",
        "ctypes",
        "delattr",
        "dir",
        "eval",
        "exec",
        "getattr",
        "globals",
        "help",
        "importlib",
        "input",
        "io",
        "locals",
        "memoryview",
        "multiprocessing",
        "open",
        "os",
        "pathlib",
        "pickle",
        "setattr",
        "shutil",
        "signal",
        "socket",
        "subprocess",
        "sys",
        "threading",
        "vars",
    }
)

# Attributes refused besides the underscore, ``export*`` and ``import*`` rules.
REFUSED_ATTRIBUTES = REFUSED_NAMES | frozenset(
    {
        # frames, code and tracebacks: f_globals leads to __builtins__ without a dunder
        "ag_code",
        "ag_frame",
        "cr_code",
        "cr_frame",
        "f_back",
        "f_builtins",
        "f_code",
        "f_globals",
        "f_locals",
        "gi_code",
        "gi_frame",
        "gi_yieldfrom",
        "tb_frame",
        "tb_next",
        "mro",
        # str.format reads attributes named inside the format string, dunders included
        "format",
        "format_map",
        # CadQuery submodules (their globals hold os and the like) and file I/O on its classes
        "assembly",
        "cq",
        "cqgi",
        "exporters",
        "hull",
        "importers",
        "load",
        "occ_impl",
        "plugins",
        "save",
        "selectors",
        "sketch",
        "types",
        "units",
        "utils",
        "vis",
    }
)

_FILE_IO_PREFIXES = ("export", "import")


def _name_problem(name: str) -> str | None:
    if name.startswith("__"):
        return f"name {name!r} (double underscore)"
    if name in REFUSED_NAMES:
        return f"name {name!r}"
    return None


def _attribute_problem(attr: str) -> str | None:
    if attr.startswith("_"):
        return f"attribute {attr!r} (underscore)"
    if attr in REFUSED_ATTRIBUTES:
        return f"attribute {attr!r}"
    if attr.lower().startswith(_FILE_IO_PREFIXES):
        return f"attribute {attr!r} (file import or export)"
    return None


def _import_problems(node: ast.Import | ast.ImportFrom) -> list[str]:
    allowed = ", ".join(sorted(ALLOWED_IMPORTS))
    if isinstance(node, ast.Import):
        return [
            f"import of {a.name!r} (allowed: {allowed})" for a in node.names if a.name not in ALLOWED_IMPORTS
        ]
    if node.level or node.module not in ALLOWED_IMPORTS:
        source = "." * node.level + (node.module or "")
        return [f"import from {source!r} (allowed: {allowed})"]
    out = []
    for a in node.names:
        if a.name == "*":
            out.append(f"'from {node.module} import *' (name the imports)")
        elif problem := (_name_problem(a.name) or _attribute_problem(a.name)):
            out.append(f"import of {problem} from {node.module!r}")
    return out


def violations(code: str) -> list[str]:
    """Why the script may not run, one entry per finding with its line; empty when it may run."""
    try:
        tree = ast.parse(code, filename="script.py")
    except SyntaxError as exc:
        return [f"line {exc.lineno}: syntax error: {exc.msg}"]
    found: list[str] = []
    for node in ast.walk(tree):
        line = getattr(node, "lineno", "?")
        problems: list[str] = []
        if isinstance(node, ast.Match):
            # Refused outright: class patterns read attributes by name (kwd_attrs) and capture
            # patterns bind names (MatchAs, MatchStar, MatchMapping.rest); no template uses match.
            problems = ["'match' statement (not used by the templates; class patterns read attributes)"]
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("__"):
            problems = [f"string {node.value!r} (double underscore: lookup by key)"]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            problems = _import_problems(node)
        elif isinstance(node, ast.Attribute):
            problems = [p for p in [_attribute_problem(node.attr)] if p]
        elif isinstance(node, ast.alias):  # the imported name is checked with its import above
            problems = [p for p in [_name_problem(node.asname or "")] if p]
        else:
            # Every other identifier: names, definitions, arguments, keywords, globals, match captures.
            names: list[str] = []
            for field in ("id", "name", "arg", "rest"):
                value = getattr(node, field, None)
                if isinstance(value, str):
                    names.append(value)
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                names += node.names
            problems = [p for p in map(_name_problem, names) if p]
        found += [f"line {line}: {p}" for p in problems]
    return found
