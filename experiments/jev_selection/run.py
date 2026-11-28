"""Offline baseline and opt-in Jev test for octree region selection.

The Jev request contains only anonymized voxel-region descriptions. Source
part IDs and face ownership stay in this process and are used for scoring.
"""

from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import numpy as np
import trimesh

from angrid.geometry.assets.voxel_assets import _decode_morton
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.queries.cell_selection import walk_selection
from experiments.contest.anonymous_scene import prepare


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "competition" / "AI-Geometry-Models" / "GLTF" / "AI_Geometry_Input.glb"
OUTPUT_DIR = Path(__file__).resolve().parent
MODEL = "jev-1.14.0"
API_URL = "https://api.typesafe.ai/v1/systemone"
MAX_NODES = 65_536
THRESHOLDS = (0.25, 0.5, 0.75)
TARGETS = {
    "chair": "the chair, including its legs, seat, and backrest",
    "chair_back": "the chair backrest, including its upright panel and rear supports",
    "chair_seat": "the chair's horizontal seat panel",
    "chair_legs": "the chair legs below the seat",
}


def _node_reader(node_lookup):
    return lambda depth, morton: node_lookup.get((depth, morton))


def _target_faces(private_key, asset, anonymous_glb):
    scene = trimesh.load_scene(BytesIO(anonymous_glb), file_type="glb", process=False)
    mesh = scene.geometry["surface"]
    triangles = np.asarray(mesh.triangles, dtype=np.float64)
    centroids = triangles.mean(axis=1)
    transform = np.asarray(asset["source"]["source_to_asset"], dtype=np.float64).reshape(4, 4)
    centroids = centroids @ transform[:3, :3].T + transform[:3, 3]
    owners = [node for node, _ in private_key["face_owner"]]
    chair_faces = {face_id for face_id, node in enumerate(owners) if node == "C040"}
    chair_z = {face_id: float(centroids[face_id, 2]) for face_id in chair_faces}
    targets = {
        "chair": chair_faces,
        "chair_back": {face_id for face_id, z in chair_z.items() if z > 0.570},
        "chair_seat": {face_id for face_id, z in chair_z.items() if 0.515 <= z <= 0.570},
        "chair_legs": {face_id for face_id, z in chair_z.items() if z < 0.515},
    }
    return targets


