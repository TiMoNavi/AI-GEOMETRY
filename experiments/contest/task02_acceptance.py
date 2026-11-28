"""Compare the official Q02 placements with ideal geometry, original triangles and archived cell bounds."""

from contextlib import closing
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.importers.gltf import MODEL_ROOT
from experiments.contest.cell_offset_trial import OFFSETS_M, SOURCE
from experiments.contest.contest_door_clearance import call


ROOT = Path(__file__).resolve().parents[2]


def centered_mesh(scene, node):
    pose, name = scene.graph[node]
    mesh = scene.geometry[name].copy()
    mesh.apply_transform(pose)
    mesh.apply_translation(-mesh.bounds.mean(axis=0))
    # The cube repeats vertex indices at material seams. Weld exact coordinate
    # matches so topology checks retain the file's original vertex positions.
    vertices, indices = np.unique(mesh.vertices, axis=0, return_inverse=True)
    return trimesh.Trimesh(vertices=vertices, faces=indices[mesh.faces], process=False)


def sphere_cases(path, digest):
    scene = trimesh.load_scene(path, process=False)
    ball, cube = (centered_mesh(scene, name) for name in ("A001", "A002"))
    if not cube.is_volume or not ball.is_volume or not np.allclose(cube.extents, 2.5, rtol=0, atol=1e-7):
        raise ValueError("The sphere and calibrated cube must be closed solids")
    half = cube.bounds[1]
    # Each triangle must lie on a supporting face. The measured volume fills that box.
    on_faces = np.isclose(cube.triangles, half, atol=1e-9, rtol=0).all(axis=1)
    on_faces |= np.isclose(cube.triangles, -half, atol=1e-9, rtol=0).all(axis=1)
    if not on_faces.any(axis=1).all() or not math.isclose(cube.volume, np.prod(cube.extents), rel_tol=1e-9):
        raise ValueError("The cube mesh does not fill its axis-aligned box")
    cell_file = ROOT / "outputs/cell-offset/report.json"
    cell_reports = json.loads(cell_file.read_text(encoding="utf-8"))
    if not cell_reports or any(r["source_sha256"] != digest for r in cell_reports):
        raise ValueError("The archived cell experiment must refer to this official GLB")
    results = []
    for offset in OFFSETS_M:
        vertices = ball.vertices + [offset, 0, 0]
        low, high = vertices.min(axis=0), vertices.max(axis=0)
        margins = np.minimum(low + half, half - high)
        if min(margins[1:]) <= 0:
            raise ValueError("The source object must remain inside the four transverse cube planes")
        exterior_gap = low[0] - half[0]
        if exterior_gap > 0:
            mesh_relation, distance = "separated", exterior_gap
        elif margins.min() > 0:
            mesh_relation, distance = "strictly_inside", margins.min()
        else:
            mesh_relation, distance = "crosses_boundary", 0.
            if not low[0] < half[0] < high[0]:
                raise ValueError("Expected a strict crossing on the official triangulation")
        cap_h = min(2., max(0., offset + 1 - 1.25))
        outside = math.pi * cap_h**2 * (1 - cap_h / 3)
        labels = {0: "strictly_inside", .25: "internally_tangent", .75: "crosses_boundary",
                  2.25: "externally_tangent", 2.75: "separated"}
        cells = {str(r["cell_size_m"]): next(s["relation"] for s in r["states"] if s["offset_m"] == offset)
                 for r in cell_reports}
        results.append({"offset_m": offset, "ideal_relation": labels[offset], "ideal_volume_outside_m3": outside,
                        "ideal_volume_inside_m3": 4 * math.pi / 3 - outside,
                        "ideal_surface_distance_m": max(0, .25 - offset, offset - 2.25),
                        "mesh_relation": mesh_relation, "mesh_surface_distance_m": float(distance),
                        "mesh_x_range_m": [float(low[0]), float(high[0])], "cell_relations_by_pitch_m": cells})
    return results


def chair_contacts():
    parts = ["C001", "C002", "C003", "C004", "C011", "C040"]
    with closing(Session(new_world())) as session:
        asset = call(session, "import_model", source_path=SOURCE, voxel_size_m=.25, part_ids=parts)
        call(session, "instantiate_geometry_asset", base_version=0, entity_id="room",
             asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])
        rows = {}
        for role, part in zip(("floor", "left_wall", "back_wall", "right_wall", "door_leaf"), parts[:-1]):
            result = call(session, "query_entity_relation", entity_a_id="room", part_a_id="C040",
                          entity_b_id="room", part_b_id=part, query_options={"source_policy": "source_topology"})
            if result["stop_reason"] != "classification_complete" or result["interiors_overlap"] is not False:
                raise ValueError(f"Incomplete or unexpected overlap with {role}")
            rows[role] = {key: result[key] for key in ("boundary_relation", "solid_relation", "interiors_overlap",
                                                       "boundary_witness", "stop_reason")}
        return {"asset_ref": asset["asset_ref"], "snapshot": ["main", session.head], "source_topology": rows}


def main():
    path = MODEL_ROOT / SOURCE
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    report = {"source": SOURCE, "source_sha256": digest, "axis": "+X face; center of each source AABB",
              "ideal_assumptions": "sphere radius 1 m and cube side 2.5 m",
              "cell_reference": "outputs/cell-offset/report.json", "sphere": sphere_cases(path, digest),
              "chair": chair_contacts()}
    output = ROOT / "outputs/task02-acceptance/report.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
