"""Local octree branch observations and independent surface-area verification."""

from dataclasses import dataclass
from itertools import combinations
import random
from time import perf_counter

import numpy as np
import trimesh

from angrid.geometry.assets.voxel_assets import _cell_bounds, _decode_morton
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.queries.cell_selection import walk_selection
from angrid.geometry.spatial.surface_patches import clip_triangle_to_box


TASKS = {
    "pegs": ("Find a child region containing part of a downward-projecting docking foot on the "
             "underside. Prefer covering a substantial part of a foot over the main body or fins."),
    "sockets": ("Find a child region containing part of a recessed receiving socket in the "
                "upper deck. Prefer its inner walls or cavity floor over the surrounding flat deck."),
}


@dataclass
class TreeIndex:
    triangles: np.ndarray
    bounds: list
    tree: dict
    lookup: dict
    build_seconds: float


@dataclass
class Observation:
    state: dict
    questions: dict
    choices: dict
    visits: int
    reads: int


def build_tree(triangles):
    started = perf_counter()
    triangles = np.asarray(triangles, dtype=float)
    bounds = [triangles.min(axis=(0, 1)).tolist(), triangles.max(axis=(0, 1)).tolist()]
    pitch = float(np.max(np.subtract(bounds[1], bounds[0]))) / 40
    # Invert the project's glTF Y-up to asset Z-up conversion before import.
    xyz = triangles.reshape(-1, 3)
    y_up = np.column_stack((xyz[:, 0], xyz[:, 2], -xyz[:, 1]))
    mesh = trimesh.Trimesh(vertices=y_up, faces=np.arange(len(xyz)).reshape(-1, 3), process=False)
    scene = trimesh.Scene()
    scene.add_geometry(mesh, geom_name="mesh", node_name="object")
    asset = voxelize_glb(scene.export(file_type="glb"), pitch, preserve_origin=True)
    part = asset["parts"][0]
    if not np.allclose([part["bounds_m"]["min"], part["bounds_m"]["max"]], bounds, atol=1e-5):
        raise ValueError("Public octree and private triangles have different coordinate frames")
    tree = part["octree"]
    lookup = {(node["depth"], node["morton"]): node for node in tree["nodes"]}
    return TreeIndex(triangles, bounds, tree, lookup, perf_counter() - started)


def node_bounds(index, address):
    return [list(x) for x in _cell_bounds(index.tree, *address)]


def full_walk_cost(index):
    started = perf_counter()
    walk = walk_selection(index.tree, lambda d, m: index.lookup.get((d, m)),
                          max_nodes=1 + 8 * len(index.lookup), accepted_states={"boundary"})
    if not walk["complete"]:
        raise RuntimeError("Full-tree reference traversal did not complete")
    return {"visited_nodes": walk["visited_nodes"], "node_reads": walk["node_reads"],
            "max_depth": index.tree["max_depth"], "finest_pitch_m": index.tree["finest_cell_size_m"],
            "depth3_cell_width_m": index.tree["root_size_m"] / 8,
            "walk_seconds": perf_counter() - started}


def _xy_height_map(occupied, highest):
    size = occupied.shape[0]
    grid = np.full((size, size), -1)
    for z in (range(size) if highest else reversed(range(size))):
        grid[occupied[:, :, z]] = z
    rows = ["".join("." if v < 0 else str(v) for v in grid[:, y])
            for y in reversed(range(size))]
    return rows, grid


def _describe_child(index, addr, occupied):
    lo, hi = np.asarray(node_bounds(index, addr))
    z = np.nonzero(occupied)[2]
    size = occupied.shape[2]
    low_rows, _ = _xy_height_map(occupied, highest=False)
    high_rows, high = _xy_height_map(occupied, highest=True)
    # Adjacent occupied columns at different elevations mark a local step or slope.
    differences = 0
    for first, second in ((high[:-1], high[1:]), (high[:, :-1], high[:, 1:])):
        differences += int(np.sum((first >= 0) & (second >= 0) & (first != second)))
    return {
        "bounds_m": [lo.round(6).tolist(), hi.round(6).tolist()],
        "possible_surface_z_m": [round(lo[2] + z.min() * (hi[2] - lo[2]) / size, 6),
                                 round(lo[2] + (z.max() + 1) * (hi[2] - lo[2]) / size, 6)],
        "occupied_xy_columns": int(np.count_nonzero(high >= 0)),
        "top_height_steps": differences, "xy_lowest": low_rows, "xy_highest": high_rows,
    }