def _candidate_regions(asset, part, depth, node_lookup):
    tree = part["octree"]
    reader = _node_reader(node_lookup)
    started = time.perf_counter()
    walk = walk_selection(tree, reader, max_nodes=MAX_NODES, stop_depth=depth,
                          accepted_states={"mixed", "boundary"})
    if not walk["complete"]:
        raise RuntimeError("candidate enumeration hit its node budget")

    candidates = sorted(
        ((cell["depth"], cell["morton"], cell["state"]) for cell in walk["cells"]),
        key=lambda item: (item[0], item[1]),
    )
    address_to_id = {
        (candidate_depth, morton): f"R{index:03d}"
        for index, (candidate_depth, morton, _) in enumerate(candidates)
    }
    refs_by_address = {address: set() for address in address_to_id}
    leaves_by_address = {address: [] for address in address_to_id}
    leaves = [node for node in tree["nodes"] if node.get("state") == "boundary"]
    max_depth = tree["max_depth"]
    for leaf in leaves:
        leaf_depth, leaf_morton = leaf["depth"], leaf["morton"]
        if leaf_depth < depth:
            continue
        ancestor = (depth, leaf_morton >> (3 * (leaf_depth - depth)))
        if ancestor in refs_by_address:
            refs_by_address[ancestor].update(leaf.get("surface_refs", ()))
            leaves_by_address[ancestor].append(leaf)

    grid_depth = min(max_depth, depth + 3)
    grid_side = 1 << (grid_depth - depth)
    scale_to_grid = 1 << (max_depth - grid_depth)
    origin = np.asarray(tree["origin_m"], dtype=np.float64)
    root_size = float(tree["root_size_m"])
    cell_width = root_size / (1 << depth)
    region_data = []

    for candidate_depth, morton, state in candidates:
        address = (candidate_depth, morton)
        region_id = address_to_id[address]
        base = np.asarray(_decode_morton(morton, candidate_depth), dtype=np.int64)
        low = origin + base * cell_width
        high = low + cell_width
        candidate_base = base * grid_side
        projection_cells = {"xy": set(), "xz": set(), "yz": set()}
        surface_leaf_count = 0

        for leaf in leaves_by_address[address]:
            leaf_depth, leaf_morton = leaf["depth"], leaf["morton"]
            surface_leaf_count += 1
            xyz = np.asarray(_decode_morton(leaf_morton, leaf_depth), dtype=np.int64)
            factor = 1 << (max_depth - leaf_depth)
            first = (xyz * factor) // scale_to_grid - candidate_base
            last = ((xyz + 1) * factor - 1) // scale_to_grid - candidate_base
            for x in range(max(0, first[0]), min(grid_side - 1, last[0]) + 1):
                for y in range(max(0, first[1]), min(grid_side - 1, last[1]) + 1):
                    for z in range(max(0, first[2]), min(grid_side - 1, last[2]) + 1):
                        projection_cells["xy"].add((x, y))
                        projection_cells["xz"].add((x, z))
                        projection_cells["yz"].add((y, z))

        def projection(name):
            occupied = projection_cells[name]
            rows = []
            for vertical in reversed(range(grid_side)):
                rows.append("".join("#" if (horizontal, vertical) in occupied else "."
                                    for horizontal in range(grid_side)))
            return rows

        region_data.append({
            "id": region_id,
            "bounds_local_m": [[round(float(v), 4) for v in low],
                               [round(float(v), 4) for v in high]],
            "cell_width_m": round(cell_width, 4),
            "state": state,
            "surface_voxels": surface_leaf_count,
            "surface_face_refs": len(refs_by_address[address]),
            "projection_grid_side": grid_side,
            "projections": {
                "xy_top_down": projection("xy"),
                "xz_front": projection("xz"),
                "yz_side": projection("yz"),
            },
        })

    return {
        "regions": region_data,
        "truth_face_refs": refs_by_address,
        "address_to_id": address_to_id,
        "enumeration_nodes": walk["visited_nodes"],
        "enumeration_reads": walk["node_reads"],
        "enumeration_seconds": time.perf_counter() - started,
        "leaf_count": len(leaves),
    }


def _fixture(pitch, seed, depth):
    if not SOURCE.is_file():
        raise FileNotFoundError(f"missing source model: {SOURCE}")
    started = time.perf_counter()
    anonymous_glb, private_key = prepare(SOURCE, "C", seed)
    asset = voxelize_glb(anonymous_glb, pitch)
    if len(asset["parts"]) != 1:
        raise RuntimeError("anonymized sample should produce one octree part")
    part = asset["parts"][0]
    tree = part["octree"]
    if depth < 1 or depth > tree["max_depth"]:
        raise ValueError(f"depth must be between 1 and {tree['max_depth']}")
    node_lookup = {(node["depth"], node["morton"]): node for node in tree["nodes"]}
    targets = _target_faces(private_key, asset, anonymous_glb)
    candidates = _candidate_regions(asset, part, depth, node_lookup)
    full_started = time.perf_counter()
    full_walk = walk_selection(
        tree,
        _node_reader(node_lookup),
        max_nodes=MAX_NODES,
        stop_depth=tree["max_depth"],
        accepted_states={"mixed", "boundary"},
    )
    full_seconds = time.perf_counter() - full_started
    return {
        "anonymous_sha256": sha256(anonymous_glb).hexdigest(),
        "asset": asset,
        "part": part,
        "targets": targets,
        "candidates": candidates,
        "node_lookup": node_lookup,
        "full_walk": full_walk,
        "full_walk_seconds": full_seconds,
        "build_seconds": time.perf_counter() - started,
    }


