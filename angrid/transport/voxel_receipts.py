"""Present stored cell evidence, placement and edit history to voxel MCP clients."""

from ..persistence.records import step_summary
from ..protocol.tool_profiles import VOXEL_TOOLS


_IMPORT_COUNTS = ("part_count", "voxel_count", "solid_part_count", "surface_only_part_count", "unverified_part_count")


def _fields(value, names):
    return {key: value[key] for key in names if key in value}


def _asset_summary(asset, effective_report=None):
    """A state snapshot can contain complete source-indexed or analytic manifests."""
    view = _fields(asset, ("asset_ref", "kind", "unit", "up_axis", "voxel_size_m",
                           "finest_cell_size_m", "voxel_bounds_m"))
    if "source" in asset:
        # Registration is needed to restore the relative placement of separately imported parts.
        view["source"] = _fields(asset["source"], ("format", "path", "sha256", "coordinate_system", "source_to_asset"))
    report = effective_report if effective_report is not None else asset.get("import_report")
    if report is not None:
        view["import_report"] = _fields(report, (*_IMPORT_COUNTS, "local_refinement"))
    if "parts" in asset:
        parts = []
        for part in asset["parts"]:
            summary = _fields(part, ("part_id", "occupancy_semantics", "voxel_count", "octree_node_count",
                                     "prismatic_profile_summary"))
            if "prismatic_profile" in part:
                from ..geometry.io.prismatic_profile import profile_summary

                summary["prismatic_profile_summary"] = profile_summary(part["prismatic_profile"])
            if "radial_bounds" in part:
                summary["radial_bounds"] = {"coordinate_space": "asset_local", **_fields(
                    part["radial_bounds"], ("center_m", "inner_radius_m", "outer_radius_m"))}
            if "projection_grids" in part:
                summary["projection_grids"] = [_fields(grid, ("axis", "kind", "pitch_m", "encoding"))
                                               for grid in part["projection_grids"]]
            if "octree" in part:
                summary["octree"] = _fields(part["octree"], (
                    "max_depth", "origin_m", "root_size_m", "cell_size_m", "finest_cell_size_m",
                    "default_leaf_state", "occupied_cells", "solid_cells", "boundary_cells",
                ))
            parts.append(summary)
        view["parts"] = parts
    return view


def _region_view(region):
    if not region:
        return
    # Whole-instance bounds cover its voxel asset; a part root covers its entire grid cube.
    region["bounds_basis"] = ("octree_cell_extent" if region.get("node") else
                              "occupied_asset_envelope" if region.get("asset_ref") else "grid_cube")
    for cell in (region.get("node"), *region.get("children", ())):
        if isinstance(cell, dict):
            for field in ("surface", "surface_refs", "surface_refs_count"):
                cell.pop(field, None)


def voxel_receipt(name, payload):
    """Project a freshly decoded reply in place, before building either MCP content representation."""
    result = payload.get("result")
    _region_view(payload.get("state", {}).get("region_focus"))
    if not isinstance(result, dict):
        return
    if name == "import_model":
        payload["result"] = _asset_summary(result)
        if "geometry_reads" in result:
            payload["result"]["import_geometry_reads"] = result["geometry_reads"]
    elif name == "list_geometry_parts" and "parts" in result:
        view = _fields(result, ("asset_ref", "unit", "part_count", "offset", "next_offset",
                                "geometry_reads", "source_triangle_reads"))
        view["bounds_basis"] = "occupied_octree_cells"
        if "import_report" in result:
            view["import_report"] = _fields(result["import_report"], _IMPORT_COUNTS)
        view["parts"] = [_fields(part, (
            "part_id", "occupied_representation_bounds_m", "occupied_voxel_count", "boundary_voxel_count",
            "source_volume_classification", "occupancy_semantics", "voxel_size_m", "finest_cell_size_m",
            "prismatic_profile_summary", "radial_bounds", "projection_grids",
        )) for part in result["parts"]]
        payload["result"] = view
    elif name == "state_read" and "geometry_assets" in result:
        reports = result.pop("effective_import_reports", {})
        result["geometry_assets"] = {ref: _asset_summary(asset, reports.get(ref))
                                     for ref, asset in result["geometry_assets"].items()}
    elif name == "geometry-observe-cells":
        # This legacy field is copied from part["bounds_m"]; the bounds on each observed cell are geometric evidence.
        result.pop("part_bounds_m", None)
    elif name == "resolve_region":
        _region_view(result if "kind" in result else None)
    elif name in {"read_region_focus", "set_region_focus"}:
        _region_view(result.get("focus"))
    elif name == "geometry-create-plate":
        # The recipe and exact dimensions describe the requested construction, not a measurement of its cells.
        result.pop("recipe", None)
        result.pop("bounds_m", None)
    elif name in {"geometry-check-cell-passage", "geometry-track-cell-layers", "geometry-compare-cell-material",
                  "geometry-measure-cell-support-contact",
                  "geometry-fit-cell-datum", "geometry-measure-cell-datum-angle"}:
        if name == "geometry-check-cell-passage":
            trace = result.pop("operation_trace", None)
            if trace:
                result["operation_trace_event_count"] = trace["event_count"]
        for side in (result, result.get("left"), result.get("right")):
            plan = side.get("recheck") if isinstance(side, dict) else None
            if isinstance(plan, dict):
                for candidate in (plan, plan.get("left"), plan.get("right")):
                    if isinstance(candidate, dict):
                        candidate.pop("source_refinement_options", None)
                        candidate.pop("source_refinement_envelope", None)

    for field in ("step", "entry"):
        step = result.get(field)
        if not isinstance(step, dict) or "changes" not in step:
            continue
        if step.get("tool") not in VOXEL_TOOLS or (
                name == "model-instantiate-geometry-assets" and payload.get("status") == "ok"):
            # Other profiles' edits can include exact source planes, face geometry and native parameters.
            result[field] = step_summary(step)
