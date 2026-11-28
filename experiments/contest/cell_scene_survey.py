"""Survey an anonymized, single-part GLB through public voxel selection tools.

Scan horizontal planes from the root, then inspect finer heights wherever the
coarse scan found its most fragmented boundary cover. Report geometry and
inter-layer footprint overlaps for further investigation.
"""

import argparse
from contextlib import closing
import json
import math
from unittest.mock import patch

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.assets.voxel_assets import _cell_bounds


def _call(session, tool, **args):
    response = session.invoke(tool, args, expected_revision=session.revision)
    if response["status"] != "ok":
        raise ValueError(f"{tool}: {response['error']}")
    return response["result"]


def _overlap_xy(a, b):
    return all(a[0][i] < b[1][i] and b[0][i] < a[1][i] for i in (0, 1))


def _scan(session, root, tree, z, budget):
    selected = _call(session, "geometry-select-cells", selection=root, depth=17,
                     slice_m=z, states=["boundary"], max_nodes=budget)
    grouped = _call(session, "geometry-group-cells", selection=selected["selection"],
                    state="possible_material", max_nodes=budget)
    components = []
    complete = (selected["traversal"]["complete"] and grouped["walk_complete"]
                and grouped["partition_complete"])
    for component in grouped["components"]:
        selection = component["selection"]
        measured = _call(session, "geometry-measure-cells", selection=selection,
                         slice_m=z, max_nodes=budget)
        complete = complete and measured["traversal"]["complete"]
        addresses = selection["regions"]
        bounds = [_cell_bounds(tree, r["depth"], r["morton"]) for r in addresses]
        low = [min(b[0][axis] for b in bounds) for axis in (0, 1)]
        high = [max(b[1][axis] for b in bounds) for axis in (0, 1)]
        components.append({"xy_bounds_m": [low, high],
                           "area_interval_m2": measured["section"]["area_interval_m2"],
                           "region_count": len(addresses), "sample_region": addresses[0]})
    return {"z_m": z, "components": components, "observed_boundary_partition_complete": complete,
            "node_reads_for_slice": selected["traversal"]["node_reads"],
            "unread_candidates": len(selected["remaining_regions"])}


def survey(source_path, part_id="surface", pitch_m=.125, layers=16, budget=16000):
    if not math.isfinite(pitch_m) or pitch_m <= 0 or not 1 <= layers <= 512 or not 1 <= budget <= 65536:
        raise ValueError("pitch must be positive, layers in 1..512 and node budget in 1..65536")
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        asset = _call(session, "import_model", source_path=source_path, voxel_size_m=pitch_m)
        _call(session, "instantiate_geometry_asset", base_version=0, entity_id="anonymous",
              asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])
        root = {"entity_id": "anonymous", "part_id": part_id, "asset_ref": asset["asset_ref"]}
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read during survey")):
            meta = _call(session, "geometry-select-cells", selection=root, depth=0)
            width = meta["root_size_m"]
            origin = meta["root_origin_m"]
            pitch = meta["finest_cell_size_m"]
            grid_layers = round(width / pitch)
            tree = {"origin_m": origin, "root_size_m": width}
            step = width / layers
            coarse = []
            for i in range(layers):
                z = origin[2] + (i + .5) * step
                report = _scan(session, root, tree, z, budget)
                coarse.append(report)

            # Refine around the earliest layer with maximal observed fragmentation.
            complete = [r for r in coarse if r["observed_boundary_partition_complete"] and r["components"]]
            selected = max(complete, key=lambda r: len(r["components"]), default=None)
            detail = []
            material = None
            reasons = ["A boundary-cell group records geometry at the chosen pitch. Semantic labels and hosts are unresolved."]
            if selected is not None:
                z = selected["z_m"]
                material = {}
                for state in ("solid", "possible_material"):
                    groups = _call(session, "geometry-group-cells", selection=root, slice_m=z,
                                   state=state, max_nodes=budget)
                    material[state] = {"count": groups["component_count"], "complete": groups["complete"],
                                       "stop_reason": groups["stop_reason"]}
                first = max(0, math.floor((z - step - origin[2]) / pitch))
                last = min(grid_layers, math.ceil((z + 2 * step - origin[2]) / pitch))
                # Keep fine observations bounded even if the root-to-cell ratio is large.
                stride = max(1, math.ceil((last - first) / 48))
                previous = []
                for layer in range(first, last, stride):
                    report = _scan(session, root, tree, origin[2] + (layer + .5) * pitch, budget)
                    for component in report["components"]:
                        component["previous_xy_bounds_overlap"] = [
                            j for j, other in enumerate(previous)
                            if _overlap_xy(component["xy_bounds_m"], other["xy_bounds_m"])]
                    detail.append(report)
                    previous = report["components"]
            else:
                reasons.append("No complete nonempty boundary partition was available to choose a finer scan.")
            if any(not r["observed_boundary_partition_complete"] for r in coarse + detail):
                reasons.append("At least one slice exceeded a traversal or contact budget.")
            return {"input": source_path, "root_selection": root, "root_origin_m": origin,
                    "pitch_m": pitch, "budget_per_traversal": budget, "coordinate_space": "asset_local",
                    "volume_evidence": meta["source_volume_status"], "query_source_reads": 0,
                    "coarse": [{"z_m": r["z_m"], "boundary_groups": len(r["components"]),
                                "complete": r["observed_boundary_partition_complete"],
                                "node_reads": r["node_reads_for_slice"]} for r in coarse],
                    "anchor_z_m": selected["z_m"] if selected else None,
                    "material_covers_at_anchor": material, "detail": detail, "unknown": reasons}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="anonymized GLB in the model library")
    parser.add_argument("--part", default="surface", help="neutral identifier of the single anonymous mesh")
    parser.add_argument("--pitch", type=float, default=.125, help="voxel width in metres")
    parser.add_argument("--layers", type=int, default=16, help="number of uniform coarse observation planes")
    parser.add_argument("--max-nodes", type=int, default=16000, help="node budget for each tool query")
    args = parser.parse_args()
    try:
        report = survey(args.source, args.part, args.pitch, args.layers, args.max_nodes)
    except ValueError as error:
        print(json.dumps({"input": args.source, "unknown": str(error)}, ensure_ascii=False))
        raise SystemExit(1)
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":")))


if __name__ == "__main__":
    main()