def _walk_selected(part, regions, node_lookup):
    return walk_selection(
        part["octree"],
        _node_reader(node_lookup),
        regions=regions,
        max_nodes=MAX_NODES,
        stop_depth=part["octree"]["max_depth"],
        accepted_states={"mixed", "boundary"},
    )


def _selection_metrics(fixture, candidate_ids):
    part = fixture["part"]
    candidates = fixture["candidates"]
    all_refs = candidates["truth_face_refs"]
    selected_ids = set(candidate_ids)
    address_by_id = {value: key for key, value in candidates["address_to_id"].items()}
    selected_addresses = [address_by_id[region_id] for region_id in sorted(selected_ids)
                          if region_id in address_by_id]
    selected_face_refs = set().union(*(all_refs[address] for address in selected_addresses)) if selected_addresses else set()
    selected_regions = [{"depth": depth, "morton": morton} for depth, morton in selected_addresses]
    query_started = time.perf_counter()
    query_walk = _walk_selected(part, selected_regions, fixture["node_lookup"])
    query_seconds = time.perf_counter() - query_started
    total_nodes = candidates["enumeration_nodes"] + query_walk["visited_nodes"]
    full_nodes = fixture["full_walk"]["visited_nodes"]
    return {
        "selected_region_ids": sorted(selected_ids),
        "selected_region_count": len(selected_ids),
        "target_face_ref_recall": None,
        "selected_face_ref_count": len(selected_face_refs),
        "selection_node_visits": candidates["enumeration_nodes"],
        "selected_query_node_visits": query_walk["visited_nodes"],
        "total_node_visits": total_nodes,
        "full_query_node_visits": full_nodes,
        "node_visit_reduction_factor": round(full_nodes / total_nodes, 3) if total_nodes else None,
        "selected_query_complete": query_walk["complete"],
        "selected_query_seconds": query_seconds,
    }


def _score(fixture, probabilities):
    regions = fixture["candidates"]["regions"]
    ref_map = fixture["candidates"]["truth_face_refs"]
    id_by_address = fixture["candidates"]["address_to_id"]
    all_ids = [region["id"] for region in regions]
    result = {}
    for task_id, target_faces in fixture["targets"].items():
        oracle_ids = {
            region_id for address, region_id in id_by_address.items()
            if ref_map[address].intersection(target_faces)
        }
        all_candidate_refs = set().union(*ref_map.values()) if ref_map else set()
        available_target_faces = all_candidate_refs.intersection(target_faces)
        task_result = {"candidate_count": len(all_ids), "oracle_region_ids": sorted(oracle_ids),
                       "oracle_region_count": len(oracle_ids), "thresholds": {}, "top_k": {}}
        candidates = sorted(all_ids, key=lambda region_id: (-probabilities.get(region_id, -1.0), region_id))
        tests = [(f"threshold_{threshold:.2f}", [region_id for region_id in all_ids
                                                   if probabilities.get(region_id, 0.0) >= threshold])
                 for threshold in THRESHOLDS]
        tests += [(f"top_{k}", candidates[:min(k, len(candidates))]) for k in (1, 2, 4, 8)]
        for name, selected_ids in tests:
            metrics = _selection_metrics(fixture, selected_ids)
            selected_addresses = [address for address, region_id in id_by_address.items()
                                  if region_id in set(selected_ids)]
            selected_regions = set(selected_ids)
            selected_refs = set().union(*(ref_map[address] for address in selected_addresses)) if selected_addresses else set()
            target_refs_found = selected_refs.intersection(target_faces)
            metrics["target_face_ref_recall"] = (
                round(len(target_refs_found) / len(available_target_faces), 4)
                if available_target_faces else None
            )
            true_regions = selected_regions.intersection(oracle_ids)
            metrics["region_precision"] = round(len(true_regions) / len(selected_regions), 4) if selected_regions else 0.0
            metrics["region_recall"] = round(len(true_regions) / len(oracle_ids), 4) if oracle_ids else None
            task_result["thresholds" if name.startswith("threshold") else "top_k"][name] = metrics
        oracle_metrics = _selection_metrics(fixture, oracle_ids)
        oracle_selected_addresses = [address for address, region_id in id_by_address.items()
                                     if region_id in oracle_ids]
        oracle_refs = set().union(*(ref_map[address] for address in oracle_selected_addresses)) if oracle_ids else set()
        oracle_metrics["target_face_ref_recall"] = (
            round(len(oracle_refs.intersection(target_faces)) / len(available_target_faces), 4)
            if available_target_faces else None
        )
        oracle_metrics["region_precision"] = 1.0 if oracle_ids else 0.0
        oracle_metrics["region_recall"] = 1.0 if oracle_ids else None
        task_result["oracle"] = oracle_metrics
        result[task_id] = task_result
    return result


