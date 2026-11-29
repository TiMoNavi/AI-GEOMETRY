"""Run an existing geometry-only shape rule on the room's actual connected components."""

import argparse
from contextlib import closing
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.geometry.io.glb_voxelization import voxelize_glb
from experiments.contest.anonymous_scene import prepare
from experiments.jev_gateway.regions import _source_refs
from experiments.jev_recursive import fixture, identity
from experiments.jev_selection.run import _candidate_regions, _walk_selected
from .ranking_cases import place_chair


def classify(session, asset, prefix):
    records = []

    def components(**args):
        call_id = f"{prefix}-{len(records) + 1}"
        response = session.invoke("analyze_geometry_components", {"asset_ref": asset["asset_ref"],
            "part_id": "surface", **args}, call_id=call_id, expected_revision=session.revision)
        if response["status"] != "ok" or response.get("call_id") != call_id:
            raise RuntimeError(response.get("error", "Unexpected tool receipt"))
        result = response["result"]
        reads = result["geometry_reads"]
        records.append({"call_id": response["call_id"], "args": args,
                        **{key: reads[key] for key in ("source_mesh_faces_loaded", "manifest_node_records_loaded",
                            "indexed_node_lookups", "component_index_cache_hit")}})
        if not result["complete_for_source_surface"]:
            raise ValueError("Incomplete surface partition")
        return result

    candidates, observed = [], 0
    offset = 0
    while offset is not None:
        page = components(component_offset=offset)
        for region in page["components"]:
            observed += 1
            box = region["bounds_m"]
            x, y, z = np.round(np.subtract(box["max"], box["min"]), 3)
            # The existing chair rule requires this dimension test. A rejected
            # component cannot win, so do not fetch its per-face geometry.
            if z > max(x, y):
                candidates.append(region["component_id"])
        offset = page["next_component_offset"]
    summaries, source_faces = {}, {}
    for cid in candidates:
        offset = 0
        triangles, ids = [], []
        while offset is not None:
            page = components(component_id=cid, face_offset=offset, face_limit=256, include_triangles=True)
            detail = page["selected_component"]
            triangles.extend(detail["triangles_m"])
            ids.extend(detail["face_ids"])
            offset = detail["next_face_offset"]
        summaries[cid] = identity._summary(triangles)
        source_faces[cid] = ids
    selected = identity._shape_rule(summaries, "chair")
    return selected, source_faces.get(selected, []), observed, len(candidates), records


def oracle(asset, target):
    part, = asset["parts"]
    lookup = {(r["depth"], r["morton"]): r for r in part["octree"]["nodes"]}
    evidence = _candidate_regions(asset, part, 2, lookup)
    # Score the actual traversal for every legal single region; the union of
    # two recovered source-face sets is the result of the joint traversal.
    recovered = {}
    for address in evidence["address_to_id"]:
        walk = _walk_selected(part, [{"depth": address[0], "morton": address[1]}], lookup)
        recovered[address] = _source_refs({"node_lookup": lookup}, walk)
    options = []
    for a, b in combinations(recovered, 2):
        refs = recovered[a] | recovered[b]
        options.append((len(refs & target), -len(refs - target), a, b))
    matched, other_negative, a, b = max(options)
    walk = _walk_selected(part, [{"depth": d, "morton": key} for d, key in (a, b)], lookup)
    if _source_refs({"node_lookup": lookup}, walk) != recovered[a] | recovered[b]:
        raise ValueError("Best pair differs from joint traversal")
    return {"candidate_count": len(recovered), "pairs_evaluated": len(options), "chair_faces": matched,
            "min_other_faces_at_max_recall": -other_negative, "selected_depth_morton": [a, b]}


def run():
    original, key = prepare(fixture.SOURCE, "C", 4101)
    controls = json.loads((fixture.ROOT / "outputs/task05-acceptance/report.json").read_text(encoding="utf8"))
    if controls["source_sha256"] != key["source_sha256"]:
        raise ValueError("Chair layout source differs")
    layouts = {"original": [0, 0, 0], **{name: controls["original_candidates_q05"][name]["from_original_delta_m"]
                                        for name in ("position_2", "position_3")}}
    report = {"source_sha256": key["source_sha256"], "pitch_m": .1, "cases": []}
    for name, delta in layouts.items():
        raw = place_chair(original, key, delta)
        setup_start = perf_counter()
        asset = voxelize_glb(raw, .1)
        with closing(Session(new_world())) as session:
            with session.locked_store() as store, store.atomic():
                store.put_geometry_blob(asset["source_blob_ref"], raw)
                store.put_asset(asset["asset_ref"], asset)
            prep = perf_counter() - setup_start
            timed, all_records = [], []
            frozen = None
            for i in range(4):
                start = perf_counter()
                selected, ids, total_components, candidates, records = classify(session, asset, f"{name}-r{i}")
                timed.append(perf_counter() - start)
                if frozen is not None and frozen != (selected, ids):
                    raise ValueError("Predicted component changed across repeats")
                frozen = (selected, ids)
                all_records.append(records)
        target = {i for i, (node, _) in enumerate(key["face_owner"]) if node == "C040"}
        returned = set(ids)
        report["cases"].append({"layout": name, "mesh_sha256": sha256(raw).hexdigest(),
            "asset_ref": asset["asset_ref"], "setup_seconds": prep, "partition_components": total_components,
            "shape_candidates": candidates, "selected_component_id": selected, "face_ids": sorted(returned),
            "target_faces": len(target), "chair_faces": len(target & returned), "other_faces": len(returned - target),
            "first_query_seconds": timed[0], "warm_queries_seconds": timed[1:], "warm_median_seconds": median(timed[1:]),
            "receipts": all_records, "two_cell_oracle": oracle(asset, target)})
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(__file__).with_name("room-geometry-results.json"))
    args = parser.parse_args()
    args.out.write_text(json.dumps(run(), indent=2, allow_nan=False) + "\n", encoding="utf8")
