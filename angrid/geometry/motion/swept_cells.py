"""Conservative interval rejection using the two parts' certified occupied octrees."""

from collections import deque
import math

import numpy as np

from ..assets.adaptive import octree_parts
from ..assets.volume import part_volume_status
from ..assets.voxel_assets import _cell_bounds
from ...core.errors import WorldError


class _Cells:
    def __init__(self, body):
        self.body = body
        _, self.tree, self.read = next(octree_parts(body.asset, body.part["part_id"]))
        self.cache = {}

    def cell(self, address):
        if address not in self.cache:
            depth, morton = address
            node = self.read(depth, morton)
            if node is None:
                raise WorldError("occupied octree child missing")
            lo, hi = np.asarray(_cell_bounds(self.tree, depth, morton))
            half = (hi - lo) * .5
            center = (lo + half + self.body.local_shift) @ self.body.local_frame.T
            extent = abs(self.body.local_frame) @ half
            children = [(depth + 1, 8 * morton + i) for i in range(8)
                        if node.get("child_mask", 0) & (1 << i)]
            self.cache[address] = center, extent, children
        return self.cache[address]


def refine_swept_candidates(moving, fixed, intervals, reference, budget, min_interval_deg):
    """Only exclude an angle interval if every possible material cell pair separates.

    At a candidate leaf pair boxes may still contain material or boundary contact.
    Such a pair cannot prove overlap. An angular split can improve the bound even
    after exhausting both stored trees.
    """
    for body in (moving, fixed):
        if (part_volume_status(body.part) != "solid_for_closed_meshes"
                or body.part["octree"]["default_leaf_state"] != "empty"
                or body.part.get("surface_evidence", {}).get("candidate_coverage") != "conservative"):
            return intervals, {"stop_reason": "no_certified_material_cell_cover"}

    first, second = _Cells(moving), _Cells(fixed)
    pending = deque(intervals)
    unresolved = []
    stats = {"cell_pair_tests": 0, "cell_pair_budget": budget, "excluded_angle_intervals": 0,
             "angular_bisections": 0, "min_interval_deg": min_interval_deg, "unresolved_leaf_samples": []}
    magnitude = max(1., moving.outer_radius, fixed.outer_radius)
    for cells in first, second:
        magnitude = max(magnitude, np.max(abs(cells.body.local_shift)), np.max(np.abs(cells.tree["origin_m"])),
                        cells.tree["root_size_m"], abs(cells.body.low), abs(cells.body.high))
    guard = 256 * math.ulp(magnitude) + moving.frame_guard + fixed.frame_guard
    while pending and stats["cell_pair_tests"] < budget:
        lo, hi, left, right = pending.popleft()
        mid = (lo + hi) * .5
        angle = math.radians(math.remainder(mid - reference, 360))
        cos, sin = math.cos(angle), math.sin(angle)
        rotation = np.array([[cos, -sin, 0], [sin, cos, 0], [0, 0, 1]])
        abs_rotation = abs(rotation)
        angle_roundoff = 8 * math.ulp(max(abs(lo), abs(hi), abs(reference), 360.))
        chord = 2 * math.sin(math.radians(hi - lo) / 4) + math.radians(angle_roundoff)
        pairs = [((0, 0), (0, 0))]
        leaf_pair = None
        while pairs and stats["cell_pair_tests"] < budget:
            a, b = pairs.pop()
            stats["cell_pair_tests"] += 1
            ca, ea, a_children = first.cell(a)
            cb, eb, b_children = second.cell(b)
            # Every point of A stays within this chord distance of its midpoint
            # pose for the entire interval. Axial coordinates remain constant.
            pad = chord * math.hypot(abs(ca[0]) + ea[0], abs(ca[1]) + ea[1])
            reach = abs_rotation @ ea + eb + guard
            reach[:2] += pad
            if np.any(abs(rotation @ ca - cb) > reach):
                continue
            if a_children and (not b_children or max(ea) >= max(eb)):
                pairs.extend((child, b) for child in a_children)
            elif b_children:
                pairs.extend((a, child) for child in b_children)
            else:
                leaf_pair = (a, b)
                break
        if not pairs and leaf_pair is None:
            stats["excluded_angle_intervals"] += 1
        elif leaf_pair and hi - lo > min_interval_deg and lo < mid < hi and stats["cell_pair_tests"] < budget:
            stats["angular_bisections"] += 1
            pending.extend(((lo, mid, left, True), (mid, hi, True, right)))
        else:
            unresolved.append((lo, hi, left, right))
            if leaf_pair and len(stats["unresolved_leaf_samples"]) < 3:
                stats["unresolved_leaf_samples"].append({"angle_range_deg": [lo, hi],
                                                         "moving_depth_morton": list(leaf_pair[0]),
                                                         "fixed_depth_morton": list(leaf_pair[1])})
    unresolved.extend(pending)
    stats["stop_reason"] = ("all_candidate_angles_excluded" if not unresolved else
                            "cell_pair_budget_reached" if stats["cell_pair_tests"] >= budget else
                            "material_cells_still_overlap")
    return unresolved, stats