def _oracle_results(fixture):
    candidates = fixture["candidates"]
    refs_by_address = candidates["truth_face_refs"]
    address_to_id = candidates["address_to_id"]
    results = {}
    for task_id, target_faces in fixture["targets"].items():
        oracle_ids = {
            region_id for address, region_id in address_to_id.items()
            if refs_by_address[address].intersection(target_faces)
        }
        all_candidate_refs = set().union(*refs_by_address.values()) if refs_by_address else set()
        available_target_faces = all_candidate_refs.intersection(target_faces)
        metrics = _selection_metrics(fixture, oracle_ids)
        selected_addresses = [address for address, region_id in address_to_id.items()
                              if region_id in oracle_ids]
        selected_refs = set().union(*(refs_by_address[address] for address in selected_addresses)) if oracle_ids else set()
        metrics["target_face_ref_recall"] = (
            round(len(selected_refs.intersection(target_faces)) / len(available_target_faces), 4)
            if available_target_faces else None
        )
        metrics["region_precision"] = 1.0 if oracle_ids else 0.0
        metrics["region_recall"] = 1.0 if oracle_ids else None
        metrics["oracle_region_ids"] = sorted(oracle_ids)
        results[task_id] = metrics
    return results


def _baseline(fixture, pitch, seed, depth):
    probabilities = {task_id: {} for task_id in fixture["targets"]}
    return {
        "experiment": "jev-octree-region-selection",
        "mode": "offline-oracle-baseline",
        "sample": "anonymous room, chair and room geometry",
        "source_model": "competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb",
        "anonymous_sha256": fixture["anonymous_sha256"],
        "pitch_m": pitch,
        "seed": seed,
        "candidate_depth": depth,
        "tree": {
            "part_count": len(fixture["asset"]["parts"]),
            "max_depth": fixture["part"]["octree"]["max_depth"],
            "stored_nodes": len(fixture["part"]["octree"]["nodes"]),
            "candidate_regions": len(fixture["candidates"]["regions"]),
            "candidate_enumeration_visits": fixture["candidates"]["enumeration_nodes"],
            "candidate_enumeration_reads": fixture["candidates"]["enumeration_reads"],
            "full_depth_visits": fixture["full_walk"]["visited_nodes"],
        },
        "timing_seconds": {
            "anonymous_import_and_voxelization": round(fixture["build_seconds"], 4),
            "candidate_enumeration_and_encoding": round(fixture["candidates"]["enumeration_seconds"], 4),
            "full_depth_walk": round(fixture["full_walk_seconds"], 4),
        },
        "tasks": _oracle_results(fixture),
        "ground_truth_note": (
            "Oracle regions are derived from private source face ownership and conservative voxel surface_refs. "
            "They are an upper bound, not a Jev result."
        ),
    }


