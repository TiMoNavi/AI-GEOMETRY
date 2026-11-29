"""Test the same candidate-ranking tool on room regions and pre-grouped contest objects."""

import argparse
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np
import trimesh

from angrid.geometry.io.glb_voxelization import voxelize_glb
from experiments.contest.anonymous_scene import prepare
from experiments.jev_gateway.regions import _source_refs
from experiments.jev_gateway.run import save
from experiments.jev_recursive import fixture, identity
from experiments.jev_selection.run import _candidate_regions, _walk_selected
from .rank import Recording, select


HERE = Path(__file__).resolve().parent
OBJECTS = [(113, 0, ()), (137, 30, ()), (211, 0, ("chair", "rocket")), (311, 30, ("platform",))]


def decision_cost(recording, case, kind):
    receipt = recording.records[f"{case}/{kind}"]["receipt"]
    return {"gateway_seconds": receipt["seconds"], "tokens": receipt["usage"]["total_tokens"]}


def run_objects(recording):
    rows = []
    for seed, yaw, missing in OBJECTS:
        case = f"objects-{seed}"
        sample = fixture.build_fixture(seed)
        a = np.deg2rad(yaw)
        rotation = np.array([[np.cos(a), -np.sin(a), 0], [np.sin(a), np.cos(a), 0], [0, 0, 1]])
        rotated = replace(sample, objects={rid: points @ rotation.T for rid, points in sample.objects.items()})
        start = perf_counter()
        evidence, _ = identity.build_identity(rotated, missing)
        objects = evidence.pop("objects")
        state = {**evidence, "candidates": objects}
        encoding = perf_counter() - start
        predicates = {key: f"The whole object is {description}." for key, description in identity.ROLES.items()}
        frozen = {kind: select(recording, case, kind, state, predicates, limit=1, allow_absent=True)
                  for kind in ("choice", "noul")}
        start = perf_counter()
        fitted = {role: identity._shape_rule(objects, role) for role in predicates}
        rule_seconds = perf_counter() - start
        frozen["rule"] = {role: [rid] if rid != "unknown" else [] for role, rid in fitted.items()}
        expected = {role: [] if role in missing else [sample.role_ids[role]] for role in predicates}
        rows.append({"case": case, "yaw_deg": yaw, "missing": list(missing), "expected": expected,
                     "observations_seconds": encoding, "local_rank_seconds": rule_seconds,
                     "methods": {kind: {"selected": chosen,
                                        "correct": sum(ids == expected[role] for role, ids in chosen.items()),
                                        "false_present": sum(bool(ids) and not bool(expected[role])
                                                             for role, ids in chosen.items()),
                                        **(decision_cost(recording, case, kind) if kind != "rule" else {})}
                                 for kind, chosen in frozen.items()}})
    return rows


def place_chair(original, truth, delta_world):
    """Move the chair in the private preparer and keep only geometry in the resulting GLB."""
    if not any(delta_world):
        return original
    mesh = trimesh.load_scene(BytesIO(original), file_type="glb", process=False).geometry["surface"]
    triangles = np.array(mesh.triangles, copy=True)
    dx, dy, dz = delta_world
    mask = [node == "C040" for node, _ in truth["face_owner"]]
    triangles[mask] += [dx, dz, -dy]
    vertices, ids = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
    moved = trimesh.Trimesh(vertices=vertices, faces=ids.reshape(-1, 3), process=False)
    scene = trimesh.Scene()
    scene.add_geometry(moved, node_name="surface", geom_name="surface")
    payload = scene.export(file_type="glb")
    restored = trimesh.load_scene(BytesIO(payload), file_type="glb", process=False).geometry["surface"]
    if not np.array_equal(restored.triangles, triangles.astype("float32")):
        raise ValueError("Face order changed in room preparation")
    return payload


