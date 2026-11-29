"""Q09 decision slice: pick anonymous room regions to inspect for a chair.

Every policy sees the same three projections and local boxes. Source face
ownership is held by the scorer. Re-encoding the same room tests input
representation sensitivity, not generalization to a different room.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from itertools import combinations
import math
import random
from time import perf_counter

from angrid.geometry.assets.voxel_assets import _decode_morton
from experiments.jev_selection.run import _fixture, _walk_selected


# (voxel pitch in m, candidate depth, triangle permutation seed, public ID seed)
VARIANTS = {
    "coarse": (0.25, 2, 4101, 17),
    "relabelled": (0.25, 2, 4101, 29),
    "fine": (0.10, 2, 4101, 17),
}


@dataclass
class RegionCase:
    name: str
    state: dict
    fixture: dict
    addresses: dict
    # Reuse a complete first receipt for reporting without running that probe again.
    probe_walks: dict = field(default_factory=dict, repr=False)


def build_case(variant: str) -> RegionCase:
    pitch, depth, mesh_seed, id_seed = VARIANTS[variant]
    fixture = _fixture(pitch, mesh_seed, depth)
    if not fixture["full_walk"]["complete"] or not fixture["targets"]["chair"]:
        raise ValueError("Incomplete full walk or empty private chair ground truth")
    candidates = fixture["candidates"]
    addresses = {rid: addr for addr, rid in candidates["address_to_id"].items()}
    rng = random.Random(id_seed)
    rows = list(candidates["regions"])
    rng.shuffle(rows)
    public_addresses = {}
    public_regions = []
    for i, row in enumerate(rows):
        token = f"R{i:03d}"
        public_addresses[token] = addresses[row["id"]]
        public_regions.append({
            "id": token, "bounds_m": row["bounds_local_m"],
            "projections": row["projections"],
        })
    rng.shuffle(public_regions)
    state = {
        "task": "Pick the first octree region to inspect for the chair in an anonymous room. "
                "Prefer the region containing most of its surface, including back, seat and legs.",
        "axes": "Local XYZ metres, positive Z up. Image columns go toward +X in XY and XZ, "
                "toward +Y in YZ; rows run from largest to smallest Y or Z.",
        "legend": "# marks at least one boundary voxel along a projection ray, . marks none. "
                  "Each image is cropped to the corresponding local bounds.",
        "voxel_pitch_m": pitch, "candidate_depth": depth, "regions": public_regions,
    }
    return RegionCase(variant, state, fixture, public_addresses)


def request_parts(case: RegionCase) -> tuple[dict, dict]:
    criteria = {r["id"]: f"Inspect region {r['id']} first." for r in case.state["regions"]}
    return case.state, {
        "next_region": {"type": "choice", "instructions": case.state["task"], "criteria": criteria}
    }


def _probe(case, rid):
    if rid not in case.addresses:
        raise ValueError("Unknown probe ID for this case")
    if rid not in case.probe_walks:
        depth, morton = case.addresses[rid]
        fixture = case.fixture
        start = perf_counter()
        walk = _walk_selected(fixture["part"], [{"depth": depth, "morton": morton}],
                              fixture["node_lookup"])
        elapsed = perf_counter() - start
        if not walk["complete"]:
            raise ValueError("Probe walk is incomplete")
        case.probe_walks[rid] = (walk, elapsed)
    return case.probe_walks[rid]


def follow_up(case: RegionCase, first_id: str) -> tuple[dict, dict]:
    """Issue the scheduled second probe after an anonymous first walk, for every first ID."""
    walk, _ = _probe(case, first_id)
    depth, morton = case.addresses[first_id]
    max_depth = case.fixture["part"]["octree"]["max_depth"]
    side = 1 << (max_depth - depth)
    origin = [v * side for v in _decode_morton(morton, depth)]
    nx = min(8, side)
    nz = min(4, side)
    bands = [set() for _ in range(nz)]
    for cell in walk["cells"]:
        if cell["state"] != "boundary":
            continue
        # Octree support cubes are half-open in finest voxel indices. Mark
        # all bins touched by a boundary leaf; a marked bin is possible support.
        scale = 1 << (max_depth - cell["depth"])
        coords = _decode_morton(cell["morton"], cell["depth"])
        ranges = []
        for coord, offset, bins in zip(coords, origin, (nx, nx, nz)):
            lo = coord * scale - offset
            ranges.append(range(lo * bins // side, ((lo + scale) * bins - 1) // side + 1))
        for z in ranges[2]:
            bands[z].update((x, y) for x in ranges[0] for y in ranges[1])
    rows = case.state["regions"]
    bounds = next(r["bounds_m"] for r in rows if r["id"] == first_id)
    receipt = {
        "probed_id": first_id, "bounds_m": bounds, "walk_visits": walk["visited_nodes"],
        "slices_explanation": "Top-down XY maps in equal-height Z bands, lowest to highest. "
                              "# is a bin overlapped by a stored boundary leaf, . has none. "
                              "Each map has +X right and +Y up.",
        "xy_by_z_band": [
            ["".join("#" if (x, y) in pixels else "." for x in range(nx))
             for y in reversed(range(nx))] for pixels in bands
        ],
    }
    task = ("Choose one remaining region to inspect for additional chair surface. "
            "Use the first probe's height-banded evidence to decide where the chair could "
            "continue, or where to search if the first region mainly shows other geometry.")
    remaining = [r for r in rows if r["id"] != first_id]
    state = {**case.state, "task": task, "first_probe": receipt, "regions": remaining}
    criteria = {r["id"]: f"Inspect additional region {r['id']}." for r in remaining}
    return state, {"next_region": {"type": "choice", "instructions": task, "criteria": criteria}}


def score_pair(case: RegionCase, first: str, second: str) -> dict:
    """Score two independent branch walks, charging shared ancestors on each walk."""
    if first == second:
        raise ValueError("The second probe must inspect a remaining region")
    probes = [_probe(case, rid) for rid in (first, second)]
    counted = [walk["visited_nodes"] for walk, _ in probes]
    reads = [walk["node_reads"] for walk, _ in probes]
    seen = set().union(*(_source_refs(case.fixture, walk) for walk, _ in probes))
    target = case.fixture["targets"]["chair"]
    found = len(target & seen)
    return {
        "ids": [first, second], "chair_faces_found": found, "chair_faces_total": len(target),
        "all_faces_found": len(seen),
        "chair_fraction_of_found": round(found / len(seen), 6) if seen else None,
        "face_recall": round(found / len(target), 6), "visits_per_walk": counted,
        "node_reads_per_walk": reads, "selected_walk_visits": sum(counted),
        "coarse_plus_selected_walk_visits": case.fixture["candidates"]["enumeration_nodes"] + sum(counted),
        "selected_walk_seconds": round(sum(seconds for _, seconds in probes), 6),
    }


def _interrupted_pixels(rows):
    """Count occupied pixels outside uninterrupted projected rows and columns."""
    solid_cols = {i for i, col in enumerate(zip(*rows)) if all(c == "#" for c in col)}
    return sum(1 for row in rows if "." in row
               for i, char in enumerate(row) if char == "#" and i not in solid_cols)


def _source_refs(fixture, walk):
    if not walk["complete"]:
        raise ValueError("Region walk hit its node budget")
    refs = set()
    for cell in walk["cells"]:
        node = fixture["node_lookup"][(cell["evidence_depth"], cell["evidence_morton"])]
        refs.update(node.get("surface_refs", ()))
    return refs


def score_selection(case, ids):
    """Run a single walk over the union of the supplied regions and score its faces."""
    fixture = case.fixture
    selected = [{"depth": case.addresses[i][0], "morton": case.addresses[i][1]} for i in ids]
    start = perf_counter()
    walk = _walk_selected(fixture["part"], selected, fixture["node_lookup"])
    walk_seconds = perf_counter() - start
    target = fixture["targets"]["chair"]
    seen = _source_refs(fixture, walk)
    found = len(target & seen)
    return {
        "ids": list(ids), "chair_faces_found": found, "chair_faces_total": len(target),
        "all_faces_found": len(seen),
        "chair_fraction_of_found": round(found / len(seen), 6) if seen else None,
        "face_recall": round(found / len(target), 6),
        "selected_walk_visits": walk["visited_nodes"],
        "coarse_plus_selected_walk_visits": fixture["candidates"]["enumeration_nodes"] + walk["visited_nodes"],
        "selected_walk_seconds": round(walk_seconds, 6),
    }


def score_answers(case: RegionCase, answers: dict) -> dict:
    """Evaluate the model's selected region and a second probability-ranked probe."""
    answer = answers["next_region"]
    choice = answer["choice"]
    scores = answer["probabilities"]
    if (answer.get("type") != "choice" or choice not in case.addresses
            or not isinstance(scores, dict) or set(scores) != set(case.addresses)):
        raise ValueError("Expected a Choice and probabilities for exactly the supplied region IDs")
    if any(type(p) not in (float, int) or not math.isfinite(p) or not 0 <= p <= 1
           for p in scores.values()):
        raise ValueError("Choice probabilities must be finite numbers in [0, 1]")
    remaining = sorted((rid for rid in scores if rid != choice),
                       key=lambda rid: (-scores[rid], case.addresses[rid]))
    return {"top_1": score_selection(case, [choice]),
            "top_2": score_selection(case, [choice, remaining[0]])}