def _jev_state(fixture, pitch, depth):
    return {
        "task": "Rank the listed anonymous octree regions for each geometric target. "
                "Use only the task description, local bounds, occupancy state, and voxel projections. "
                "A region is positive if it contains any surface geometry belonging to the target.",
        "coordinate_system": "Asset-local metres. Z is vertical. The three projections are top, front, and side.",
        "voxel_size_m": pitch,
        "candidate_depth": depth,
        "surface_map_legend": "# is a voxel containing an observed mesh boundary; . has no observed boundary.",
        "targets": TARGETS,
        "regions": fixture["candidates"]["regions"],
    }


def _request_jev(state, questions):
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        raise RuntimeError("Set TYPESAFE_API_KEY in the local environment before the live Jev test")
    payload = {"model": MODEL, "state": state, "questions": questions}
    encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    request = Request(
        API_URL,
        data=encoded,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urlopen(request, timeout=90) as response:
            body = response.read()
    except HTTPError as error:
        message = error.read(2048).decode("utf-8", errors="replace")
        raise RuntimeError(f"TypeSafe API returned HTTP {error.code}: {message}") from error
    except (TimeoutError, URLError) as error:
        raise RuntimeError(f"TypeSafe API request failed: {error}") from error
    return json.loads(body), time.perf_counter() - started, sha256(encoded).hexdigest()


def _live_result(fixture, pitch, seed, depth):
    state = _jev_state(fixture, pitch, depth)
    address_by_id = fixture["candidates"]["address_to_id"]
    questions = {}
    for task_id, task_text in TARGETS.items():
        for region_id in address_by_id.values():
            question_id = f"{task_id}_{region_id.lower()}"
            questions[question_id] = {
                "type": "noul",
                "instructions": f"Does region {region_id} contain any of {task_text}?",
                "criteria": {
                    "true": "The region contains at least part of the target geometry.",
                    "false": "The region does not contain the target geometry.",
                },
            }

    response, request_seconds, request_sha256 = _request_jev(state, questions)
    answers = response.get("answers", {})
    probabilities = {task_id: {} for task_id in TARGETS}
    for task_id in TARGETS:
        for region_id in address_by_id.values():
            question_id = f"{task_id}_{region_id.lower()}"
            answer = answers.get(question_id, {})
            if answer.get("type") != "noul" or not isinstance(answer.get("noul"), (int, float)):
                raise RuntimeError(f"Jev response omitted a numeric Noul answer for {question_id}")
            probabilities[task_id][region_id] = float(answer["noul"])

    result = _baseline(fixture, pitch, seed, depth)
    result.update({
        "mode": "jev-noul-live",
        "model_requested": MODEL,
        "model_returned": response.get("model"),
        "usage": response.get("usage"),
        "request_seconds": round(request_seconds, 4),
        "request_sha256": request_sha256,
        "question_count": len(questions),
        "answer_probabilities": probabilities,
        "tasks": _score(fixture, probabilities),
    })
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("baseline", "jev"))
    parser.add_argument("--pitch", type=float, default=0.25)
    parser.add_argument("--seed", type=int, default=20261128)
    parser.add_argument("--depth", type=int, default=2)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.mode == "jev" and not os.environ.get("TYPESAFE_API_KEY"):
        parser.error("Set TYPESAFE_API_KEY in the local environment before the live Jev test")

    fixture = _fixture(args.pitch, args.seed, args.depth)
    result = (_baseline(fixture, args.pitch, args.seed, args.depth)
              if args.mode == "baseline"
              else _live_result(fixture, args.pitch, args.seed, args.depth))
    output = args.output or OUTPUT_DIR / ("baseline.json" if args.mode == "baseline" else "jev-live.json")
    output = output if output.is_absolute() else ROOT / output
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps({
        "mode": result["mode"],
        "output": str(output),
        "candidate_regions": result["tree"]["candidate_regions"],
        "full_depth_visits": result["tree"]["full_depth_visits"],
        "candidate_enumeration_visits": result["tree"]["candidate_enumeration_visits"],
        "request_seconds": result.get("request_seconds"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
