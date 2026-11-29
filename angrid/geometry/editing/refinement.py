"""Source-backed subdivision of immutable asset-local octree regions."""

from copy import deepcopy
import math

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.adaptive import Frontier
from ..assets.cell_refinement import split_boundary_cell
from ..assets.source_mesh import load_source_part_mesh
from ..assets.volume import effective_import_report, part_volume_status
from ..assets.voxel_assets import (
    MAX_OCTREE_DEPTH, MAX_SURFACE_REFS_PER_ASSET, _asset_digest, _cell_bounds, validate_voxel_asset,
)


class _PartRefinement:
    def __init__(self, asset, source_bytes, part_id, source_mesh=None):
        validate_voxel_asset(asset)
        self.part = next((item for item in asset["parts"] if item["part_id"] == part_id), None)
        if self.part is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        if self.part.get("surface_evidence", {}).get("candidate_coverage") != "conservative":
            raise WorldError("boundary leaf refinement requires conservative source-surface coverage")
        self.asset = asset
        self.source_bytes = source_bytes
        self.source_mesh = source_mesh
        self.tree = self.part["octree"]
        self.nodes = {(n["depth"], n["morton"]): n for n in self.tree["nodes"]}
        self.total_refs = sum(len(n.get("surface_refs", ())) for p in asset["parts"]
                              for n in p["octree"]["nodes"])
        self.triangles = None
        self.triangle_lower = None
        self.triangle_upper = None
        self.topology = None
        self.steps = []
        self.last_triangle_tests = 0
        self.last_triangle_tests_evaluated = 0
        self.last_split_children = None

    def split(self, depth, morton, triangle_budget=None):
        """Classify all eight children before applying an atomic replacement."""
        self.last_triangle_tests = 0
        self.last_triangle_tests_evaluated = 0
        self.last_split_children = None
        if depth >= MAX_OCTREE_DEPTH:
            return "depth_limit"
        parent = self.nodes.get((depth, morton))
        if parent is None or parent.get("state") != "boundary":
            raise WorldError("the requested address must name a stored boundary leaf")
        if self.triangles is None:
            import numpy as np
            from ..topology.solid_topology import SolidTopology
            mesh = self.source_mesh if self.source_mesh is not None else load_source_part_mesh(
                self.source_bytes, self.asset, self.part)
            self.triangles = mesh.triangles
            self.triangle_lower = self.triangles.min(axis=1)
            self.triangle_upper = self.triangles.max(axis=1)
            if (part_volume_status(self.part) == "solid_for_closed_meshes"
                    or (self.part.get("closed_mesh") and not self.part.get("solid_topology"))):
                self.topology = SolidTopology.from_mesh(mesh)
        split = split_boundary_cell(
            self.tree, parent, self.triangles, self.triangle_lower, self.triangle_upper,
            classify_clear_point=self.topology.classify_clear_point if self.topology else None,
            triangle_budget=triangle_budget, existing_surface_refs=self.total_refs,
            max_surface_refs=MAX_SURFACE_REFS_PER_ASSET,
        )
        self.last_triangle_tests = split["triangle_tests_charged"]
        self.last_triangle_tests_evaluated = split["triangle_tests_evaluated"]
        if split["stop_reason"]:
            return split["stop_reason"]
        children = split["children"]
        self.last_split_children = children
        refs = parent["surface_refs"]
        ref_delta = sum(len(c.get("surface_refs", ())) for c in children) - len(refs)
        self.total_refs += ref_delta
        default = self.tree["default_leaf_state"]
        states = {c["state"] for c in children}
        if len(states) == 1 and "boundary" not in states:
            replacement = {"state": children[0]["state"]}
        else:
            mask = 0
            for octant, child in enumerate(children):
                if child["state"] != default:
                    self.nodes[depth + 1, child["morton"]] = child
                    mask |= 1 << octant
            replacement = {"child_mask": mask}
        self.nodes[depth, morton] = {"depth": depth, "morton": morton, **replacement}
        width = math.ldexp(self.tree["root_size_m"], -depth)
        self.steps.append({"part_id": self.part["part_id"], "parent_depth": depth,
                           "parent_morton": morton, "parent_size_m": width, "child_size_m": width / 2,
                           "method": "closed_box_triangle_clip_v1"})
        return None

    def finish(self):
        if not self.steps:
            return self.asset
        result = deepcopy(self.asset)
        part = next(item for item in result["parts"] if item["part_id"] == self.part["part_id"])
        tree = part["octree"]
        tree["nodes"] = [deepcopy(self.nodes[address]) for address in sorted(self.nodes)]
        tree["max_depth"] = max(self.tree["max_depth"], tree["nodes"][-1]["depth"])
        tree["finest_cell_size_m"] = math.ldexp(tree["root_size_m"], -tree["max_depth"])
        result["finest_cell_size_m"] = min(p["octree"].get("finest_cell_size_m", p["octree"]["cell_size_m"])
                                           for p in result["parts"])
        result.setdefault("refinement_history", []).extend(self.steps)
        if "import_report" in result:
            result["import_report"] = effective_import_report(result)
        result["asset_ref"] = _asset_digest(result)
        return validate_voxel_asset(result)