def run_rooms(recording):
    original, truth = prepare(fixture.SOURCE, "C", 4101)
    layout_report = json.loads((fixture.ROOT / "outputs/task05-acceptance/report.json").read_text(encoding="utf-8"))
    if layout_report["source_sha256"] != truth["source_sha256"]:
        raise ValueError("Chair layout does not match source asset")
    layouts = {"original": [0, 0, 0], **{k: layout_report["original_candidates_q05"][k]["from_original_delta_m"]
                                          for k in ("position_2", "position_3")}}
    target = {i for i, (node, _) in enumerate(truth["face_owner"]) if node == "C040"}
    rows = []
    for layout, delta in layouts.items():
        case = f"room-{layout}"
        raw = place_chair(original, truth, delta)
        start = perf_counter()
        asset = voxelize_glb(raw, .1)
        part, = asset["parts"]
        lookup = {(node["depth"], node["morton"]): node for node in part["octree"]["nodes"]}
        prepared = perf_counter() - start
        start = perf_counter()
        candidates = _candidate_regions(asset, part, 2, lookup)
        addresses = {rid: addr for addr, rid in candidates["address_to_id"].items()}
        # Independent, reproducible public IDs replace the Morton-ordered enumeration.
        shuffled = np.random.default_rng(823).permutation(sorted(addresses))
        public = {str(old): f"C{i:03d}" for i, old in enumerate(shuffled)}
        source_rows = {public[row["id"]]: {"bounds_m": row["bounds_local_m"], "projections": row["projections"]}
                       for row in candidates["regions"]}
        evidence = {rid: source_rows[rid] for rid in sorted(source_rows)}
        addresses = {public[rid]: addr for rid, addr in addresses.items()}
        encoding = perf_counter() - start
        state = {"observation": "Individual octree regions of a single anonymous room. Z is up; XY, XZ and YZ "
                 "are boundary projections cropped to the candidate. # means occupied on that projection ray.",
                 "candidates": evidence}
        predicates = {"chair": "The region contains part of the chair (its seat, legs or backrest)."}
        selected = {kind: select(recording, case, kind, state, predicates, limit=2, allow_absent=False)["chair"]
                    for kind in ("choice", "noul")}
        start = perf_counter()
        count = {rid: sum(line.count("#") for view in row["projections"].values() for line in view)
                 for rid, row in evidence.items()}
        selected["density_rule"] = sorted(count, key=lambda rid: (-count[rid], addresses[rid]))[:2]
        local_rank_seconds = perf_counter() - start
        selected["full_walk"] = []
        methods = {}
        for kind, ids in selected.items():
            regions = [{"depth": addresses[rid][0], "morton": addresses[rid][1]} for rid in ids]
            times = []
            for _ in range(5):
                start = perf_counter()
                walk = _walk_selected(part, regions or None, lookup)
                seen = _source_refs({"node_lookup": lookup}, walk)
                times.append(perf_counter() - start)
            methods[kind] = {"selected": ids, "chair_faces": len(seen & target),
                             "other_faces": len(seen - target), "node_reads": walk["node_reads"],
                             "walk_and_extract_seconds_median": median(times),
                             **(decision_cost(recording, case, kind) if kind in ("choice", "noul") else {})}
        if methods["full_walk"]["chair_faces"] != len(target):
            raise ValueError("Full traversal missing reference chair faces")
        rows.append({"case": case, "mesh_sha256": sha256(raw).hexdigest(), "delta_world_m": delta,
                     "voxel_pitch_m": .1, "candidate_depth": 2, "candidate_count": len(evidence),
                     "target_faces": len(target), "shared_index_build_seconds": prepared,
                     "projection_prep_seconds": encoding, "projection_prep_boundary_leaves": candidates["leaf_count"],
                     "enumeration_node_reads": candidates["enumeration_reads"],
                     "density_rank_seconds": local_rank_seconds, "methods": methods})
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("record", "replay"))
    parser.add_argument("--trace", type=Path, default=HERE / "ranking-trace.json")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out and args.out.resolve() == args.trace.resolve():
        parser.error("Use distinct files for the trace and the results")
    trial = Recording(args.trace, args.mode)
    results = {"source_sha256": sha256(fixture.SOURCE.read_bytes()).hexdigest(),
               "objects": run_objects(trial), "rooms": run_rooms(trial)}
    if args.out:
        save(args.out, results)
    for case in results["objects"] + results["rooms"]:
        print(case["case"], {k: v.get("correct", v.get("chair_faces")) for k, v in case["methods"].items()})
