"""Exercise the public spatial tool on the ten migrated contest main projects."""

import argparse
from collections import Counter
from contextlib import closing
from fractions import Fraction
from itertools import product
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from threading import RLock

import numpy as np
import trimesh

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from angrid.application.session import Session
from angrid.geometry.queries.cell_selection import walk_selection
from full_archive_migration import file_hash, verify


# Each name identifies a subject in an archived scene. Geometry implementations never see a task number.
SUBJECTS = ("Chair", "A001", "LeftWall", "C003", "C040", "C030", "A002", "C011", "surface", "B002")
BUDGET = 257


def lookup(nodes, tree, ijk):
    code = 0
    for level in range(tree["max_depth"] + 1):
        node = nodes.get((level, code))
        if node is None:
            return (tree["default_leaf_state"], level, code, [])
        if "state" in node:
            return (node["state"], level, code, node.get("surface_refs", []))
        shift = tree["max_depth"] - level - 1
        code = code * 8 + sum(((value >> shift) & 1) << axis for axis, value in enumerate(ijk))
    raise ValueError("missing terminal leaf")


def invoke(session, ref, name, ops):
    response = session.invoke("geometry-query-spatial", {"asset_ref": ref, "part_id": name, "operations": ops})
    verify(response["status"] == "ok", str(response.get("error")))
    result = response["result"]
    verify((result["asset_ref"], result["part_id"]) == (ref, name), "different selected asset")
    return [item["result"] for item in result["operations"]]


def field_checks(session, ref, name, faces, *, box_center=False):
    vertices = faces.reshape(-1, 3)
    extremum = vertices[np.argmax(vertices[:, 0])]
    span = float(np.ptp(vertices, axis=0).max())
    points = [extremum.tolist(), (extremum + [span, 0, 0]).tolist(), (extremum + [span * 2, 0, 0]).tolist()]
    known = [0., span, span * 2]
    if box_center:
        lo, hi = vertices.min(axis=0), vertices.max(axis=0)
        verify(all(any(np.allclose(tri[:, axis], plane) for axis in range(3) for plane in (lo[axis], hi[axis]))
                   for tri in faces), "center-distance oracle requires an axis-aligned cuboid")
        points.append(((lo + hi) / 2).tolist())
        known.append(-float((hi - lo).min()) / 2)
    threshold = span * .5
    operations = [{"op": "signed-distance", "points": points, "threshold_m": threshold},
                  {"op": "rank-points", "points": points, "threshold_m": threshold, "limit": 2},
                  {"op": "dual-contour"}]
    distance, rank, contour = invoke(session, ref, name, [{**o, "resolution": 5} for o in operations])
    for exact, row in zip(known, distance["results"], strict=True):
        lo, hi = row["interval_m"]
        verify(lo - 1e-12 <= exact <= hi + 1e-12 and row["meets_threshold"] == (exact >= threshold),
               "signed distance differs from extreme-source-vertex construction")
    for row in rank["certified"]:
        verify(row["meets_threshold"] == distance["results"][row["index"]]["meets_threshold"],
               "ranked candidate differs from distance query")
    mesh = trimesh.Trimesh(vertices=contour["vertices_m"], faces=contour["faces"], process=False)
    verify(len(mesh.faces) > 0 and np.isfinite(mesh.vertices).all(), "no finite contour")
    verify(np.min(mesh.faces) >= 0 and np.max(mesh.faces) < len(mesh.vertices), "invalid contour indices")
    for hit in contour["source_edge_hits"]:
        source = faces[hit["face_ids"]]
        xyz = np.tile(hit["point_m"], (len(source), 1))
        nearest = trimesh.triangles.closest_point(source, xyz)
        verify(np.max(np.linalg.norm(nearest - xyz, axis=1)) <= max(1., span) * 1e-9, "invalid source face witness")
    return {"resolution": 5, "certified_distance_points": len(points), "analytic_signed_distances_m": known,
            "ranked_points_checked": len(rank["certified"]),
            "contour_faces": len(mesh.faces), "source_edge_witnesses": len(contour["source_edge_hits"]),
            "contour_watertight_observed": bool(mesh.is_watertight), "topology_certified": contour["topology_certified"]}