def refine_boundary_leaf(asset, source_bytes, part_id, depth, morton):
    if type(depth) is not int or type(morton) is not int:
        raise WorldError("boundary leaf address must use integer depth and Morton values")
    editor = _PartRefinement(asset, source_bytes, part_id)
    reason = editor.split(depth, morton)
    if reason:
        raise WorldError(f"boundary leaf refinement stopped: {reason}")
    return editor.finish()


def refine_region(asset, source_bytes, part_id, region_m, *, target_cell_size_m, max_child_tests,
                  max_triangle_tests=2_000_000, source_mesh=None):
    """Refine boundary leaves touching a closed local AABB, coarsest first.

    One attempted split costs eight child tests. Tree lookup/pruning is counted
    separately. Unknown volume can persist at any achieved surface resolution.
    Returns (immutable asset, report). An interrupted region can be resumed by
    passing the returned asset with the same region and target.
    """
    if (not isinstance(region_m, (list, tuple)) or len(region_m) != 2
            or any(not isinstance(row, (list, tuple)) or len(row) != 3
                   or not all(finite_number(x) for x in row) for row in region_m)
            or any(a > b for a, b in zip(*region_m))):
        raise WorldError("region_m must contain ordered finite minimum and maximum XYZ coordinates")
    if not finite_number(target_cell_size_m) or target_cell_size_m <= 0:
        raise WorldError("target_cell_size_m must be positive and finite")
    if type(max_child_tests) is not int or max_child_tests < 0:
        raise WorldError("max_child_tests must be a non-negative integer")
    if type(max_triangle_tests) is not int or max_triangle_tests < 0:
        raise WorldError("max_triangle_tests must be a non-negative integer")
    editor = _PartRefinement(asset, source_bytes, part_id, source_mesh)
    tree = editor.tree
    pending, unresolved, unknown = Frontier(), [], []
    visited = tests = triangle_tests = exact_triangle_tests = 0
    max_width = 0.0

    def intersects_region(lower, upper):
        return not any(b < lo or hi < a for a, b, lo, hi in zip(lower, upper, *region_m))

    def observe_cell(depth, morton, state, bounds=None):
        nonlocal max_width
        if bounds is None:
            bounds = _cell_bounds(tree, depth, morton)
        lower, upper = bounds
        if not intersects_region(lower, upper):
            return
        if state == "unknown":
            unknown.append({"depth": depth, "morton": morton})
        if state == "boundary":
            width = math.ldexp(tree["root_size_m"], -depth)
            if width > target_cell_size_m:
                pending.push((depth, morton), (depth, morton))
            else:
                max_width = max(max_width, width)

    def visit(depth, morton, bounds=None):
        nonlocal visited
        visited += 1
        if bounds is None:
            bounds = _cell_bounds(tree, depth, morton)
        if not intersects_region(*bounds):
            return
        node = editor.nodes.get((depth, morton), {})
        if "child_mask" in node:
            for octant in range(8):
                child_morton = morton * 8 + octant
                child_bounds = _cell_bounds(tree, depth + 1, child_morton)
                if intersects_region(*child_bounds):
                    visit(depth + 1, child_morton, child_bounds)
            return
        state = node.get("state", tree["default_leaf_state"])
        observe_cell(depth, morton, state, bounds)

    visit(0, 0)
    while pending:
        _, (depth, morton) = pending.pop()
        if depth >= MAX_OCTREE_DEPTH:
            reason = "depth_limit"
        elif tests + 8 > max_child_tests:
            reason = "child_test_budget"
        else:
            remaining_triangle_tests = max_triangle_tests - triangle_tests
            tests += 8
            reason = editor.split(depth, morton, remaining_triangle_tests)
            triangle_tests += editor.last_triangle_tests
            exact_triangle_tests += editor.last_triangle_tests_evaluated
        if reason:
            unresolved.append({"depth": depth, "morton": morton, "reason": reason})
            max_width = max(max_width, math.ldexp(tree["root_size_m"], -depth))
        else:
            replacement = editor.nodes[depth, morton]
            if "child_mask" in replacement:
                for child in editor.last_split_children:
                    observe_cell(child["depth"], child["morton"], child["state"])
            else:
                observe_cell(depth, morton, replacement["state"])
    result = editor.finish()
    reasons = sorted({item["reason"] for item in unresolved})
    return result, {
        "input_asset_ref": asset["asset_ref"], "asset_ref": result["asset_ref"], "part_id": part_id,
        "coordinate_space": "asset_local", "region_m": [list(row) for row in region_m],
        "target_cell_size_m": target_cell_size_m, "max_boundary_cell_size_m": max_width,
        "max_child_tests": max_child_tests, "child_tests_charged": tests, "visited_nodes": visited,
        "max_triangle_tests": max_triangle_tests, "triangle_tests_charged": triangle_tests,
        "triangle_tests_evaluated": exact_triangle_tests,
        "triangle_test_budget_scope": "exact_triangle_box_clipping; vectorized AABB prefiltering is uncharged",
        "splits": len(editor.steps), "met_surface_resolution": not unresolved,
        "stop_reason": ("target_cell_size_reached" if not reasons else
                        reasons[0] if len(reasons) == 1 else "multiple_limits"),
        "unresolved_boundary_leaves": unresolved, "unknown_volume_leaves": unknown,
    }
