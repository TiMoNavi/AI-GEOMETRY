"""Compact read-only summaries for imported parts and entity bounds."""

from copy import deepcopy
from fractions import Fraction
import math

from ..assets.voxel_assets import _cell_bounds, is_cell_derived_asset, validate_voxel_asset
from ..spatial.oriented_box import cube_bounds
from ...core.rotation import IDENTITY, compose_axes, is_lattice_rotation, rotate_bounds, rotate_vector, rotation_matrix
from ..assets.volume import effective_import_report, part_volume_status
from ...core.errors import WorldError
from ...core.world import cube_local_bounds_m, placed_bounds, world_poses


def _empty_bounds():
    return ([math.inf, math.inf, math.inf], [-math.inf, -math.inf, -math.inf])


def _extend_bounds(bounds, lower, upper):
    minimum, maximum = bounds
    for axis in range(3):
        minimum[axis] = min(minimum[axis], lower[axis])
        maximum[axis] = max(maximum[axis], upper[axis])


def _bounds_dict(bounds):
    if any(not math.isfinite(value) for endpoint in bounds for value in endpoint):
        return None
    return {"min": list(bounds[0]), "max": list(bounds[1])}


def _union_bounds(items):
    result = _empty_bounds()
    for item in items:
        if item is not None:
            _extend_bounds(result, item["min"], item["max"])
    return _bounds_dict(result)


def _part_occupied_bounds(part, axes=IDENTITY):
    tree = part["octree"]
    bounds = _empty_bounds()
    for node in tree["nodes"]:
        if node.get("state") not in ("solid", "boundary"):
            continue
        lower, upper = rotate_bounds(axes, *_cell_bounds(tree, node["depth"], node["morton"]))
        _extend_bounds(bounds, lower, upper)
    return _bounds_dict(bounds)


def occupied_asset_bounds(parts, axes):
    return _union_bounds(_part_occupied_bounds(part, axes) for part in parts)


