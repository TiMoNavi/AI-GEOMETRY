"""Orthographic projection of versioned surface triangles into a planar area."""

import math

import numpy as np
import shapely
from shapely.errors import ShapelyError
from shapely.geometry import Polygon

from ..assets.adaptive import IndexedAsset, octree_parts
from ...core.rotation import IDENTITY, inverse_axes, rotate_vector, valid_axes
from ..assets.voxel_assets import _cell_bounds, _coverage, validate_voxel_asset
from ...core.errors import WorldError
from ...core.geometry_reads import record_source_fallback
from ...core.validation import finite_number


def _xyz(value, label):
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not all(finite_number(number) for number in value)):
        raise WorldError(f"{label} must contain three finite coordinates")
    return np.asarray(value, dtype=float)


def _frame(plane_normal):
    normal = _xyz(plane_normal, "plane_normal")
    scale = max(abs(normal))
    if scale == 0:
        raise WorldError("plane_normal must be nonzero")
    normal /= scale
    normal /= np.linalg.norm(normal)
    # Project the least-aligned coordinate axis into the plane. This gives
    # (X,Y) for +Z and a well-conditioned basis for oblique projections.
    reference = np.eye(3)[np.argmin(abs(normal))]
    u = reference - reference.dot(normal) * normal
    u /= np.linalg.norm(u)
    return normal, np.array([u, np.cross(normal, u)])


def _clip_domain(points):
    if points is None:
        return None
    if (not isinstance(points, (list, tuple)) or len(points) < 3
            or not all(isinstance(p, (list, tuple)) and len(p) == 2
                       and all(finite_number(x) for x in p) for p in points)):
        raise WorldError("clip_polygon_uv_m requires a ring of finite UV coordinate pairs")
    domain = Polygon(points)
    if len({tuple(p) for p in points}) < 3:
        raise WorldError("clip_polygon_uv_m needs three distinct UV vertices; if coordinates "
                         "rounded together, use plane_point_m near the geometry and local UV offsets")
    if not domain.is_valid or not math.isfinite(domain.area) or domain.area <= 0:
        raise WorldError("clip_polygon_uv_m must be a simple polygon with finite positive area")
    return domain


def _selected_parts(asset, part_ids):
    if part_ids is None:
        return asset["parts"]
    if (not isinstance(part_ids, (list, tuple)) or not part_ids
            or not all(isinstance(name, str) and name for name in part_ids)
            or len(set(part_ids)) != len(part_ids)):
        raise WorldError("part_ids must be a nonempty list of distinct part IDs")
    by_id = {part["part_id"]: part for part in asset["parts"]}
    missing = set(part_ids).difference(by_id)
    if missing:
        raise WorldError(f"unknown geometry part_ids: {sorted(missing)}")
    return [by_id[name] for name in part_ids]


def _domain_faces(asset, part, basis, local_offset, uv_bounds, counts, *, indexed_only=False):
    """Collect source IDs just once, including faces that span multiple leaves."""
    face_count = part["triangle_count"]
    # A single small index read is cheaper than descending a finely voxelized plate.
    if uv_bounds is None or (indexed_only and face_count <= 64):
        return range(face_count)
    tree = part["octree"]
    if isinstance(asset, IndexedAsset):
        covered_face_count = part["indexed_surface_face_count"]
    else:
        covered_face_count = len({i for node in tree["nodes"] for i in node.get("surface_refs", ())})
    if _coverage(part, covered_face_count) != "conservative_complete":
        if not indexed_only:
            counts["parts_using_source_fallback"] += 1
            record_source_fallback("project_all_source_faces", "incomplete_source_face_index", part["part_id"])
        return range(face_count)

    _, _, read = next(octree_parts(asset, part["part_id"]))
    domain_low = uv_bounds[:2]
    domain_high = uv_bounds[2:]
    positive, negative = np.maximum(basis, 0), np.minimum(basis, 0)
    tree_scale = max(abs(tree["root_size_m"]), *map(abs, tree["origin_m"]), *abs(local_offset))
    padding = 32 * math.ulp(tree_scale)
    pending = [(0, 0)]
    ids = set()
    while pending:
        depth, morton = pending.pop()
        lo, hi = _cell_bounds(tree, depth, morton)
        lo, hi = local_offset + lo, local_offset + hi
        uv_low = positive @ lo + negative @ hi
        uv_high = positive @ hi + negative @ lo
        counts["octree_cells_considered"] += 1
        if np.any(uv_high + padding < domain_low) or np.any(uv_low - padding > domain_high):
            counts["octree_cells_pruned"] += 1
            continue
        if depth == 0 and np.all(uv_low >= domain_low) and np.all(uv_high <= domain_high):
            return range(face_count)
        node = read(depth, morton)
        if node is None:
            raise WorldError("projection encountered a missing octree child")
        if "child_mask" in node:
            pending.extend((depth + 1, (morton << 3) | octant) for octant in range(8)
                           if node["child_mask"] & (1 << octant))
        elif node["state"] == "boundary":
            if not node.get("surface_refs"):
                if not indexed_only:
                    counts["parts_using_source_fallback"] += 1
                    record_source_fallback("project_all_source_faces", "boundary_leaf_missing_face_references", part["part_id"])
                return range(face_count)
            ids.update(node["surface_refs"])
            counts["surface_leaves_visited"] += 1
    return sorted(ids)