def observe_children(index, parent, kind, seed=17):
    parent = tuple(parent)
    depth, morton = parent
    state = {"task": TASKS[kind], "frame": "Object-local metres, Z up.",
             "object_bounds_m": index.bounds, "parent_bounds_m": node_bounds(index, parent),
             "parent_depth": depth,
             "map_legend": "Each pair of XY maps shows the lowest and highest potentially "
                           "surface-bearing height bin per column, numbered bottom to top within "
                           "that child. A dot has no observed candidate. X increases right; Y up. "
                           "Mixed coarse bins can include material and empty space.",
             "candidates": []}
    parent_node = index.lookup.get(parent, {})
    if "child_mask" not in parent_node:
        return Observation(state, {}, {}, 0, 0)
    child_depth = depth + 1
    detail = min(index.tree["max_depth"], child_depth + 3)
    side = 1 << (detail - child_depth)
    walk = walk_selection(index.tree, lambda d, m: index.lookup.get((d, m)),
                          regions=[{"depth": depth, "morton": morton}], max_nodes=65_536,
                          stop_depth=detail, accepted_states={"boundary", "mixed"})
    if not walk["complete"]:
        raise RuntimeError("Local octree observation exceeded its node budget")
    masks = {}
    for cell in walk["cells"]:
        d, m = cell["depth"], cell["morton"]
        if not child_depth <= d <= detail:
            raise ValueError("Stored surface leaf cannot be localized to a child")
        child = m >> (3 * (d - child_depth))
        mask = masks.setdefault(child, np.zeros((side, side, side), dtype=bool))
        suffix = m & ((1 << (3 * (d - child_depth))) - 1)
        coords = _decode_morton(suffix, d - child_depth)
        width = 1 << (detail - d)
        mask[tuple(slice(v * width, (v + 1) * width) for v in coords)] = True
    order = list(sorted(masks))
    rng = random.Random((seed * 1009 + depth) * 1009 + morton)
    rng.shuffle(order)
    choices = {}
    for i, child in enumerate(order):
        candidate = f"C{i + 1}"
        addr = child_depth, child
        choices[candidate] = addr
        state["candidates"].append({"id": candidate, **_describe_child(index, addr, masks[child])})
    rng.shuffle(state["candidates"])
    questions = _question(state["candidates"], kind)
    return Observation(state, questions, choices, walk["visited_nodes"], walk["node_reads"])


def _question(rows, kind):
    if not rows:
        return {}
    return {"choose_child": {
        "type": "choice", "instructions": TASKS[kind] + " Rank the listed children for this target.",
        "criteria": {r["id"]: f"Expand region {r['id']}." for r in rows},
    }}


def observe_frontier(index, parents, kind, seed=17):
    if len(parents) == 1:
        return observe_children(index, parents[0], kind, seed)
    if not parents or len({p[0] for p in parents}) != 1 or len(set(map(tuple, parents))) != len(parents):
        raise ValueError("Expected distinct nonempty parents at the same depth")
    opened = [observe_children(index, p, kind, seed) for p in parents]
    rows = [(o.choices[r["id"]], r) for o in opened for r in o.state["candidates"]]
    rng = random.Random(seed + 41 * sum((1 + p[1]) ** 2 for p in parents))
    rng.shuffle(rows)
    choices = {}
    candidates = []
    for i, (address, row) in enumerate(rows):
        token = f"C{i + 1}"
        choices[token] = address
        candidates.append({**row, "id": token})
    rng.shuffle(candidates)
    state = {**opened[0].state, "parent_bounds_m": [o.state["parent_bounds_m"] for o in opened],
             "candidates": candidates}
    return Observation(state, _question(candidates, kind), choices,
                       sum(o.visits for o in opened), sum(o.reads for o in opened))


def baseline_ranking(obs, kind):
    """Use extremal height, then visible deck relief and spatial address for ties."""
    def key(row):
        lo, hi = row["possible_surface_z_m"]
        height = lo if kind == "pegs" else -hi
        return height, -row["top_height_steps"], obs.choices[row["id"]]
    return [row["id"] for row in sorted(obs.state["candidates"], key=key)]


def baseline_choice(obs, kind):
    return baseline_ranking(obs, kind)[0]


def _areas_in_box(triangles, lo, hi):
    """Clip target triangles geometrically; voxel surface references never enter this score."""
    full = 0.5 * np.linalg.norm(np.cross(triangles[:, 1] - triangles[:, 0],
                                        triangles[:, 2] - triangles[:, 0]), axis=1)
    face_lo, face_hi = triangles.min(axis=1), triangles.max(axis=1)
    inside = np.all((face_lo >= lo) & (face_hi <= hi), axis=1)
    possible = np.all((face_hi >= lo) & (face_lo <= hi), axis=1)
    area = float(np.sum(full[inside]))
    for tri in triangles[possible & ~inside]:
        patch = clip_triangle_to_box(tri, lo, hi)
        if patch and patch["dimension"] == 2:
            p = np.asarray(patch["vertices_m"])
            area += float(np.linalg.norm(np.cross(p[1:-1] - p[0], p[2:] - p[0]), axis=1).sum() * 0.5)
    return area, float(np.sum(full))


