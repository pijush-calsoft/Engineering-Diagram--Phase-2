"""Code_Aster connector: the same mesh, material and loads as the CalculiX connector, solved by Code_Aster.

Code_Aster is GPL-3.0 (conda-forge ``code-aster``: GPL-3.0-only AND CECILL-C AND Apache-2.0 AND
LGPL-3.0-only), so it runs only as a separate process (plan §9; OD-21: no containers), through the
build's own entry point ``run_aster`` and an ``.export`` file. Nothing here imports ``code_aster``.

Found through a setting, like CalculiX (setup guide §3a):

- ``EDP_CODE_ASTER``: the conda environment that holds Code_Aster (the folder with ``Library``), or
  ``tools/conda-aster``.

Study (OD-74, starting values, not plan values): the Gmsh C3D10 mesh is written in Code_Aster's own
text mesh format (``LIRE_MAILLAGE(FORMAT="ASTER")``) as ``TETRA10`` cells; 3D mechanics
(``MODELISATION="3D"``), linear elastic material, ``MECA_STATIQUE`` with the MUMPS direct solver.
Von Mises stress is read at the integration points (``SIEQ_ELGA``, component ``VMIS``) and
displacement at the nodes (``DEPL``), as the CalculiX connector does.

The study writes its numbers to a JSON file next to the job; this process reads only that file.
"""

import json
import math
import os
import tempfile
from collections import defaultdict
from pathlib import Path

from edp_b6_solvers import process
from edp_b6_solvers.calculix import REPO_TOOLS, Mesh, Results, SolverUnavailableError

# Gmsh/CalculiX C3D10 -> Code_Aster TETRA10. Code_Aster (like MED) orients a tetrahedron the other way
# round from Abaqus/CalculiX, so corners 2 and 3 swap, and the mid-edge nodes follow their edges:
# Aster edges (1-2, 2-3, 3-1, 1-4, 2-4, 3-4) are CalculiX edges (1-3, 3-2, 2-1, 1-4, 3-4, 2-4).
TETRA10_ORDER = [0, 2, 1, 3, 6, 5, 4, 7, 9, 8]

# Job limits passed to run_aster (OD-74, starting values). The wall-clock timeout of the process is
# the caller's ``timeout``; Code_Aster's own limit is set a little above it so the process timeout
# governs and the study is never cut short by Code_Aster first.
MEMORY_LIMIT_MB = 4096


def aster_prefix() -> Path | None:
    """The conda environment that holds Code_Aster, or None when it is not installed."""
    env = os.environ.get("EDP_CODE_ASTER", "").strip()
    root = Path(env) if env else REPO_TOOLS / "conda-aster"
    return root if _run_aster(root).is_file() else None


def _run_aster(prefix: Path) -> Path:
    return prefix / "Library" / "bin" / "run_aster.bat" if os.name == "nt" else prefix / "bin" / "run_aster"


def _aster_env(prefix: Path) -> dict[str, str]:
    """What conda activation would set: run_aster.bat reads CONDA_PREFIX and needs the DLL folders on PATH."""
    env = dict(os.environ)
    env["CONDA_PREFIX"] = str(prefix)
    folders = [
        prefix,
        prefix / "Library" / "bin",
        prefix / "Scripts",
        prefix / "Library" / "mingw-w64" / "bin",
    ]
    if os.name != "nt":
        folders = [prefix / "bin"]
    env["PATH"] = os.pathsep.join([str(p) for p in folders] + [env.get("PATH", "")])
    env["PYTHONIOENCODING"] = "UTF-8"
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    return env


def write_mail(mesh: Mesh, groups: dict[str, list[int]]) -> str:
    """The mesh in Code_Aster's text format: nodes ``N<id>``, cells ``E<id>`` (TETRA10), node groups."""
    out = ["TITRE", "EDP block 6 mesh", "FINSF", "COOR_3D"]
    out += [f"N{n} {x:.12g} {y:.12g} {z:.12g}" for n, (x, y, z) in sorted(mesh.nodes.items())]
    out += ["FINSF", "TETRA10"]
    for e in mesh.elements:
        conn = e[1:]
        out.append(f"E{e[0]} " + " ".join(f"N{conn[k]}" for k in TETRA10_ORDER))
    out.append("FINSF")
    for name, ids in groups.items():
        out += ["GROUP_NO", name]
        out += [" ".join(f"N{i}" for i in ids[k : k + 8]) for k in range(0, len(ids), 8)]
        out.append("FINSF")
    out.append("FIN")
    return "\n".join(out) + "\n"


