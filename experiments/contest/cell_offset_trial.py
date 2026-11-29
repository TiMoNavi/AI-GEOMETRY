"""Contest 02A, via cached inner and outer bounds of labeled cube cells.

Run python -m experiments.contest.cell_offset_trial from the repository root.
The solver reads cube states and coordinates. --check-source compares its
finished intervals with the GLB's transformed vertices in a separate check.
"""

import argparse
import json
from math import prod
from pathlib import Path

import numpy as np

from angrid.geometry.assets.volume import part_volume_status
from angrid.geometry.assets.voxel_assets import _decode_morton
from angrid.importers.gltf import import_glb


SOURCE = "GLTF/AI_Geometry_Input.glb"
OFFSETS_M = (0, .25, .75, 2.25, 2.75)


def summarize(tree):
    """Reduce disjoint leaves in integer finest-grid coordinates exactly once."""
    # The experiment accepts the closed-solid importer's conservative grid.
    if tree["default_leaf_state"] != "empty":
        raise ValueError("This experiment requires certified solids and a known-empty background.")
    depth = tree["max_depth"]
    solids, cover = [], []
    for node in tree["nodes"]:
        state = node.get("state")
        if state is None or state == "empty":
            continue
        width = 1 << (depth - node["depth"])
        low = np.array(_decode_morton(node["morton"], node["depth"])) * width
        cell = (low, low + width)
        cover.append(cell)
        if state == "solid":
            solids.append(cell)
    if not solids:
        raise ValueError("At least one certified interior cube is needed to bound the center.")
    exterior = np.array(cover)
    interior = np.array(solids)
    outer_lo, outer_hi = exterior[:, 0].min(axis=0), exterior[:, 1].max(axis=0)
    inner_lo, inner_hi = interior[:, 0].min(axis=0), interior[:, 1].max(axis=0)
    pitch = tree["root_size_m"] / (1 << depth)
    # True extrema satisfy outer_lo <= min <= inner_lo and inner_hi <= max <= outer_hi.
    center = np.array([outer_lo + inner_hi, inner_lo + outer_hi]) / 2
    centers = (interior[:, 0] + interior[:, 1]) / 2
    witness_index = np.argmin(np.sum((centers - center.mean(axis=0)) ** 2, axis=1))
    witness = centers[witness_index]
    solid_units = np.prod(interior[:, 1] - interior[:, 0], axis=1).sum()
    # Non-overlapping solid leaves tile their box exactly iff both integer volumes agree.
    fills_inner_box = solid_units == prod(map(int, inner_hi - inner_lo))
    return {
        "solid_leaves": len(interior),
        "possible_leaves": len(exterior),
        "scanned_records": len(tree["nodes"]),
        "center_interval_m": (tree["origin_m"] + pitch * center).tolist(),
        "support_radius_min_m": (pitch * (inner_hi - inner_lo) / 2).tolist(),
        "support_radius_max_m": (pitch * (outer_hi - outer_lo) / 2).tolist(),
        "inner_box_m": (pitch * np.array([inner_lo - center[0], inner_hi - center[1]])).tolist()
        if fills_inner_box else None,
        "interior_point_interval_m": (pitch * (witness - center[::-1])).tolist(),
    }


def classify(moving, fixed, offset):
    """Place the AABB centers at a signed relative offset and test cube certificates."""
    if fixed["inner_box_m"] is None:
        raise ValueError("The fixed solid leaves do not tile a box at this resolution.")
    half = np.array(moving["support_radius_max_m"])
    fixed_outer = np.array(fixed["support_radius_max_m"])
    fixed_inner = np.array(fixed["inner_box_m"])
    shift = np.array([offset, 0., 0.])
    outer_lo, outer_hi = shift - half, shift + half
    containment_margin = float(min(np.min(outer_lo - fixed_inner[0]), np.min(fixed_inner[1] - outer_hi)))
    separation = float(np.maximum(outer_lo - fixed_outer, -fixed_outer - outer_hi).max())
    # Signed coordinates of the two sphere supports relative to the positive X face.
    moving_min = moving["support_radius_min_m"][0]
    fixed_min = fixed["support_radius_min_m"][0]
    leading = [offset + moving_min - fixed_outer[0], offset + half[0] - fixed_min]
    trailing = [offset - half[0] - fixed_outer[0], offset - moving_min - fixed_min]
    point = np.array(moving["interior_point_interval_m"]) + shift
    inside = bool(np.all(point[0] > fixed_inner[0]) and np.all(point[1] < fixed_inner[1]))
    if containment_margin > 0:
        relation = "strictly_inside"
    elif separation > 0:
        relation = "separated"
    elif leading[0] > 0 and inside:
        relation = "crosses_boundary"
    else:
        relation = "undetermined"
    return {
        "offset_m": offset,
        "relation": relation,
        "inside_clearance_lower_m": max(containment_margin, 0.),
        "separation_lower_m": max(separation, 0.),
        "leading_support_minus_face_m": leading,
        "trailing_support_minus_face_m": trailing,
        "interior_witness_in_fixed_solid": inside,
    }


def check_source(asset, blob, states):
    from angrid.geometry.assets.source_mesh import load_source_part_meshes

    parts = {part["part_id"]: part for part in asset["parts"]}
    sphere, cube = load_source_part_meshes(blob, asset, [parts["A001"], parts["A002"]])
    if not np.any(np.all(cube.face_normals == [1., 0., 0.], axis=1)):
        raise ValueError("The chosen +X direction must be a face normal of the actual cube.")
    sphere_half, cube_half = sphere.extents[0] / 2, cube.extents[0] / 2
    measured = []
    for state in states:
        offset = state["offset_m"]
        values = {"leading_support_minus_face_m": offset + sphere_half - cube_half,
                  "trailing_support_minus_face_m": offset - sphere_half - cube_half}
        for key, value in values.items():
            low, high = state[key]
            if not low <= value <= high:
                raise ValueError(f"Source support {value} falls outside {key} at offset {offset}.")
        measured.append({"offset_m": offset, **values})
    return {"method": "transformed_source_vertices_after_cell_query", "support_values": measured}


def run(pitch, verify):
    asset, blob = import_glb(SOURCE, pitch, ["A001", "A002"])
    summaries = {}
    for part in asset["parts"]:
        if part_volume_status(part) != "solid_for_closed_meshes":
            raise ValueError("The imported occupancy has no solid certificate.")
        summaries[part["part_id"]] = summarize(part["octree"])
    states = [classify(summaries["A001"], summaries["A002"], distance) for distance in OFFSETS_M]
    result = {
        "source_path": SOURCE,
        "source_sha256": asset["source"]["sha256"],
        "asset_ref": asset["asset_ref"],
        "cell_size_m": pitch,
        "axis": "+X, asset-local Z-up",
        "center_definition": "axis-aligned support midpoint per object",
        "part_summaries": summaries,
        "states": states,
    }
    if verify:
        result["independent_check"] = check_source(asset, blob, states)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pitch", type=float, nargs="+", default=[.125, .0625])
    parser.add_argument("--out", type=Path)
    parser.add_argument("--check-source", action="store_true")
    args = parser.parse_args()
    runs = [run(pitch, args.check_source) for pitch in args.pitch]
    data = json.dumps(runs, indent=2, allow_nan=False)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(data + "\n", encoding="utf-8")
    else:
        print(data)


if __name__ == "__main__":
    main()