def score_node(index, address, groups, centers=None):
    bounds = node_bounds(index, address)
    lo, hi = np.asarray(bounds)
    root_hi = np.asarray(node_bounds(index, (0, 0))[1])
    parts = {}
    covered_area = total_area = 0.0
    for group, ids in groups.items():
        area, total = _areas_in_box(index.triangles[sorted(ids)], lo, hi)
        if total <= 0:
            raise ValueError("Expected nonempty surface-area ground truth")
        item = {"covered_area_m2": area, "target_area_m2": total,
                "area_fraction": min(1.0, area / total)}
        if centers is not None:
            center = np.asarray(centers[group])
            item["center_inside"] = bool(np.all((lo <= center) &
                                                 ((center < hi) | ((center == hi) & (hi == root_hi)))))
            item["center_distance_to_box_m"] = float(np.linalg.norm(np.maximum(np.maximum(lo - center, center - hi), 0)))
        parts[group] = item
        covered_area += area
        total_area += total
    return {"address": list(address), "bounds_m": bounds, "per_feature": parts,
            "target_area_fraction": min(1.0, covered_area / total_area),
            "features_touched": sum(r["area_fraction"] > 1e-9 for r in parts.values()),
            "features_complete": sum(r["area_fraction"] >= 1 - 1e-8 for r in parts.values()),
            "centers_inside": sum(r["center_inside"] for r in parts.values()) if centers is not None else None}


def score_nodes(index, addresses, groups, centers=None):
    """Union of equal-depth cells with exact subtraction of shared coplanar surface area."""
    addresses = list(map(tuple, addresses))
    if not addresses or len(set(addresses)) != len(addresses) or len({a[0] for a in addresses}) != 1:
        raise ValueError("Expected distinct nonempty cells at one depth")
    rows = [score_node(index, a, groups, centers) for a in addresses]
    boxes = [np.asarray(row["bounds_m"]) for row in rows]
    shared = []
    for a, b in combinations(boxes, 2):
        lo, hi = np.maximum(a[0], b[0]), np.minimum(a[1], b[1])
        sides = hi - lo
        if np.all(sides >= 0) and np.count_nonzero(sides == 0) == 1:
            axis = int(np.flatnonzero(sides == 0)[0])
            shared.append((axis, lo[axis], a))
    parts = {}
    covered = total = 0.0
    for group, ids in groups.items():
        feature_rows = [r["per_feature"][group] for r in rows]
        area = sum(r["covered_area_m2"] for r in feature_rows)
        denom = feature_rows[0]["target_area_m2"]
        tris = index.triangles[sorted(ids)]
        for axis, plane, box in shared:
            coplanar = np.all(tris[:, :, axis] == plane, axis=1)
            if np.any(coplanar):
                area -= _areas_in_box(tris[coplanar], *box)[0]
        item = {"covered_area_m2": max(0.0, area), "target_area_m2": denom,
                "area_fraction": min(1.0, max(0.0, area / denom))}
        if centers is not None:
            item["center_inside"] = any(r["center_inside"] for r in feature_rows)
            item["center_distance_to_box_m"] = min(r["center_distance_to_box_m"] for r in feature_rows)
        parts[group] = item
        covered += item["covered_area_m2"]
        total += denom
    return {"addresses": [list(a) for a in addresses], "bounds_m": [r["bounds_m"] for r in rows],
            "target_area_fraction": min(1.0, covered / total), "per_feature": parts,
            "features_touched": sum(r["area_fraction"] > 1e-9 for r in parts.values()),
            "features_complete": sum(r["area_fraction"] >= 1 - 1e-8 for r in parts.values()),
            "centers_inside": sum(r["center_inside"] for r in parts.values()) if centers is not None else None}


def best_depth3(index, groups, centers=None):
    """Enumerate all 512 equal-depth cells; maximize total target area, with separate group limits."""
    rows = [score_node(index, (3, m), groups, centers) for m in range(512)]
    rows.sort(key=lambda r: -r["target_area_fraction"])
    positive = [r for r in rows if r["target_area_fraction"] > 0.0]
    if not positive:
        raise ValueError("Depth-three tree boxes missed every annotated surface")
    width = min(3, len(positive))
    best_three = score_nodes(index, [r["address"] for r in positive[:width]], groups, centers)
    # Summed area is an upper bound when a target face lies on a cell boundary.
    # Compare only triples that can beat the current exact union.
    for subset in combinations(positive, width):
        if sum(r["target_area_fraction"] for r in subset) <= best_three["target_area_fraction"] + 1e-12:
            continue
        candidate = score_nodes(index, [r["address"] for r in subset], groups, centers)
        if candidate["target_area_fraction"] > best_three["target_area_fraction"]:
            best_three = candidate
    best = rows[0]
    return {**best, "max_features_touched": max(r["features_touched"] for r in rows),
            "max_features_complete": max(r["features_complete"] for r in rows),
            "max_centers_inside": max(r["centers_inside"] for r in rows) if centers is not None else None,
            "best_three": best_three}