def _positioned_triangles(vertices, faces, basis, offset_uv):
    # Project before adding the in-plane translation. Translating in 3D first
    # can destroy features even when most of the displacement is normal to the plane.
    indices, inverse = np.unique(faces.reshape(-1), return_inverse=True)
    local = vertices[indices] @ basis.T
    positioned = local + offset_uv
    if not np.isfinite(positioned).all():
        raise WorldError("projected coordinates exceed the finite range")
    for axis in range(2):
        if offset_uv[axis] == 0:
            continue
        values = np.unique(local[:, axis])
        gaps = np.diff(values)
        shifted = values + offset_uv[axis]
        # Compare adjacent local coordinates, including ones on separate faces.
        # A nonrepresentable sub-ULP gap can collapse or round up to a full ULP.
        spacing = np.maximum(np.spacing(abs(shifted[1:])), np.spacing(abs(shifted[:-1])))
        local_roundoff = 8 * math.ulp(float(np.max(abs(values))))
        if np.any((gaps <= spacing) & (gaps > local_roundoff)
                  & (abs(np.diff(shifted) - gaps) > local_roundoff)):
            raise WorldError("the requested UV frame cannot represent projected vertex separations; "
                             "set plane_point_m near the geometry and express any clip polygon in that frame")
    return positioned[inverse.reshape(faces.shape)]


def _regions(geometry, domain_boundary=None):
    # Overlay may return polygon, line and point pieces together when a face
    # touches a clip edge. Only the regularized two-dimensional region has area.
    polygons = []
    pending = [geometry]
    while pending:
        item = pending.pop()
        if item.geom_type == "Polygon" and not item.is_empty:
            polygons.append(item.normalize())
        elif hasattr(item, "geoms"):
            pending.extend(item.geoms)
    regions = []
    for polygon in sorted(polygons, key=lambda p: (*p.bounds, -p.area)):
        if not math.isfinite(polygon.area):
            raise WorldError("projected area exceeds the finite range")
        min_u, min_v, max_u, max_v = polygon.bounds
        region = {
            "area_m2": polygon.area,
            "bounds_uv_m": {"min": [min_u, min_v], "max": [max_u, max_v]},
            "exterior_uv_m": [list(p) for p in polygon.exterior.coords],
            "holes_uv_m": [[list(p) for p in ring.coords] for ring in polygon.interiors],
        }
        if domain_boundary is not None:
            region["touches_domain_boundary"] = polygon.intersects(domain_boundary)
        regions.append(region)
    return regions


