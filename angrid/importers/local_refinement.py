"""Build finer occupancy only inside requested asset-local regions during import."""

import math

from ..core.errors import WorldError
from ..core.validation import finite_number
from ..geometry.assets.voxel_assets import MAX_OCTREE_DEPTH, _asset_digest
from ..geometry.editing.refinement import refine_region
from ..geometry.queries.cell_selection import broad_part_window


_XYZ = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
LOCAL_REFINEMENT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["regions"],
    "description": "At import, subdivide boundary leaves inside asset-local bounds from the same selected parts. "
                   "Child and triangle budgets apply across all requested regions.",
    "properties": {
        "scan_scope": {"enum": ["local", "whole_part_refinement"],
                       "description": "Voxel AI defaults to local. Use whole_part_refinement when the requested "
                                      "resolution must cover the entire part."},
        "regions": {"type": "array", "minItems": 1, "maxItems": 32, "items": {
            "type": "object", "required": ["part_id", "region_m", "target_cell_size_m"],
            "additionalProperties": False, "properties": {
                "part_id": {"type": "string", "minLength": 1},
                "region_m": {"type": "array", "items": _XYZ, "minItems": 2, "maxItems": 2},
                "target_cell_size_m": {"type": "number", "exclusiveMinimum": 0}}}},
        "max_child_tests": {"type": "integer", "minimum": 0, "maximum": 262144, "default": 4096},
        "max_triangle_tests": {"type": "integer", "minimum": 0, "maximum": 2000000, "default": 100000},
    },
}


def check_refinement_scope(regions, part_bounds, import_pitch):
    """Before voxelization, compare each requested box to its part at the target resolution."""
    for region in regions:
        if region["part_id"] not in part_bounds:
            raise WorldError("refinement part_id must identify an imported part")
        pitch = region["target_cell_size_m"]
        if pitch >= import_pitch:
            continue
        low, high = part_bounds[region["part_id"]]
        box = region["region_m"]
        # refine_region accepts closed boxes, including a single contact plane. Give zero-width
        # spans one grid position so broad_part_window can compare planar part envelopes too.
        upper = [b if b > a else a + pitch for a, b in zip(low, high)]
        query_upper = [b if b > a else a + pitch for a, b in zip(*box)]
        size = max(b - a for a, b in zip(low, upper))
        if size == 0:
            continue
        depth = max(0, min(MAX_OCTREE_DEPTH, math.floor(math.log2(size) - math.log2(pitch))))
        grid = {"origin_m": low, "root_size_m": size}
        spans = broad_part_window(grid, {"min": low, "max": upper}, [box[0], query_upper], depth)
        if spans and math.prod(b - a for a, b in spans) > 4096:
            raise WorldError(f"local_refinement covers almost the entire part {region['part_id']} at "
                             f"target_cell_size_m={pitch}. Use a feature-sized region_m. For a whole-part "
                             "resolution requirement set local_refinement.scan_scope=whole_part_refinement.")


def validate_refinement_options(options):
    props = LOCAL_REFINEMENT_SCHEMA["properties"]
    if not isinstance(options, dict) or set(options) - props.keys():
        raise WorldError("invalid local_refinement options")
    if "scan_scope" in options and options["scan_scope"] not in ("local", "whole_part_refinement"):
        raise WorldError("local_refinement.scan_scope must be local or whole_part_refinement")
    regions = options.get("regions")
    if not isinstance(regions, list) or not 1 <= len(regions) <= 32:
        raise WorldError("local_refinement requires 1 to 32 regions")
    for region in regions:
        if not isinstance(region, dict) or set(region) != {"part_id", "region_m", "target_cell_size_m"}:
            raise WorldError("each local_refinement region requires part_id, region_m and target_cell_size_m")
        if not isinstance(region["part_id"], str) or not region["part_id"]:
            raise WorldError("refinement part_id must identify an imported part")
        box = region["region_m"]
        if (not isinstance(box, (list, tuple)) or len(box) != 2 or
                any(not isinstance(row, (list, tuple)) or len(row) != 3 or not all(map(finite_number, row))
                    for row in box) or any(a > b for a, b in zip(*box))):
            raise WorldError("region_m must contain ordered finite minimum and maximum XYZ coordinates")
        if not finite_number(region["target_cell_size_m"]) or region["target_cell_size_m"] <= 0:
            raise WorldError("target_cell_size_m must be positive and finite")


def refine_import(manifest, source, options, meshes):
    props = LOCAL_REFINEMENT_SCHEMA["properties"]
    regions = options["regions"]
    budgets = {}
    for name in ("max_child_tests", "max_triangle_tests"):
        spec = props[name]
        limit = options.get(name, spec["default"])
        if type(limit) is not int or not 0 <= limit <= spec["maximum"]:
            raise WorldError(f"{name} must be a nonnegative integer up to {spec['maximum']}")
        budgets[name] = limit
    summaries = []
    for region in regions:
        if not meshes or meshes.get(region["part_id"]) is None:
            raise WorldError("refinement part_id must identify an imported part")
        manifest, report = refine_region(manifest, source, **region, **budgets, source_mesh=meshes[region["part_id"]])
        budgets["max_child_tests"] -= report["child_tests_charged"]
        budgets["max_triangle_tests"] -= report["triangle_tests_charged"]
        summary = {key: report[key] for key in (
            "part_id", "region_m", "target_cell_size_m", "max_boundary_cell_size_m", "splits", "child_tests_charged",
            "triangle_tests_evaluated", "stop_reason", "met_surface_resolution",
        )}
        summary["unresolved_leaves"] = len(report["unresolved_boundary_leaves"])
        summary["unknown_leaves"] = len(report["unknown_volume_leaves"])
        summaries.append(summary)
    manifest["import_report"]["local_refinement"] = {"coordinate_space": "asset_local", "phase": "source_import",
                                                     "regions": summaries}
    manifest["asset_ref"] = _asset_digest(manifest)
    return manifest
