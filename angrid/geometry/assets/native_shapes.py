"""Analytic geometry and editable parameters shared by native asset producers and readers."""

from copy import deepcopy
import re

from .dependencies import ParameterDependencyGraph
from ...core.errors import WorldError
from ...core.validation import finite_number


NATIVE_EVIDENCE = {
    "representation": "native_triangle_candidates",
    "method": "analytic_boundary_aabb_v1",
    "candidate_coverage": "conservative",
    "face_index_space": "native_part_triangle_order_v1",
    "coordinate_space": "asset_local",
}


def _bounds(lower, upper):
    return {"min": list(lower), "max": list(upper)}


def _positive(value, name):
    if not finite_number(value) or value <= 0:
        raise WorldError(f"{name} must be a finite positive length in metres")
    return float(value)


def _hole_parameters(center, width, depth):
    return {"hole_center_x_m": center[0], "hole_center_y_m": center[1],
            "hole_width_m": width, "hole_depth_m": depth}


def _validated_hole_inputs(center_m, width_m, depth_m):
    width = _positive(width_m, "width_m")
    depth = _positive(depth_m, "depth_m")
    if not isinstance(center_m, (list, tuple)) or len(center_m) != 2 or not all(map(finite_number, center_m)):
        raise WorldError("center_m must contain two finite asset-local coordinates")
    return _hole_parameters(list(map(float, center_m)), width, depth)


def _plate_graph(params, hole=None):
    """Four adjustable scalars feed the cap openings and the new wall geometry."""
    graph = ParameterDependencyGraph()
    center = [params["width_m"] / 2, params["depth_m"] / 2]
    inputs = (_hole_parameters(hole["center_m"], hole["width_m"], hole["depth_m"]) if hole
              else _hole_parameters(center, 0.0, 0.0))
    for name, value in inputs.items():
        graph.add_parameter(name, value)
    edges = []
    for axis, dimension in (("x", "width"), ("y", "depth")):
        for end, weight in (("min", -0.5), ("max", 0.5)):
            name = f"hole_{axis}_{end}_m"
            graph.add_feature(name, {f"hole_center_{axis}_m": 1, f"hole_{dimension}_m": weight})
            edges.append(name)
    # A hole may be moved anywhere in the allowed footprint. The edit receipt
    # separately records the much smaller old/new affected region.
    bounds = _bounds((0, 0, 0), [params[k] for k in ("width_m", "depth_m", "thickness_m")])
    for geometry_id in ("plate_cap_openings", "plate_hole_walls"):
        graph.add_geometry(geometry_id, edges, local_bounds_m=[bounds])
    return graph


def _graph_hole_bounds(graph, params):
    return _bounds((graph.value("hole_x_min_m"), graph.value("hole_y_min_m"), 0),
                   (graph.value("hole_x_max_m"), graph.value("hole_y_max_m"), params["thickness_m"]))


def _check_bounds(bounds):
    if not isinstance(bounds, dict):
        raise WorldError("native geometry requires local bounds")
    low, high = bounds.get("min"), bounds.get("max")
    if (not isinstance(low, list) or not isinstance(high, list) or len(low) != 3 or len(high) != 3
            or not all(map(finite_number, low + high)) or any(a >= b for a, b in zip(low, high))):
        raise WorldError("native geometry requires three positive finite spans")


def validate_native_part(part):
    geometry = part.get("native_geometry")
    if not isinstance(geometry, dict) or geometry.get("kind") != "box_with_optional_through_hole":
        raise WorldError("invalid native part geometry")
    bounds = geometry.get("bounds_m")
    _check_bounds(bounds)
    if part.get("bounds_m") != bounds:
        raise WorldError("native part and analytic geometry bounds differ")
    if part.get("closed_mesh") is not True:
        raise WorldError("native solid must declare its closed boundary")
    hole = geometry.get("hole_bounds_m")
    if hole is not None:
        _check_bounds(hole)
        if (any(not bounds["min"][i] < hole["min"][i] < hole["max"][i] < bounds["max"][i]
                for i in (0, 1)) or hole["min"][2] != bounds["min"][2] or hole["max"][2] != bounds["max"][2]):
            raise WorldError("rectangular through-hole must lie strictly inside the plate footprint")
    if part.get("triangle_count") != (32 if hole is not None else 12):
        raise WorldError("native triangle count differs from the analytic boundary")