def project_surface(asset, source_bytes, *, part_ids=None, component_ids=None, face_ids=None, plane_normal=(0, 0, 1),
                    plane_point_m=(0, 0, 0), clip_polygon_uv_m=None,
                    translation_m=(0, 0, 0), rotation_axes=IDENTITY, candidate_bounds_uv_m=None, indexed_only=False):
    """Project source sets with complete coverage inside the optional candidate window."""
    from ..assets.source_mesh import indexed_part_mesh, load_source_part_meshes

    if not isinstance(asset, IndexedAsset):
        validate_voxel_asset(asset)
    parts = _selected_parts(asset, part_ids)
    selection = {}
    if component_ids is not None or face_ids is not None:
        if len(parts) != 1 or not part_ids or (component_ids is not None and face_ids is not None):
            raise WorldError("choose one of component_ids and face_ids in one explicit part")
        if component_ids is not None:
            if (not isinstance(component_ids, (list, tuple)) or not component_ids
                    or not all(isinstance(name, str) and name for name in component_ids)
                    or len(set(component_ids)) != len(component_ids)):
                raise WorldError("component_ids must be a nonempty list of distinct component IDs")
            selection["component_ids"] = list(component_ids)
        else:
            if (not isinstance(face_ids, (list, tuple)) or not face_ids
                    or not all(type(i) is int and 0 <= i < parts[0]["triangle_count"] for i in face_ids)
                    or len(set(face_ids)) != len(face_ids)):
                raise WorldError("face_ids must be distinct, valid source face indices")
            selection["face_ids"] = list(face_ids)
    normal, world_basis = _frame(plane_normal)
    point = _xyz(plane_point_m, "plane_point_m")
    shift = _xyz(translation_m, "translation_m")
    if not valid_axes(rotation_axes):
        raise WorldError("rotation_axes must specify a proper rotation")
    inverse = inverse_axes(rotation_axes)
    local_basis = np.asarray([rotate_vector(inverse, vector) for vector in world_basis])
    local_offset = np.asarray(rotate_vector(inverse, shift - point))
    if not np.isfinite(local_offset).all():
        raise WorldError("projection origin exceeds the finite range")
    offset_uv = local_basis @ local_offset
    domain = _clip_domain(clip_polygon_uv_m)
    window = domain.bounds if domain is not None else candidate_bounds_uv_m
    counts = {"octree_cells_considered": 0, "octree_cells_pruned": 0,
              "surface_leaves_visited": 0, "parts_using_source_fallback": 0,
              "source_triangles_projected": 0, "zero_area_projected_triangles": 0}
    footprints = []
    if indexed_only:
        basis = "indexed_surface_triangles"
    else:
        native = asset["source"].get("format") == "angrid_native"
        basis = "native_boundary_triangles" if native else "hash_verified_source_triangles"
        meshes = load_source_part_meshes(source_bytes, asset, parts)
    try:
        for part in parts:
            mesh = None
            if not indexed_only:
                mesh = next(meshes)
                if len(mesh.faces) != part["triangle_count"]:
                    raise WorldError(f"{part['part_id']}: source face count differs from the manifest")
            elif component_ids is not None:
                mesh = indexed_part_mesh(asset, part["part_id"])
            ids = _domain_faces(asset, part, local_basis, local_offset, window, counts, indexed_only=indexed_only)
            if selection:
                from .geometry_components import component_face_ids

                selected = face_ids if face_ids is not None else component_face_ids(mesh, part, component_ids)
                selection["selected_source_triangle_count"] = len(selected)
                ids = np.intersect1d(ids, selected, assume_unique=True)
            if not len(ids):
                continue
            counts["source_triangles_projected"] += len(ids)
            if mesh is None:
                subset = None if len(ids) == part["triangle_count"] else ids
                triangles_xyz = asset.read_surface_faces(part["part_id"], subset)
                vertices = triangles_xyz.reshape(-1, 3)
                faces = np.arange(len(vertices)).reshape(-1, 3)
            else:
                vertices, faces = mesh.vertices, mesh.faces[ids]
            projected = _positioned_triangles(vertices, faces, local_basis, offset_uv)
            triangles = shapely.polygons(projected)
            areas = shapely.area(triangles)
            if not np.isfinite(areas).all():
                raise WorldError("projected triangle area exceeds the finite range")
            positive = areas > 0
            counts["zero_area_projected_triangles"] += int((~positive).sum())
            footprints.append(shapely.union_all(triangles[positive]))
            if not positive.all():
                footprints.append(shapely.union_all(shapely.convex_hull(triangles[~positive])))
        covered = shapely.union_all(footprints)
        if domain is not None:
            covered = covered.intersection(domain)
        if not math.isfinite(covered.area):
            raise WorldError("projected area exceeds the finite range")
    except ShapelyError as exc:
        raise WorldError(f"cannot compute planar overlay: {exc}") from exc
    return covered, domain, {
        **selection,
        "coverage_window_uv_m": list(window) if window is not None else None,
        "asset_ref": asset["asset_ref"], "part_ids": [p["part_id"] for p in parts],
        "geometry_basis": basis,
        "measure": "orthographic_surface_projection_union", "unit": "m^2",
        "calculation": "GEOS_binary64_polygon_overlay", "coordinate_space": "world",
        "plane_point_m": point.tolist(), "plane_normal": normal.tolist(),
        "axis_u": world_basis[0].tolist(), "axis_v": world_basis[1].tolist(),
        "translation_m": shift.tolist(), "rotation_axes": list(rotation_axes),
        "source_complete": True, "source_triangle_count": sum(p["triangle_count"] for p in parts),
        "traversal": counts,
    }