def baselines(case: RegionCase) -> dict:
    fixture = case.fixture
    candidates = fixture["candidates"]
    target = fixture["targets"]["chair"]
    true_faces = {rid: target & candidates["truth_face_refs"][addr]
                  for rid, addr in case.addresses.items()}
    full_found = len(target & _source_refs(fixture, fixture["full_walk"]))
    start = perf_counter()
    scores = {r["id"]: sum(_interrupted_pixels(r["projections"][view])
                           for view in ("xz_front", "yz_side")) for r in case.state["regions"]}
    # Spatial address breaks ties identically across the relabelling trial.
    ordered = sorted(scores, key=lambda rid: (-scores[rid], case.addresses[rid]))
    ranking_seconds = perf_counter() - start
    start = perf_counter()
    pixel_counts = {
        row["id"]: sum(line.count("#") for view in row["projections"].values() for line in view)
        for row in case.state["regions"]
    }
    by_density = sorted(pixel_counts, key=lambda rid: (-pixel_counts[rid], case.addresses[rid]))
    density_seconds = perf_counter() - start
    heuristic = {}
    oracle = {}
    spatial_order = sorted(true_faces, key=case.addresses.__getitem__)
    for k in (1, 2):
        # Enumerate every size-k subset, optimizing union coverage rather than
        # adding counts that double-charge source faces crossing region bounds.
        best = max(combinations(spatial_order, k),
                   key=lambda subset: len(set().union(*(true_faces[rid] for rid in subset))))
        oracle[f"top_{k}"] = score_selection(case, best)
        heuristic[f"top_{k}"] = score_selection(case, ordered[:k])
    return {
        "variant": case.name, "voxel_pitch_m": case.state["voxel_pitch_m"],
        "candidate_depth": case.state["candidate_depth"], "candidate_count": len(scores),
        "mesh_sha256": fixture["anonymous_sha256"],
        "full_walk": {"chair_faces_found": full_found, "chair_faces_total": len(target),
                      "face_recall": round(full_found / len(target), 6),
                      "visits": fixture["full_walk"]["visited_nodes"],
                      "seconds": round(fixture["full_walk_seconds"], 6)},
        "coarse_walk_visits": candidates["enumeration_nodes"],
        "encoding_boundary_leaves": candidates["leaf_count"],
        "enumeration_and_encoding_seconds": round(candidates["enumeration_seconds"], 6),
        "heuristic_ranking_seconds": round(ranking_seconds, 6),
        "heuristic": heuristic, "oracle": oracle,
        "heuristic_sequential": score_pair(case, *ordered[:2]),
        "density_ranking_seconds": round(density_seconds, 6),
        "density_first": score_selection(case, by_density[:1]),
        "density_top_2": score_selection(case, by_density[:2]),
    }
