"""Build finer occupancy only inside requested asset-local regions during import."""

from ..core.errors import WorldError
from ..geometry.assets.voxel_assets import _asset_digest
from ..geometry.editing.refinement import refine_region


_XYZ = {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
LOCAL_REFINEMENT_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["regions"],
    "description": "At import, subdivide boundary leaves inside asset-local bounds from the same selected parts. "
                   "Child and triangle budgets apply across all requested regions.",
    "properties": {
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


def refine_import(manifest, source, options, meshes):
    props = LOCAL_REFINEMENT_SCHEMA["properties"]
    if not isinstance(options, dict) or set(options) - props.keys():
        raise WorldError("invalid local_refinement options")
    regions = options.get("regions")
    if not isinstance(regions, list) or not 1 <= len(regions) <= 32:
        raise WorldError("local_refinement requires 1 to 32 regions")
    budgets = {}
    for name in ("max_child_tests", "max_triangle_tests"):
        spec = props[name]
        limit = options.get(name, spec["default"])
        if type(limit) is not int or not 0 <= limit <= spec["maximum"]:
            raise WorldError(f"{name} must be a nonnegative integer up to {spec['maximum']}")
        budgets[name] = limit
    summaries = []
    for region in regions:
        if not isinstance(region, dict) or set(region) != {"part_id", "region_m", "target_cell_size_m"}:
            raise WorldError("each local_refinement region requires part_id, region_m and target_cell_size_m")
        if not isinstance(region["part_id"], str) or not meshes or meshes.get(region["part_id"]) is None:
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