def measure_projection(asset, source_bytes, **options):
    """Report regularized area regions and the complement inside an optional clip."""
    covered, domain, metadata = project_surface(asset, source_bytes, **options)
    try:
        uncovered = domain.difference(covered) if domain is not None else None
        return {
            **metadata, "projected_area_m2": covered.area, "covered_regions": _regions(covered),
            "domain_area_m2": domain.area if domain is not None else None,
            "uncovered_area_m2": uncovered.area if uncovered is not None else None,
            "uncovered_regions": _regions(uncovered, domain.boundary) if uncovered is not None else None,
        }
    except ShapelyError as exc:
        raise WorldError(f"cannot compute planar overlay: {exc}") from exc


def _outside_candidates(item, container):
    """GEOS difference can retain points or lines removed from a higher dimension."""
    if item.is_empty:
        return
    if hasattr(item, "geoms"):
        for part in item.geoms:
            yield from _outside_candidates(part, container)
        return
    if item.geom_type == "Point":
        yield item
        return
    if item.geom_type == "LineString":
        yield item.interpolate(.5, normalized=True)
    else:
        yield item.representative_point()

    vertices = shapely.get_coordinates(item)
    for xy in vertices:
        yield shapely.Point(xy)

    if item.geom_type == "LineString":
        # A line minus several points can still be the same GEOS LineString.
        # On each straight segment, coverage is constant between intersection events.
        for a, b in zip(vertices, vertices[1:]):
            edge = shapely.LineString([a, b])
            hits = shapely.get_coordinates(edge.intersection(container))
            axis = int(np.argmax(abs(b - a)))
            events = sorted([a, b, *hits], key=lambda xy: xy[axis])
            for start, end in zip(events, events[1:]):
                if start[axis] != end[axis]:
                    yield shapely.Point(start * .5 + end * .5)
        return

    # A polygon can have its whole rim and its representative point covered by
    # a lower-dimensional container. Probe horizontal sections between vertices.
    xmin, ymin, xmax, ymax = item.bounds
    clipped = item.intersection(container)
    event_y = np.unique(np.r_[vertices[:, 1], shapely.get_coordinates(clipped)[:, 1]])
    for lo, hi in zip(event_y, event_y[1:]):
        y = lo * .5 + hi * .5
        if ymin < y < ymax:
            section = item.intersection(shapely.LineString([(xmin, y), (xmax, y)]))
            yield from _outside_candidates(section, container)


def projection_containment(subject, container):
    """Compare complete projected sets in the same UV frame; touching the rim is allowed."""
    try:
        contained = subject.is_empty or container.covers(subject)
        outside = subject.difference(container)
        witness = None
        if not contained:
            for point in _outside_candidates(outside, container):
                if subject.covers(point) and not container.covers(point):
                    witness = list(point.coords[0])
                    break
        return {"contained": bool(contained), "boundary_included": True,
                "outside_area_m2": outside.area, "outside_witness_uv_m": witness}
    except ShapelyError as exc:
        raise WorldError(f"cannot compare projected sets: {exc}") from exc
