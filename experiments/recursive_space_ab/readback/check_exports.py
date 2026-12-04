"""Independently verify task 05 archived placements via the production export path."""

import base64
from contextlib import closing
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

import numpy as np
from scipy.spatial import cKDTree
from shapely.affinity import translate
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union
import trimesh

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from angrid.application.session import Session
from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP


def triangles(path):
    scene = trimesh.load_scene(path, process=False)
    nodes = {}
    for node in scene.graph.nodes_geometry:
        pose, key = scene.graph[node]
        mesh = scene.geometry[key].copy()
        mesh.apply_transform(np.asarray(GLTF_Y_UP_TO_Z_UP) @ pose)
        nodes[node] = mesh.triangles
    return nodes


def projection(faces, axes):
    polygons = [Polygon(t[:, axes]) for t in faces]
    return unary_union([p for p in polygons if p.area > 0])


def triangle_error(reference, actual):
    """Match faces by barycentre, then vertices under cyclic rotations (winding kept)."""
    assert reference.shape == actual.shape
    idx = cKDTree(actual.mean(axis=1)).query(reference.mean(axis=1))[1]
    assert len(set(idx)) == len(reference), "missing or ambiguous face correspondence"
    candidates = actual[idx]
    deviations = [np.linalg.norm(reference - np.roll(candidates, i, axis=1), axis=2).max(axis=1)
                  for i in range(3)]
    return float(np.minimum.reduce(deviations).max())


def door_segment(parts):
    # Intersect the wall's y-z projection just above the floor. The one uncovered
    # interval between the wall returns is the physical opening in this fixture.
    wall = parts["C002"]
    elevation = projection(wall, [1, 2])
    floor_z = float(parts["C001"][:, :, 2].max())
    lo, _, hi, _ = elevation.bounds
    probe = LineString([(lo, floor_z + .002), (hi, floor_z + .002)])
    gap = probe.difference(elevation)
    assert gap.geom_type == "LineString" and lo < gap.bounds[0] < gap.bounds[2] < hi
    x = float(wall[:, :, 0].max())
    return LineString([(x, gap.bounds[0]), (x, gap.bounds[2])])


def main():
    archive = ROOT / "result/task05"
    sources = {}
    for path in (archive / "模型").glob("*.glb"):
        sources.update(triangles(path))
    children = json.loads((archive / "deliverables.json").read_bytes())["child_projects"]
    records = {r["call"]: r for r in children}
    cases = [("position-1", 5681, 2, .70, 1.62), ("position-2", 5682, 3, 1.60, 1.62),
             ("position-3", 5683, 3, 1.20, 2.40), ("corrected", 5829, 3, 1.60, 1.62)]
    export_dir = HERE / "exports"
    export_dir.mkdir(exist_ok=True)
    reports = {}
    for name, call, step, side_m, front_m in cases:
        with TemporaryDirectory() as scratch:
            copied = Path(scratch) / "state.angrid"
            shutil.copyfile(archive / records[call]["file"], copied)
            with closing(Session.from_record(None, db_path=copied)) as session:
                r = session.invoke("model-export-geometry", dict(branch="main", step=step, mode="parts",
                                   surface="indexed", verify_mesh=True))
            assert r["status"] == "ok", r.get("error")
        path = export_dir / (name + ".glb")
        path.write_bytes(base64.b64decode(r["result"]["content_base64"], validate=True))
        parts = triangles(path)
        assert parts.keys() == sources.keys()
        door = door_segment(parts)
        chair = parts["C040"]
        floor = projection(parts["C001"], [0, 1])
        footprint = projection(chair, [0, 1])
        left, front, right, back = footprint.bounds
        offsets = [(left + right) / 2 - door.bounds[0], (front + back) / 2 - floor.bounds[1]]
        shift = chair.mean(axis=(0, 1)) - sources["C040"].mean(axis=(0, 1))
        fixed_error = max(triangle_error(sources[k], parts[k]) for k in parts if k != "C040")
        chair_error = triangle_error(sources["C040"] + shift, chair)
        distance = footprint.boundary.distance(door)
        assert fixed_error < .001 and chair_error < .001 and abs(shift[2]) < .001
        assert np.allclose(offsets, [side_m, front_m], atol=.001, rtol=0)
        assert floor.covers(footprint)
        reports[name] = dict(source_project=records[call]["document_id"], step=step, node_count=len(parts),
                             fixed_face_max_vertex_error_m=fixed_error, chair_face_max_vertex_error_m=chair_error,
                             chair_translation_m=shift.tolist(), measured_offsets_m=offsets, door_xy_m=list(door.coords),
                             door_clearance_m=distance, meets_door_threshold=distance >= 1,
                             floor_covers_full_footprint=True, glb=path.relative_to(HERE).as_posix())
    assert [r["meets_door_threshold"] for r in reports.values()] == [False, True, True, True]
    measured = {k: np.linalg.norm(v["chair_translation_m"]) for k, v in reports.items()
                if k != "corrected" and v["meets_door_threshold"]}
    assert min(measured, key=measured.get) == "position-2"
    original = triangles(export_dir / "position-1.glb")
    footprint = projection(original["C040"], [0, 1])
    door = door_segment(original)
    at_limit = 1 - footprint.distance(door)
    probes = []
    for offset in [-.002, 0., .002]:
        distance = translate(footprint, xoff=at_limit + offset).distance(door)
        assert abs(distance - (1 + offset)) < 1e-12
        probes.append(dict(offset_from_equal_m=offset, measured_m=distance, meets=distance >= 1))
    assert [p["meets"] for p in probes] == [False, True, True]
    report = dict(placements=reports, threshold_probes=probes, selected="position-2")
    (HERE / "results.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf8")
    for k, v in reports.items():
        print(k, v["door_clearance_m"], v["chair_face_max_vertex_error_m"])


if __name__ == "__main__":
    main()