def _load_groups(loads: dict[int, tuple[float, float, float]]) -> dict[tuple[float, float, float], list[int]]:
    """Nodes with the same nodal force share one FORCE_NODALE group (block 6 loads are equal forces)."""
    groups: dict[tuple[float, float, float], list[int]] = defaultdict(list)
    for n, f in sorted(loads.items()):
        if any(f):
            groups[f].append(n)
    return groups


def write_comm(E: float, nu: float, force_groups: dict[str, tuple[float, float, float]]) -> str:
    """A linear static Code_Aster study: units mm, N, MPa. It writes its results as JSON to the path in
    ``EDP_ASTER_OUT`` (run_aster runs the study in a folder of its own, so the path comes from outside)."""
    forces = ",\n        ".join(
        f'_F(GROUP_NO="{g}", FX={fx!r}, FY={fy!r}, FZ={fz!r})' for g, (fx, fy, fz) in force_groups.items()
    )
    return f"""# EDP block 6 linear static run (generated; Code_Aster study)
import json
import os

DEBUT(LANG="EN")
mesh = LIRE_MAILLAGE(FORMAT="ASTER", UNITE=20)
model = AFFE_MODELE(MAILLAGE=mesh, AFFE=_F(TOUT="OUI", PHENOMENE="MECANIQUE", MODELISATION="3D"))
steel = DEFI_MATERIAU(ELAS=_F(E={E!r}, NU={nu!r}))
mat = AFFE_MATERIAU(MAILLAGE=mesh, AFFE=_F(TOUT="OUI", MATER=steel))
fix = AFFE_CHAR_MECA(MODELE=model, DDL_IMPO=_F(GROUP_NO="NFIX", DX=0.0, DY=0.0, DZ=0.0))
load = AFFE_CHAR_MECA(
    MODELE=model,
    FORCE_NODALE=(
        {forces},
    ),
)
resu = MECA_STATIQUE(
    MODELE=model,
    CHAM_MATER=mat,
    EXCIT=(_F(CHARGE=fix), _F(CHARGE=load)),
    SOLVEUR=_F(METHODE="MUMPS"),
)
resu = CALC_CHAMP(reuse=resu, RESULTAT=resu, CONTRAINTE="SIGM_ELGA", CRITERES="SIEQ_ELGA")
tu = CREA_TABLE(RESU=_F(RESULTAT=resu, NOM_CHAM="DEPL", NOM_CMP=("DX", "DY", "DZ"), TOUT="OUI"))
ts = CREA_TABLE(RESU=_F(RESULTAT=resu, NOM_CHAM="SIEQ_ELGA", NOM_CMP="VMIS", TOUT="OUI"))
u = tu.EXTR_TABLE().values()
s = ts.EXTR_TABLE().values()
with open(os.environ["EDP_ASTER_OUT"], "w", encoding="utf-8") as f:
    json.dump({{"node": u["NOEUD"], "dx": u["DX"], "dy": u["DY"], "dz": u["DZ"],
               "cell": s["MAILLE"], "vmis": s["VMIS"]}}, f)
FIN()
"""


def write_export(timeout: float) -> str:
    """The run_aster job file: study, mesh on unit 20, message file on unit 6 (all in the job folder)."""
    return (
        "\n".join(
            [
                f"P time_limit {int(timeout) + 60}",
                f"P memory_limit {MEMORY_LIMIT_MB}",
                "P ncpus 1",
                "P mpi_nbcpu 1",
                "P mpi_nbnoeud 1",
                "F comm job.comm D 1",
                "F mail job.mail D 20",
                "F mess job.mess R 6",
            ]
        )
        + "\n"
    )


def _ident(name: object, ids: list[int]) -> int:
    """Block 6 id of a node or cell named in a Code_Aster table.

    Code_Aster 18 names them by their 1-based position in the mesh file (``"12"``), not by the names
    written there (measured 2026-11-30: a one-cell mesh with cell ``E7`` comes back as ``"1"``), so a
    number maps through ``ids``, the file order. A name (``N12``, ``E12``) is read as the id itself.
    """
    text = str(name).strip()
    return int(text[1:]) if text[:1].isalpha() else ids[int(text) - 1]


def parse_results(
    data: dict[str, list], node_ids: list[int], cell_ids: list[int]
) -> tuple[dict[int, float], dict[int, float]]:
    """Per-node displacement magnitude and per-cell maximum von Mises stress from the study's JSON.

    ``node_ids`` and ``cell_ids`` are the ids in mesh-file order (``write_mail``)."""
    disp = {
        _ident(n, node_ids): math.sqrt(x * x + y * y + z * z)
        for n, x, y, z in zip(data["node"], data["dx"], data["dy"], data["dz"], strict=True)
    }
    stress: dict[int, float] = {}
    for c, v in zip(data["cell"], data["vmis"], strict=True):
        e = _ident(c, cell_ids)
        stress[e] = max(stress.get(e, 0.0), float(v))
    return disp, stress