def validate_recipe_parameters(asset):
    """Check that archived editing parameters agree with the evaluable part boundaries."""
    recipe = asset.get("recipe")
    if (not isinstance(recipe, dict) or type(recipe.get("version")) is not int or recipe["version"] != 1
            or recipe.get("kind") not in ("chair", "plate") or not isinstance(recipe.get("parameters"), dict)):
        raise WorldError("invalid native geometry recipe")
    if asset.get("source_blob_ref") is not None:
        raise WorldError("native geometry must derive its surface from the saved recipe")
    if recipe["kind"] == "chair":
        from ...generators.chair import PART_IDS, ChairParameters, _check_parameters, _parameter_boxes
        try:
            params = ChairParameters(**recipe["parameters"])
            _check_parameters(params)
        except (TypeError, OverflowError) as exc:
            raise WorldError("invalid native chair parameters") from exc
        part_ids = [p["part_id"] for p in asset["parts"]]
        expected_ids = list(PART_IDS)
        if "part_ids" in recipe:
            if (not isinstance(recipe["part_ids"], list) or not recipe["part_ids"]
                    or any(not isinstance(name, str) or not name for name in recipe["part_ids"])
                    or len(set(recipe["part_ids"])) != len(recipe["part_ids"])):
                raise WorldError("native chair subset requires distinct stable part IDs")
            expected_ids = [name for name in PART_IDS if name in part_ids]
            if recipe["part_ids"] != expected_ids:
                raise WorldError("native chair subset differs from its saved part IDs")
        if (not isinstance(recipe.get("object_id"), str) or not recipe["object_id"].strip()
                or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(recipe.get("candidate_ref", "")))
                or params.voxel_size_m != asset["voxel_size_m"]
                or part_ids != expected_ids):
            raise WorldError("native chair recipe differs from the stored parts")
        boxes = _parameter_boxes(params)
        for part in asset["parts"]:
            lower, upper = boxes[part["part_id"]]
            if part["bounds_m"] != _bounds(lower, upper) or "hole_bounds_m" in part["native_geometry"]:
                raise WorldError("native chair boundary differs from the saved dimensions")
        return
    params = recipe["parameters"]
    names = ("width_m", "depth_m", "thickness_m", "voxel_size_m")
    if set(params) != set(names) or not all(finite_number(v) and v > 0 for v in params.values()):
        raise WorldError("invalid native plate parameters")
    if (len(asset["parts"]) != 1 or asset["parts"][0]["part_id"] != "plate"
            or asset["voxel_size_m"] != params["voxel_size_m"]
            or asset["parts"][0]["bounds_m"] != _bounds((0, 0, 0), [params[k] for k in names[:3]])):
        raise WorldError("native plate boundary differs from the saved dimensions")
    geometry = asset["parts"][0]["native_geometry"]
    hole = recipe.get("hole")
    snapshot = recipe.get("dependency_graph")
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("nodes"), list) or len(snapshot["nodes"]) != 10:
        raise WorldError("invalid native plate dependency graph")
    graph = ParameterDependencyGraph.from_dict(snapshot)
    if hole is None:
        if ("hole_bounds_m" in geometry or "base_asset_ref" in recipe
                or graph.to_dict() != _plate_graph(params).to_dict()):
            raise WorldError("native plate hole is missing from its recipe")
        return
    if (not isinstance(hole, dict) or set(hole) != {"center_m", "width_m", "depth_m"}
            or not re.fullmatch(r"sha256:[0-9a-f]{64}", str(recipe.get("base_asset_ref", "")))):
        raise WorldError("invalid native through-hole recipe")
    _validated_hole_inputs(hole["center_m"], hole["width_m"], hole["depth_m"])
    if (graph.to_dict() != _plate_graph(params, hole).to_dict()
            or geometry.get("hole_bounds_m") != _graph_hole_bounds(graph, params)):
        raise WorldError("native hole walls differ from the saved feature parameters")


def native_part_boxes(part):
    """Exact union of boxes with disjoint interiors in asset-local metres."""
    geometry = part["native_geometry"]
    bounds, hole = geometry["bounds_m"], geometry.get("hole_bounds_m")
    if hole is None:
        return [deepcopy(bounds)]
    x0, y0, z0 = bounds["min"]
    x3, y3, z1 = bounds["max"]
    x1, y1, _ = hole["min"]
    x2, y2, _ = hole["max"]
    return [_bounds((x0, y0, z0), (x1, y3, z1)), _bounds((x2, y0, z0), (x3, y3, z1)),
            _bounds((x1, y0, z0), (x2, y1, z1)), _bounds((x1, y2, z0), (x2, y3, z1))]


def native_part_mesh(part):
    """Build the outward-wound boundary, with deterministic face IDs at this asset version."""
    geom = part["native_geometry"]
    bounds, hole = geom["bounds_m"], geom.get("hole_bounds_m")
    vertices = []
    rings = [bounds] if hole is None else [bounds, hole]
    for z in (bounds["min"][2], bounds["max"][2]):
        for ring in rings:
            x0, y0 = ring["min"][:2]
            x1, y1 = ring["max"][:2]
            vertices.extend([(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)])
    level = 4 * len(rings)
    quads = [] if hole else [(3, 2, 1, 0), (4, 5, 6, 7)]
    for i in range(4):
        j = (i + 1) % 4
        quads.append((i, j, level+j, level+i))
        if hole:
            quads.extend([(4+j, 4+i, 12+i, 12+j), (8+i, 8+j, 12+j, 12+i), (j, i, 4+i, 4+j)])
    faces = [face for a, b, c, d in quads for face in ((a, b, c), (a, c, d))]
    import trimesh

    return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
