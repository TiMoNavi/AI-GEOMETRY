"""Contest 03.4 on the official sphere. Run python -m experiments.contest.cell_slice_trial."""

import argparse
import json
import math
from pathlib import Path

import numpy as np

from angrid.geometry.assets.source_mesh import load_source_part_mesh
from angrid.geometry.queries.cell_slice import slice_area_profile, slice_cells
from angrid.importers.gltf import import_glb


ROOT = Path(__file__).resolve().parents[2]
SOURCE = "GLTF/AI_Geometry_Input.glb"
TARGET = 1.0


def occupancy_only(tree):
    """Physically withhold the triangles, candidate face IDs, and source extrema."""
    header = {key: tree[key] for key in ("origin_m", "root_size_m", "max_depth", "default_leaf_state")}
    index = {}
    for node in tree["nodes"]:
        key = node["depth"], node["morton"]
        index[key] = {"state": node["state"]} if "state" in node else {"child_mask": node["child_mask"]}
    return header, lambda depth, morton: index[depth, morton]


def cell_solution(tree, read_node, *, trace=False):
    layers = 1 << tree["max_depth"]
    pitch = tree["root_size_m"] / layers
    z0 = tree["origin_m"][2]

    def edge(i):
        return z0 + i * pitch

    def midpoint(i):
        return z0 + (i + .5) * pitch

    profile = slice_area_profile(tree, "z", read_node=read_node)
    areas = profile["area_intervals_m2"]
    occupied = [i for i, (_, high) in enumerate(areas) if high > 0]
    solid = [i for i, (low, _) in enumerate(areas) if low > 0]
    if not solid:
        raise ValueError("The grid contains no inner solid squares to bound the sphere's extrema.")
    # The actual bottom lies between the lowest possible cell and the first
    # guaranteed solid cell. Both top and bottom contribute to centre uncertainty.
    bottom = [edge(occupied[0]), edge(solid[0])]
    top = [edge(solid[-1] + 1), edge(occupied[-1] + 1)]
    center = [(lo + hi) / 2 for lo, hi in zip(bottom, top)]
    lower_half = [i for i in occupied if edge(i) <= center[1] and edge(i + 1) >= bottom[0]]
    candidates = [i for i in lower_half if areas[i][0] <= TARGET <= areas[i][1]]
    if not candidates:
        raise ValueError("No area interval covers the target in the lower half.")

    # Keep disjoint candidate bands separate. No monotonicity assumption is
    # needed to exclude a height when its entire area interval misses TARGET.
    runs = []
    for i in candidates:
        if runs and i == runs[-1][1]:
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1])
    bands = [[edge(start), min(edge(end), center[1])] for start, end in runs]
    above_bottom = [[max(0., lo - bottom[1]), hi - bottom[0]] for lo, hi in bands]

    def section(i, **kwargs):
        return slice_cells(tree, "z", midpoint(i), read_node=read_node, **kwargs)

    visits = {"exhaustive": 0, "plane_pruning": 0, "area_early_exit": 0}
    reads = dict.fromkeys(visits, 0)
    for i in lower_half:
        baseline = section(i, exhaustive=True)
        cut = section(i)
        early = section(i, target_area_m2=TARGET)
        if baseline["area_interval_m2"] != areas[i] or cut["area_interval_m2"] != areas[i]:
            raise AssertionError(f"Different area bounds for layer {i}")
        expected = "below" if areas[i][1] < TARGET else "above" if areas[i][0] > TARGET else "possible"
        if early["target_status"] != expected:
            raise AssertionError(f"Inconsistent early termination for layer {i}")
        for name, result in zip(visits, (baseline, cut, early)):
            visits[name] += result["visited_cells"]
            reads[name] += result["stored_node_reads"]

    cases = []
    if trace:
        # One representative per outcome, selected from cell bounds alone.
        examples = [
            (max((i for i in lower_half if areas[i][1] < TARGET), default=None), "低于目标"),
            (candidates[len(candidates) // 2], "保留候选层"),
            (min((i for i in lower_half if areas[i][0] > TARGET), default=None), "高于目标"),
        ]
        for i, label in examples:
            if i is not None:
                events = []
                result = section(i, record=events.append, target_area_m2=TARGET)
                for event in events:
                    lo, hi = event["global_area_interval_m2"]
                    if not (lo <= areas[i][0] <= areas[i][1] <= hi):
                        raise AssertionError("A replayed step excluded the exhaustive slice interval.")
                if events[-1]["global_area_interval_m2"] != result["area_interval_m2"]:
                    raise AssertionError("Final replay bounds differ from the returned query bounds.")
                cases.append({"title": f"A001 球 · {label} · z = {midpoint(i):g} m",
                              "axis": "z", "part_id": "A001", "plane_m": midpoint(i),
                              "pitch_m": pitch, "target_area_m2": TARGET, "events": events, "result": result})

    return {"pitch_m": pitch, "bottom_interval_m": bottom, "center_interval_m": center,
            "candidate_z_bands_m": bands, "height_above_bottom_bands_m": above_bottom,
            "lower_half_layers_tested": len(lower_half), "candidate_layers": len(candidates),
            "compared_visited_cells": visits, "compared_stored_node_reads": reads,
            "whole_root_profile_visited_cells": profile["visited_cells"],
            "whole_root_profile_stored_node_reads": profile["stored_node_reads"]}, cases


def mesh_reference(source, asset):
    """Independent mesh-only oracle for the sphere's horizontal section."""
    mesh = load_source_part_mesh(source, asset, asset["parts"][0])
    bottom, top = mesh.bounds[:, 2]

    def area_at(z):
        path = mesh.section(plane_normal=[0, 0, 1], plane_origin=[0, 0, z])
        rings = path.discrete if path is not None else []
        if len(rings) != 1 or not np.allclose(rings[0][0], rings[0][-1]):
            raise ValueError("The independent sphere section needs one closed contour.")
        xy = rings[0][:, :2] - rings[0][0, :2]
        cross = xy[:-1, 0] * xy[1:, 1] - xy[1:, 0] * xy[:-1, 1]
        return float(abs(np.sum(cross)) / 2)

    low, high = float(bottom), float((top + bottom) / 2)
    if area_at(high) <= TARGET:
        raise ValueError("The sphere's equatorial section does not bracket the target.")
    while high - low > 1e-7:
        z = (low + high) / 2
        if area_at(z) < TARGET:
            low = z
        else:
            high = z
    return {"mesh_z_interval_m": [low, high],
            "mesh_height_above_bottom_m": [float(low - bottom), float(high - bottom)],
            "endpoint_areas_m2": [area_at(low), area_at(high)],
            "ideal_height_above_bottom_m": 1 - math.sqrt(1 - TARGET / math.pi)}


def run(pitches, output):
    output.mkdir(parents=True, exist_ok=True)
    trials = []
    reference = None
    for pitch in pitches:
        asset, source = import_glb(SOURCE, pitch, ["A001"])
        part = asset["parts"][0]
        if part["occupancy_semantics"] != "solid_volume":
            raise ValueError("The imported part needs closed-solid occupancy for section bounds.")
        tree, read_node = occupancy_only(part["octree"])
        trial, cases = cell_solution(tree, read_node, trace=pitch == min(pitches))
        trial["asset_ref"] = asset["asset_ref"]
        trials.append(trial)
        if cases:
            for case in cases:
                case["asset_ref"] = asset["asset_ref"]
            payload = json.dumps({"cases": cases}, ensure_ascii=False, separators=(",", ":"))
            (output / "trace.json").write_text(payload, encoding="utf-8")
            template = ROOT / "experiments/observation/cell_slice_player.html"
            html = template.read_text(encoding="utf-8").replace(
                "__CELL_SLICE_TRACE__", payload.replace("<", r"\u003c"))
            (output / "replay.html").write_text(html, encoding="utf-8")
        if reference is None:
            reference = mesh_reference(source, asset)
        lo, hi = reference["mesh_height_above_bottom_m"]
        if not any(a <= lo <= hi <= b for a, b in trial["height_above_bottom_bands_m"]):
            raise AssertionError("The cell interval failed to contain the independent reference.")
    summary = {"task": "03.4", "source": SOURCE, "source_sha256": asset["source"]["sha256"],
               "axis": "asset_local_z", "target_area_m2": TARGET, "trials": trials,
               "independent_reference": reference}
    text = json.dumps(summary, ensure_ascii=False, indent=2)
    (output / "summary.json").write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pitches", nargs="+", type=float, default=[.125, .0625, .03125])
    parser.add_argument("--output", type=Path, default=ROOT / "outputs/cell-slice")
    args = parser.parse_args()
    run(args.pitches, args.output)