def solver_failure(returncode: int, output: str) -> str:
    """Exit code, the lines that name an error (Code_Aster <F>, <E>, <EXCEPTION>), then the tail."""
    keys = ("<f>", "<e>", "<exception>", "error", "erreur", "diagnostic job")
    errors = [ln.strip() for ln in output.splitlines() if any(k in ln.lower() for k in keys)]
    code = f"{returncode}" if 0 <= returncode < 256 else f"{returncode}, {returncode & 0xFFFFFFFF:#010x}"
    text = f"Code_Aster failed (exit code {code})"
    if errors:
        text += ": " + " | ".join(errors[:5])
    tail = " ".join(output.split())[-300:]
    return f"{text}; output ends: {tail}" if tail else text


def version(output: str) -> str | None:
    """``18.1.17`` from the banner line ``Version 18.1.17 modifiée le ...``."""
    for ln in output.splitlines():
        parts = ln.split()
        if len(parts) >= 2 and parts[0] == "Version" and parts[1][:1].isdigit():
            return parts[1]
    return None


def write_study(
    mesh: Mesh,
    E: float,
    nu: float,
    fixed: list[int],
    loads: dict[int, tuple[float, float, float]],
) -> dict[str, str]:
    """The study files (``job.mail``, ``job.comm``) for the problem ``calculix.write_inp`` writes."""
    if not fixed:
        raise ValueError("Code_Aster study needs fixed nodes")
    load_groups = _load_groups(loads)
    names = {f"F{i}": f for i, f in enumerate(load_groups)}
    groups = {"NFIX": sorted(fixed), **{g: load_groups[f] for g, f in names.items()}}
    return {"job.mail": write_mail(mesh, groups), "job.comm": write_comm(E, nu, names)}


def run_code_aster(study: dict[str, str], mesh: Mesh, timeout: float) -> Results:
    """Run a ``write_study`` study with Code_Aster; the same call style and ``Results`` as
    ``calculix.run_ccx(write_inp(...), mesh, timeout)`` (block 6 solver table, ``block.SOLVERS``).

    ``max_point`` is the centroid of the peak element's corners, as ``run_ccx`` gives it.
    """
    prefix = aster_prefix()
    if prefix is None:
        raise SolverUnavailableError("Code_Aster not found: set EDP_CODE_ASTER to its conda environment")
    with tempfile.TemporaryDirectory(prefix="edp-aster-") as tmp:
        work = Path(tmp)
        out_json = work / "results.json"
        for name, text in study.items():
            (work / name).write_text(text, encoding="utf-8")
        (work / "job.export").write_text(write_export(timeout), encoding="utf-8")
        runner = _run_aster(prefix)
        cmd = ["cmd", "/c", str(runner), "job.export"] if os.name == "nt" else [str(runner), "job.export"]
        env = _aster_env(prefix)
        env["EDP_ASTER_OUT"] = str(out_json)
        # The whole tree (cmd, run_aster's Python, the solver) is killed on timeout (process.run_tree).
        proc = process.run_tree(cmd, cwd=work, env=env, timeout=timeout, encoding="utf-8")
        output = proc.stdout + proc.stderr
        if proc.returncode != 0 or not out_json.exists():
            raise RuntimeError(solver_failure(proc.returncode, output))
        data = json.loads(out_json.read_text(encoding="utf-8"))
        disp, stress = parse_results(data, sorted(mesh.nodes), [e[0] for e in mesh.elements])
    return to_results(disp, stress, mesh, proc.stdout[-400:], version(output))


def to_results(
    disp: dict[int, float], stress: dict[int, float], mesh: Mesh, log_tail: str, solver_version: str | None
) -> Results:
    if not stress or not disp:
        raise RuntimeError("Code_Aster wrote no stresses or displacements")
    e_max = max(stress, key=lambda e: stress[e])
    n_max = max(disp, key=lambda n: disp[n])
    element = next(e for e in mesh.elements if e[0] == e_max)
    corners = [mesh.nodes[n] for n in element[1:5]]
    point = tuple(sum(c[i] for c in corners) / 4 for i in range(3))
    return Results(
        max_von_mises=stress[e_max],
        max_element=e_max,
        max_point=(point[0], point[1], point[2]),
        max_displacement=disp[n_max],
        max_displacement_node=n_max,
        log_tail=log_tail,
        extra={"version": solver_version},
    )
