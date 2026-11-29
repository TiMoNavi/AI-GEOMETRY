"""Compare two frontier rankers on the same public octree observations."""

import argparse
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np
from scipy.ndimage import maximum_filter1d

from angrid.geometry.assets.voxel_assets import _decode_morton
from experiments.jev_recursive import fixture, recursive


ANGLES = (0, 15, 30, 45, 60, 75, 90)
DEPTH = 3
WIDTH = 3


def relief_ranking(observation, kind):
    """Rank regions containing the low part of a depression in an observed height map.

    A depression in the top envelope suggests an inset. A depression in the
    bottom envelope suggests a downward protrusion. Both need a taller sample
    on all four sides. Use the baseline ordering when the evidence ties.
    """
    fallback = recursive.baseline_ranking(observation, kind)
    rows = observation.state["candidates"]
    if not rows:
        return fallback
    top = kind == "sockets"
    map_key = "xy_highest" if top else "xy_lowest"
    bins = len(rows[0][map_key])
    depth, _ = observation.choices[rows[0]["id"]]
    side = bins << depth
    envelope = np.full((side, side), -np.inf if top else np.inf)
    owner = np.full((side, side), -1, dtype=int)
    for index, row in enumerate(rows):
        _, morton = observation.choices[row["id"]]
        x, y, z = _decode_morton(morton, depth)
        # Rows are printed from high Y to low Y. Convert to array axes X,Y.
        raw = np.array([list(s) for s in reversed(row[map_key])]).T
        valid = raw != "."
        heights = np.zeros(raw.shape, dtype=int)
        heights[valid] = raw[valid].astype(int) + z * bins
        region = np.s_[x * bins:(x + 1) * bins, y * bins:(y + 1) * bins]
        local = envelope[region]
        take = valid & ((heights > local) if top else (heights < local))
        local[take] = heights[take]
        owner[region][take] = index

    envelope[owner < 0] = -np.inf
    # Up to four adjacent samples on each side, or half a cell at lower detail.
    # Include the central sample so every finite height has at least its own
    # value in each window and so flat caps produce zero residual.
    radius = min(4, bins // 2)
    size = radius + 1
    left_origin = (size - 1) // 2
    right_origin = -(size // 2)
    supports = [maximum_filter1d(envelope, size=size, axis=axis, origin=origin,
                                 mode="constant", cval=-np.inf)
                for axis in (0, 1) for origin in (left_origin, right_origin)]
    observed = owner >= 0
    raised = np.minimum.reduce(supports)[observed] - envelope[observed]
    sums = np.bincount(owner[observed], weights=raised, minlength=len(rows))
    scores = {row["id"]: float(sums[i]) for i, row in enumerate(rows)}
    return sorted(fallback, key=lambda candidate: -scores[candidate])


def search(index, kind, rank):
    parents = [(0, 0)]
    reads = visits = 0
    for _ in range(DEPTH):
        observed = recursive.observe_frontier(index, parents, kind, seed=17)
        reads += observed.reads
        visits += observed.visits
        choices = observed.choices
        ranking = rank(observed, kind) if len(choices) > WIDTH else choices
        parents = sorted(choices[key] for key in list(ranking)[:WIDTH])
        if not parents:
            break
    return parents, reads, visits


def rotation_z(degrees):
    if degrees in (0, 45, 90):
        # Keep the exact floating-point transformations of the recorded trials.
        c, s = {0: (1, 0), 45: (np.sqrt(.5), np.sqrt(.5)), 90: (0, 1)}[degrees]
    else:
        c, s = np.cos(np.deg2rad(degrees)), np.sin(np.deg2rad(degrees))
    return np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])


def run(repeats=5):
    if repeats < 1:
        raise ValueError("Need at least one timed query per method")
    sample = fixture.build_fixture(17)
    methods = (("current_height_rule", recursive.baseline_ranking), ("envelope_relief", relief_ranking))
    report = {"source_sha256": sample.source_sha256, "angles_deg": list(ANGLES),
              "depth": DEPTH, "width": WIDTH, "repeats": repeats, "cases": []}
    for role, kind in (("platform", "sockets"), ("rocket", "pegs")):
        for degrees in ANGLES:
            rotation = rotation_z(degrees)
            triangles = sample.objects[sample.role_ids[role]] @ rotation.T
            index = recursive.build_tree(triangles)
            case = {"role": role, "target": kind, "yaw_deg": degrees,
                    "depth3_cell_width_m": index.tree["root_size_m"] / 8,
                    "build_seconds": index.build_seconds, "methods": {}}
            report["cases"].append(case)
            # Warm each implementation once; alternate their order through repeats.
            frozen = {name: search(index, kind, rank) for name, rank in methods}
            timings = {name: [] for name, _ in methods}
            for repeat in range(repeats):
                ordered = methods if repeat % 2 == 0 else reversed(methods)
                for name, rank in ordered:
                    started = perf_counter()
                    result = search(index, kind, rank)
                    timings[name].append(perf_counter() - started)
                    if result != frozen[name]:
                        raise AssertionError(f"Unstable method {name} for {role} at {degrees} degrees")
            # Read center and face truth only after both methods' choices are frozen.
            groups = sample.features[role]
            centers = {key: value @ rotation.T for key, value in sample.centers[role].items()}
            for name, (cells, reads, visits) in frozen.items():
                quality = recursive.score_nodes(index, cells, groups, centers)
                empty = [address for address in cells
                         if recursive.score_node(index, address, groups)["target_area_fraction"] == 0.0]
                case["methods"][name] = {
                    "addresses": cells, "centers_inside": quality["centers_inside"],
                    "features_complete": quality["features_complete"],
                    "target_area_fraction": quality["target_area_fraction"],
                    "false_positive_count": len(empty), "node_reads": reads, "node_visits": visits,
                    "query_seconds": timings[name], "median_query_seconds": median(timings[name]),
                }
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    content = json.dumps(run(args.repeats), indent=2, allow_nan=False) + "\n"
    if args.out:
        args.out.write_text(content, encoding="utf-8")
    else:
        print(content, end="")