def inventory_page_header(asset, offset, limit):
    if type(offset) is not int or offset < 0:
        raise WorldError("offset must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= 256:
        raise WorldError("limit must be an integer from 1 to 256")
    if offset > asset["part_count"]:
        raise WorldError("offset exceeds the geometry part count")
    end = offset + limit
    return {**asset, "offset": offset, "next_offset": end if end < asset["part_count"] else None}


def inventory_header(asset):
    return {"asset_ref": asset["asset_ref"], "unit": asset["unit"], "part_count": len(asset["parts"]),
            **({"import_report": effective_import_report(asset)} if "import_report" in asset else {})}


def part_inventory(asset, part):
    from ..io.prismatic_profile import profile_summary

    if not isinstance(part, dict):
        raise WorldError("geometry asset contains a malformed part summary")
    tree = part.get("octree")
    if not isinstance(part.get("part_id"), str) or not isinstance(tree, dict):
        raise WorldError("geometry asset contains a malformed part summary")
    if not isinstance(tree.get("nodes"), list) or not isinstance(tree.get("origin_m"), list):
        raise WorldError(f"{part['part_id']}: malformed octree summary")
    return {"part_id": part["part_id"], "source_node": part.get("source_node"),
            **({"radial_bounds": {"coordinate_space": "asset_local", **deepcopy(part["radial_bounds"])}}
               if "radial_bounds" in part else {}),
            **({"prismatic_profile_summary": profile_summary(part["prismatic_profile"])}
               if "prismatic_profile" in part else {}),
            "source_mesh": part.get("source_mesh"),
            "projection_grids": [{key: grid[key] for key in ("axis", "kind", "pitch_m")}
                                 for grid in part.get("projection_grids", [])],
            "source_geometry_bounds_m": None if is_cell_derived_asset(asset) else deepcopy(part.get("bounds_m")),
            "occupied_representation_bounds_m": _part_occupied_bounds(part),
            "triangle_count": part.get("triangle_count"), "occupied_voxel_count": tree["occupied_cells"],
            "boundary_voxel_count": tree.get("boundary_cells"), "closed_mesh": part.get("closed_mesh"),
            "source_volume_classification": part_volume_status(part), "occupancy_semantics": part.get("occupancy_semantics"),
            "voxel_size_m": tree["cell_size_m"],
            "finest_cell_size_m": tree.get("finest_cell_size_m", tree["cell_size_m"]),
            "surface_evidence": deepcopy(part.get("surface_evidence"))}


def list_geometry_parts(asset, offset=0, limit=100):
    """Return one page of compact part summaries and their occupied bounds."""
    if (not isinstance(asset, dict) or asset.get("asset_format") != 2
            or asset.get("kind") != "voxel_octree" or asset.get("unit") != "m"):
        raise WorldError("expected a metre-based v2 voxel_octree geometry asset")
    all_parts = asset.get("parts")
    if not isinstance(all_parts, list) or not all_parts:
        raise WorldError("geometry asset must contain a non-empty parts array")
    header = inventory_page_header(inventory_header(asset), offset, limit)
    page = all_parts[offset:offset + limit]
    return {**header, "parts": [part_inventory(asset, part) for part in page]}


def _entity(world, entity_id):
    if not isinstance(entity_id, str) or not entity_id.strip():
        raise WorldError("entity_id must be a non-empty string")
    entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
    if entity is None:
        raise WorldError(f"unknown entity_id: {entity_id}")
    return entity


def _dimensions(bounds):
    if bounds is None:
        return None
    return [high - low for low, high in zip(bounds["min"], bounds["max"])]


def _asset_bounds(geometry_assets, asset_ref, part_id=None, axes=IDENTITY, source_loader=None):
    asset = geometry_assets.get(asset_ref)
    if asset is None:
        raise WorldError(f"missing geometry asset: {asset_ref}")
    validate_voxel_asset(asset)
    if part_id is not None and not any(part["part_id"] == part_id for part in asset["parts"]):
        raise WorldError(f"unknown geometry part_id: {part_id}")
    selected_parts = [part for part in asset["parts"] if part_id is None or part["part_id"] == part_id]
    if is_cell_derived_asset(asset):
        source = None
    elif is_lattice_rotation(axes):
        source = _union_bounds(placed_bounds(p["bounds_m"], axes, (0, 0, 0)) for p in selected_parts)
    else:
        from ..assets.source_mesh import load_source_part_meshes
        import numpy as np
        source_bytes = None
        if asset.get("source", {}).get("format") == "angrid_native":
            source_bytes = b""
        elif source_loader and asset.get("source_blob_ref"):
            source_bytes = source_loader(asset)
        source = None
        if source_bytes is not None:
            matrix = np.asarray(rotation_matrix(axes))
            bounds = _empty_bounds()
            for mesh in load_source_part_meshes(source_bytes, asset, selected_parts):
                vertices = mesh.vertices[mesh.referenced_vertices] @ matrix.T
                _extend_bounds(bounds, vertices.min(axis=0).tolist(), vertices.max(axis=0).tolist())
            source = _bounds_dict(bounds)
    occupied = occupied_asset_bounds(selected_parts, axes)
    if part_id is not None:
        resolution = selected_parts[0]["octree"].get(
            "finest_cell_size_m", selected_parts[0]["octree"]["cell_size_m"]
        )
    else:
        resolution = asset.get("finest_cell_size_m", asset["voxel_size_m"])

    return source, occupied, resolution


def _assembly_bounds(world, assembly, geometry_assets, source_loader):
    children = {}
    nodes = {}
    for entity in world["entities"]:
        nodes[entity["id"]] = entity
        children.setdefault(entity.get("parent_id"), []).append(entity)

    # Accumulate from the selected frame so small local offsets survive a large world pose.
    zero = (Fraction(0),) * 3
    origin = zero
    frame = IDENTITY
    ancestor = assembly
    while ancestor is not None:
        axes = ancestor.get("rotation_axes", IDENTITY)
        origin = tuple(a + Fraction(b) for a, b in zip(rotate_vector(axes, origin), ancestor["translation_m"]))
        frame = compose_axes(axes, frame)
        ancestor = nodes.get(ancestor.get("parent_id"))
    extents = {space: [_empty_bounds(), _empty_bounds()] for space in ("local", "world")}
    missing_source = set()
    cache = {}
    count = 0
    pending = [(child, IDENTITY, zero) for child in children.get(assembly["id"], ())]
    while pending:
        entity, parent_axes, parent_offset = pending.pop()
        axes = compose_axes(parent_axes, entity.get("rotation_axes", IDENTITY))
        delta = rotate_vector(parent_axes, entity["translation_m"])
        offset = tuple(a + Fraction(b) for a, b in zip(parent_offset, delta))
        pending.extend((child, axes, offset) for child in children.get(entity["id"], ()))
        if entity.get("kind") == "assembly":
            continue
        count += 1
        ref = entity.get("geometry_ref")
        world_shift = tuple(a + b for a, b in zip(origin, rotate_vector(frame, offset)))
        for space, orientation, shift in (("local", axes, offset), ("world", compose_axes(frame, axes), world_shift)):
            if ref is None:
                box = placed_bounds(cube_local_bounds_m(world, entity), orientation, zero)
                boxes = box, box
            else:
                key = ref, rotation_matrix(orientation)
                if key not in cache:
                    cache[key] = _asset_bounds(geometry_assets, ref, axes=orientation, source_loader=source_loader)[:2]
                boxes = cache[key]
                if boxes[0] is None:
                    missing_source.add(space)
            for total, box in zip(extents[space], boxes):
                if box:
                    _extend_bounds(total, [Fraction(v) + t for v, t in zip(box["min"], shift)],
                                   [Fraction(v) + t for v, t in zip(box["max"], shift)])

    result = {"entity_id": assembly["id"], "part_id": None, "unit": "m",
              "world_version": world["version"], "geometry_basis": "assembly_descendant_bounds_union",
              "geometry_entity_count": count, "empty": count == 0, "voxel_size_m": None,
              "translation_m": list(map(float, origin)), "rotation_axes": list(frame)}
    for i, name in enumerate(("source_geometry", "occupied_representation")):
        for space, bounds in extents.items():
            box = None if i == 0 and space in missing_source else _bounds_dict(bounds[i])
            result[f"{name}_bounds_{space}_m"] = (
                {key: list(map(float, values)) for key, values in box.items()} if box else None
            )
        local = None if i == 0 and "local" in missing_source else _bounds_dict(extents["local"][i])
        result[f"{name}_dimensions_m"] = list(map(float, _dimensions(local))) if local else None
    if missing_source:
        result["source_bounds_unavailable_in"] = sorted(missing_source)
    return result


def query_entity_bounds(world, entity_id, *, part_id=None, geometry_assets=None, source_loader=None):
    """Return local and world source/occupied AABBs of geometry or an assembly's descendants."""
    poses = world_poses(world)
    entity = _entity(world, entity_id)
    if part_id is not None and (not isinstance(part_id, str) or not part_id.strip()):
        raise WorldError("part_id must be a non-empty string when provided")
    geometry_assets = geometry_assets or {}
    if entity.get("kind") == "assembly":
        if part_id is not None:
            raise WorldError("part_id belongs to a geometry entity; select the member entity of the assembly")
        return _assembly_bounds(world, entity, geometry_assets, source_loader)

    axes, translation = poses[entity_id]
    asset_ref = entity.get("geometry_ref")
    if not asset_ref:
        if part_id is not None:
            raise WorldError("part_id requires an entity with a geometry asset")
        size = Fraction(world["cell_size_m"])
        local_bounds = cube_local_bounds_m(world, entity)
        lower, upper = cube_bounds(size, {"local_cell": entity["local_cell"], "translation_m": (0, 0, 0)})
        box = placed_bounds({"min": lower, "max": upper}, axes, tuple(map(Fraction, translation)))
        world_bounds = {key: list(map(float, values)) for key, values in box.items()}
        dimensions = [float(size)] * 3
        return {
            "world_version": world["version"],
            "entity_id": entity_id,
            "part_id": None,
            "geometry_basis": "exact_v1_cube",
            "unit": "m",
            "source_geometry_bounds_local_m": deepcopy(local_bounds),
            "occupied_representation_bounds_local_m": deepcopy(local_bounds),
            "source_geometry_bounds_world_m": world_bounds,
            "occupied_representation_bounds_world_m": deepcopy(world_bounds),
            "source_geometry_dimensions_m": dimensions,
            "occupied_representation_dimensions_m": deepcopy(dimensions),
            "voxel_size_m": world["cell_size_m"],
        }
    source_local, occupied_local, resolution = _asset_bounds(geometry_assets, asset_ref, part_id)
    if is_lattice_rotation(axes):
        source = placed_bounds(source_local, axes, translation) if source_local else None
        occupied = placed_bounds(occupied_local, axes, translation) if occupied_local else None
    else:
        src, vox, _ = _asset_bounds(geometry_assets, asset_ref, part_id, axes, source_loader)
        source = placed_bounds(src, IDENTITY, translation) if src else None
        occupied = placed_bounds(vox, IDENTITY, translation) if vox else None
    return {
        "world_version": world["version"],
        "entity_id": entity_id,
        "part_id": part_id,
        "asset_ref": asset_ref,
        "geometry_basis": ("stored_octree_cells" if source_local is None else
                           "source_triangle_bounds_and_stored_occupied_axis_aligned_boxes" if is_lattice_rotation(axes)
                           else "source_vertices_and_oriented_occupied_cells"),
        **({"source_bounds_unavailable_in": ["local", "world"] if source_local is None else ["world"]}
           if source is None else {}),
        "unit": "m",
        "source_geometry_bounds_local_m": source_local,
        "occupied_representation_bounds_local_m": occupied_local,
        "source_geometry_bounds_world_m": source,
        "occupied_representation_bounds_world_m": occupied,
        "source_geometry_dimensions_m": _dimensions(source_local),
        "occupied_representation_dimensions_m": _dimensions(occupied_local),
        "voxel_size_m": resolution,
        "translation_m": list(translation),
        "rotation_axes": list(axes),
    }