def sample(session, name, task):
    with session.locked_store() as store:
        ref, = store.db.execute("SELECT asset_ref FROM octree_parts WHERE part_id=? ORDER BY asset_ref", (name,)).fetchone()
        asset = store.get_asset(ref)
        part = next(p for p in asset["parts"] if p["part_id"] == name)
        tree = part["octree"]
        main_index = store.indexed_asset(ref, RLock())
        baseline = walk_selection(tree, lambda d, m: main_index.read_node(name, d, m), max_nodes=BUDGET)
        faces = store.indexed_surface_faces(ref, name) if task in (7, 10) else None
    nodes = {(n["depth"], n["morton"]): n for n in tree["nodes"]}
    side = 1 << tree["max_depth"]
    boundary = next(n for n in tree["nodes"] if n.get("state") == "boundary")
    xyz = [sum(((boundary["morton"] >> (3 * bit + axis)) & 1) << bit for bit in range(boundary["depth"]))
           << (tree["max_depth"] - boundary["depth"]) for axis in range(3)]
    line = [(i, xyz[1], xyz[2]) for i in range(side)]
    lattice = sorted({0, side // 4, side // 2, side * 3 // 4, side - 1})
    coords = sorted(set(product(lattice, repeat=3)) | set(line))
    pitch = tree["root_size_m"] / side
    origin = tree["origin_m"]
    start = [origin[0], origin[1] + (xyz[1] + .5) * pitch, origin[2] + (xyz[2] + .5) * pitch]
    end = [start[0] + tree["root_size_m"], *start[1:]]
    ops = [{"op": "dag-stats"}, {"op": "select-dag", "max_nodes": BUDGET},
           *[{"op": "select-brick", "brick_size": size, "max_nodes": BUDGET} for size in (0, 4, 8)],
           {"op": "trace-segment", "start": start, "end": end},
           {"op": "material-vdb", "coordinates": [list(c) for c in coords]}]
    stats, dag, packed, brick4, brick8, trace, vdb = invoke(session, ref, name, ops)
    verify(all(r == baseline for r in (dag, packed, brick4, brick8)), "selection/frontier differs from stored index")
    verify(stats["logical_nodes"] == len(nodes), "DAG node count differs from source")
    expected = [lookup(nodes, tree, c)[0] for c in coords]
    verify(vdb["states"] == expected, "OpenVDB differs from logical tree")
    intervals = trace["intervals"]
    previous = Fraction(0)
    for row in intervals:
        enter, leave = Fraction(row["t_enter"]), Fraction(row["t_exit"])
        verify(enter == previous and enter < leave, "ray coverage is discontinuous")
        previous = leave
    verify(abs(float(previous) - 1) < 1e-12, "ray did not cover the selected line")
    i = 0
    for x, coord in enumerate(line):
        while Fraction(2 * x + 1, 2 * side) >= Fraction(intervals[i]["t_exit"]):
            i += 1
        row = intervals[i]
        verify((row["state"], row["depth"], row["morton"], row.get("surface_refs", [])) == lookup(nodes, tree, coord),
               "ray differs from source node or face references")
    field = {"skipped": "not selected for closed-surface sampling"}
    if task == 2:
        field = {"skipped": "dense work budget exceeded at resolution 5", "triangles": part["triangle_count"]}
    if task == 9:
        field = {"skipped": "open surface", "default_leaf_state": tree["default_leaf_state"]}
    if faces is not None:
        field = field_checks(session, ref, name, np.asarray(faces), box_center=task == 7)
    return {"task": task, "asset_ref": ref, "part": name, "logical_nodes": len(nodes),
            "dag_unique_nodes": stats["unique_nodes"], "selection_visited": baseline["visited_nodes"],
            "selection_complete": baseline["complete"], "frontier_size": len(baseline["frontier"]),
            "vdb_version": vdb["native_version"], "material_samples": dict(Counter(expected)),
            "ray_finest_cells": side, "ray_intervals": len(intervals), "surface_queries": field}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projects", type=Path, default=ROOT / "outputs" / "contest-v3")
    parser.add_argument("--output", type=Path, default=Path(__file__).with_suffix(".json"))
    args = parser.parse_args()
    rows = []
    for task, part in enumerate(SUBJECTS, 1):
        path = args.projects / f"task{task:02}" / "project.angrid"
        digest = file_hash(path)
        with TemporaryDirectory(prefix="spatial-contest-") as work:
            copy = Path(work) / "copy.angrid"
            shutil.copyfile(path, copy)
            with closing(Session.from_record(None, db_path=copy)) as session:
                result = sample(session, part, task)
        verify(file_hash(path) == digest, "source modified")
        rows.append({**result, "archive_sha256": digest})
        print(f"task{task:02} {part} passed", flush=True)
    args.output.write_text(json.dumps({"selection_budget": BUDGET, "tasks": rows}, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
