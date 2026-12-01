"""Mesh a STEP solid with Gmsh. Runs in its own Python process, never imported by the platform.

Gmsh is GPL, so it runs as a separate process (plan §9); this file imports only ``gmsh`` and
the standard library. Usage: ``python -I gmsh_mesh.py <job.json>``. The job holds ``step``,
``out``, ``size_max`` and ``size_min`` (mm), and optionally:

- ``z_scale``: the solid is stretched along z by that factor before meshing (block 7 uses it to vary
  the thickness of a prismatic plate whose holes run through along z);
- ``high_order_optimize``: Gmsh's ``Mesh.HighOrderOptimize`` option (0 = off, Gmsh's default).

Output JSON:

- ``nodes``: {id: [x, y, z]}
- ``elements``: [[id, n1..n10]] second-order tetrahedra, in CalculiX C3D10 node order
- ``sets``: node ids on cylindrical faces (``bores``) and on the top plane face (``top``)
- ``quality``: element count and the minimum and mean scaled Jacobian (mesh check, plan Phase 5)

The sets are found on the solid as imported, before any stretch: a non-uniform scaling turns
OpenCASCADE planes and cylinders into B-spline surfaces, so their type is lost afterwards. Each
surface is then mapped to its stretched image by its centre of mass (x, y kept, z times ``z_scale``),
which is exact for the planes and for cylinders whose axes run along z.
"""

import json
import math
import sys

import gmsh

# Gmsh tetra10 -> CalculiX/Abaqus C3D10: Gmsh numbers the last two mid-edge nodes (2-3, 1-3)
# the other way round from Abaqus (1-3, 2-3).
TET10_ORDER = [0, 1, 2, 3, 4, 5, 6, 7, 9, 8]


def _surface_roles() -> dict[int, str]:
    """Surface tag -> ``bores`` (cylinder) or ``top`` (plane at the top of the solid)."""
    zmax = max(gmsh.model.getBoundingBox(d, t)[5] for d, t in gmsh.model.getEntities(3))
    roles: dict[int, str] = {}
    for dim, tag in gmsh.model.getEntities(2):
        kind = gmsh.model.getType(dim, tag)
        if kind == "Cylinder":
            roles[tag] = "bores"
        elif kind == "Plane":
            box = gmsh.model.getBoundingBox(dim, tag)
            if abs(box[2] - zmax) < 1e-6 and abs(box[5] - zmax) < 1e-6:
                roles[tag] = "top"
    return roles


def _map_through_stretch(
    before: dict[int, tuple[float, float, float]], z_scale: float
) -> dict[int, int] | None:
    """Surface tag before the stretch -> tag after, matched by the stretched centre of mass.

    None when the match is not one to one (the caller then returns no sets)."""
    after = {t: gmsh.model.occ.getCenterOfMass(2, t) for _, t in gmsh.model.occ.getEntities(2)}
    if len(after) != len(before):
        return None
    out: dict[int, int] = {}
    for tag, (x, y, z) in before.items():
        target = (x, y, z * z_scale)
        best = min(after, key=lambda a: math.dist(after[a], target))
        out[tag] = best
    return out if len(set(out.values())) == len(out) else None


def main(job_path: str) -> int:
    job = json.loads(open(job_path, encoding="utf-8").read())
    gmsh.initialize()
    gmsh.option.setNumber("General.Terminal", 0)
    try:
        gmsh.model.occ.importShapes(job["step"])
        gmsh.model.occ.synchronize()
        roles = _surface_roles()
        z_scale = float(job.get("z_scale", 1.0))
        if z_scale != 1.0:
            before = {t: gmsh.model.occ.getCenterOfMass(2, t) for _, t in gmsh.model.occ.getEntities(2)}
            gmsh.model.occ.dilate(gmsh.model.occ.getEntities(3), 0, 0, 0, 1, 1, z_scale)
            gmsh.model.occ.synchronize()
            mapping = _map_through_stretch(before, z_scale)
            roles = {mapping[t]: r for t, r in roles.items()} if mapping else {}
        gmsh.option.setNumber("Mesh.MeshSizeMax", job["size_max"])
        gmsh.option.setNumber("Mesh.MeshSizeMin", job["size_min"])
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        hoo = int(job.get("high_order_optimize", 0))
        if hoo:
            gmsh.option.setNumber("Mesh.HighOrderOptimize", hoo)
        gmsh.model.mesh.generate(3)

        sets: dict[str, set[int]] = {"bores": set(), "top": set()}
        for tag, role in roles.items():
            nodes = gmsh.model.mesh.getNodes(2, tag, includeBoundary=True)[0]
            sets[role].update(int(n) for n in nodes)

        tags, coords, _ = gmsh.model.mesh.getNodes()
        nodes_out = {
            int(t): [coords[3 * i], coords[3 * i + 1], coords[3 * i + 2]] for i, t in enumerate(tags)
        }
        elements = []
        etypes, etags, enodes = gmsh.model.mesh.getElements(3)
        for et, tags_e, nodes_e in zip(etypes, etags, enodes, strict=True):
            if et != 11:  # 10-node tetrahedron
                raise RuntimeError(f"unexpected volume element type {et}")
            for i, t in enumerate(tags_e):
                conn = [int(n) for n in nodes_e[10 * i : 10 * i + 10]]
                elements.append([int(t)] + [conn[k] for k in TET10_ORDER])
        qual = gmsh.model.mesh.getElementQualities([int(t) for t in etags[0]], "minSJ") if len(etags) else []
        out = {
            "nodes": nodes_out,
            "elements": elements,
            "sets": {k: sorted(v) for k, v in sets.items()},
            "quality": {
                "elements": len(elements),
                "min_scaled_jacobian": float(min(qual)) if len(qual) else None,
                "mean_scaled_jacobian": float(sum(qual) / len(qual)) if len(qual) else None,
                "inverted_elements": int(sum(1 for q in qual if q <= 0)),
            },
        }
        with open(job["out"], "w", encoding="utf-8") as f:
            json.dump(out, f)
    finally:
        gmsh.finalize()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
