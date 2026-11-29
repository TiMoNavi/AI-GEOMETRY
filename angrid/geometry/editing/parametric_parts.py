"""Rebuild a bound set of source mesh parts from one immutable geometric datum."""

import math

import numpy as np
import shapely
from shapely.geometry import Polygon
import trimesh

from ..io.glb_voxelization import voxelize_glb
from ..io.mesh_export import encode_source_mesh, translated_scene_glb
from .planar_profile import derive_equal_area_profile
from ..assets.source_mesh import load_source_part_meshes
from ..assets.voxel_assets import _asset_digest, validate_voxel_asset
from ...core.errors import WorldError
from ...core.validation import finite_number


def _object(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def _array(items):
    return {"type": "array", "items": items, "maxItems": 4096}


_ID = {"type": "string", "minLength": 1}
_NUM = {"type": "number"}
_VEC = {"type": "array", "items": _NUM, "minItems": 3, "maxItems": 3}
BINDING_SCHEMA = _object({
    "reference_width_m": {"type": "number", "exclusiveMinimum": 0},
    "axis_u": _VEC, "axis_v": _VEC,
    "stretches": _array(_ID),
    "translations": _array(_object({"part_id": _ID, "factor": _NUM}, ["part_id", "factor"])),
    "rings": _array(_object({"id": _ID, "part_id": _ID, "ring_index": {"type": "integer", "minimum": 0},
                             "move_factor": _NUM, "stretch_factor": _NUM, "circle_source": _ID,
                             "radial_offset_m": _NUM}, ["id", "part_id", "ring_index"])),
    "extrusions": _array(_object({"part_id": _ID, "outer": _ID, "holes": _array(_ID)}, ["part_id", "outer"])),
    "circle_sides": {"type": "integer", "minimum": 8, "maximum": 512, "default": 128,
                     "description": "Choose tessellation for the required radial tolerance. With N sides and equal area, "
                     "vertex radius R = r*sqrt((2*pi/N)/sin(2*pi/N)); the edge midpoint radius is R*cos(pi/N). "
                     "Use the largest bound ring radius r. More sides increase surface-index build cost."},
    "profile_tolerance_m": {"type": "number", "exclusiveMinimum": 0, "default": 1e-9},
}, ["reference_width_m", "axis_u", "axis_v"])


def _validate(value, schema, field):
    kind = schema["type"]
    if kind == "object" and isinstance(value, dict):
        props = schema["properties"]
        if set(schema["required"]) <= value.keys() <= props.keys():
            for key, item in value.items():
                _validate(item, props[key], field + "." + key)
            return
    if kind == "array" and isinstance(value, list):
        if schema.get("minItems", 0) <= len(value) <= schema["maxItems"]:
            for item in value:
                _validate(item, schema["items"], field)
            return
    if kind == "string" and isinstance(value, str) and value.strip():
        return
    if kind in ("integer", "number") and finite_number(value):
        if (kind != "integer" or type(value) is int) and (
                schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf)
                and value > schema.get("exclusiveMinimum", -math.inf)):
            return
    raise WorldError(f"invalid {field}")


def _basis(binding):
    u, v = [np.asarray(binding[key], dtype=float) for key in ("axis_u", "axis_v")]
    for axis in (u, v):
        norm = math.hypot(*axis)
        if not math.isfinite(norm) or norm == 0:
            raise WorldError("profile axes must have finite, positive length")
        axis /= norm
    if abs(u @ v) > 1e-12:
        raise WorldError("profile axes must be perpendicular")
    normal = np.cross(u, v)
    normal /= np.linalg.norm(normal)
    return np.array([u, np.cross(normal, u), normal])


def _projection(triangles):
    faces = shapely.polygons(triangles[:, :, :2])
    return shapely.union_all(faces[shapely.area(faces) > 0])


def _read_prism(mesh, frame, part_id, tolerance_m):
    triangles = mesh.triangles @ frame.T
    h = triangles[:, :, 2]
    low, high = h.min(), h.max()
    # Bound rounding when an oblique input frame is dotted with mesh positions.
    tol = max(tolerance_m, 128 * math.ulp(float(np.max(np.abs(triangles)))))
    bottom, top = (np.all(np.abs(h - limit) <= tol, axis=1) for limit in (low, high))
    if not bottom.any() or not top.any() or high - low <= 2 * tol:
        raise WorldError(f"{part_id}: missing two distinct extrusion caps")
    cap, other = _projection(triangles[bottom]), _projection(triangles[top])
    side_triangles = triangles[~(bottom | top)]
    material_error = tol * (cap.length + other.length)
    # A side triangle on an extruded edge projects to a segment. Both complete
    # caps must agree. Comparing their perimeter prevents silently closing holes.
    sides = shapely.polygons(side_triangles[:, :, :2])
    if (not isinstance(cap, Polygon) or not cap.is_valid or not isinstance(other, Polygon)
            or not other.is_valid or not len(side_triangles) or cap.symmetric_difference(other).area > material_error
            or cap.boundary.hausdorff_distance(other.boundary) > tol
            or np.any(shapely.area(sides) > tol * shapely.length(sides))):
        raise WorldError(f"{part_id}: source boundary does not certify a straight extrusion")
    perimeter = cap.boundary.buffer(tol)
    if not np.all(shapely.covers(perimeter, shapely.linestrings(side_triangles[:, :, :2]))):
        raise WorldError(f"{part_id}: source side is away from the cap perimeter")
    return cap, (float(low), float(high)), tol


def _source_rings(polygon):
    # Deterministic hole numbering is independent of triangulation and winding.
    holes = sorted(polygon.interiors, key=lambda ring: (*ring.bounds, Polygon(ring).area))
    return [polygon.exterior, *holes]


def _stretch(u, increase):
    span = np.ptp(u)
    if span <= 0 or span + increase <= 0:
        raise WorldError("width update would collapse a bound span")
    return (u - u.min()) * (increase / span)


def _extrude(polygon, limits, frame):
    if not polygon.is_valid or polygon.area <= 0:
        raise WorldError("profile rings touch, intersect or enclose no material")
    triangles = shapely.constrained_delaunay_triangles(polygon)
    coordinates = np.array([list(triangle.exterior.coords)[:3] for triangle in triangles.geoms])
    vertices, indices = np.unique(coordinates.reshape(-1, 2), axis=0, return_inverse=True)
    result = trimesh.creation.extrude_triangulation(vertices, indices.reshape(-1, 3), limits[1] - limits[0])
    result.vertices = (result.vertices + [0, 0, limits[0]]) @ frame
    if not result.is_volume:
        raise WorldError("rebuilt profile failed its closed positive-volume check")
    return result


def _profiles(rings, prisms, delta, mode, sides):
    source, transformed = {}, {}
    for ring in rings:
        role = ring["id"]
        contours = _source_rings(prisms[ring["part_id"]][0])
        if role in source or ring["ring_index"] >= len(contours):
            raise WorldError(f"{role}: duplicate ID or missing source ring")
        points = np.array(contours[ring["ring_index"]].coords)[:-1]
        source[role] = points
        points = points.copy()
        if ring.get("stretch_factor", 0):
            points[:, 0] += _stretch(points[:, 0], delta * ring["stretch_factor"])
        points[:, 0] += delta * ring.get("move_factor", 0)
        transformed[role] = points
    profiles = transformed.copy()
    for ring in rings:
        ref = ring.get("circle_source")
        if ref is None:
            if "radial_offset_m" in ring:
                raise WorldError("radial_offset_m requires circle_source")
            continue
        if ref not in source:
            raise WorldError(f"unknown circle source ring {ref}")
        if mode == "circle":
            circle = derive_equal_area_profile(transformed[ref].tolist(), "circle")["analytic_profile"]
            radius = circle["radius_m"] + ring.get("radial_offset_m", 0)
            if radius <= 0:
                raise WorldError("derived circular profile has no positive radius")
            theta = 2 * math.pi / sides
            vertex_radius = radius * math.sqrt(theta / math.sin(theta))
            angles = np.arange(sides) * theta
            profiles[ring["id"]] = circle["center_uv_m"] + vertex_radius * np.column_stack((np.cos(angles), np.sin(angles)))
    return source, profiles


def reshape_profile_meshes(meshes, parts, binding, width_m, profile_mode):
    """Apply an already validated binding in the common frame of the supplied meshes."""
    frame = _basis(binding)
    translations = binding.get("translations", [])
    stretches, extrusions, rings = [binding.get(key, []) for key in ("stretches", "extrusions", "rings")]
    targets = stretches + [entry["part_id"] for entry in translations + extrusions]
    if not targets or len(set(targets)) != len(targets) or not set(targets) <= parts.keys():
        raise WorldError("each edited part must exist and have exactly one operation")
    prism_ids = {p["part_id"] for p in extrusions + rings}
    if not prism_ids <= parts.keys():
        raise WorldError("profile references a missing source part")
    prisms = {}
    for name in prism_ids:
        if not parts[name].get("solid_topology", {}).get("volume_classifiable"):
            raise WorldError(f"{name}: source volume is unclassified")
        prisms[name] = _read_prism(meshes[name], frame, name, binding.get("profile_tolerance_m", 1e-9))
    delta = width_m - binding["reference_width_m"]
    source, profiles = _profiles(rings, prisms, delta, profile_mode, binding.get("circle_sides", 128))
    for extrusion in extrusions:
        name = extrusion["part_id"]
        outer, holes = extrusion["outer"], extrusion.get("holes", [])
        if not {outer, *holes} <= source.keys():
            raise WorldError(f"{name}: unknown profile role")
        cap, limits, tol = prisms[name]
        original = Polygon(source[outer], [source[key] for key in holes])
        if (not original.is_valid or original.boundary.hausdorff_distance(cap.boundary) > tol
                or original.symmetric_difference(cap).area > tol * cap.length):
            raise WorldError(f"{name}: bound rings do not reproduce the source cap")
        meshes[name] = _extrude(Polygon(profiles[outer], [profiles[key] for key in holes]), limits, frame)
    for name in stretches:
        mesh = meshes[name]
        mesh.vertices += np.outer(_stretch(mesh.vertices @ frame[0], delta), frame[0])
    for move in translations:
        meshes[move["part_id"]].apply_translation(frame[0] * (move["factor"] * delta))
    return max((p[2] for p in prisms.values()), default=0), targets


def build_parametric_parts(base, source_bytes, binding, width_m, profile_mode):
    _validate(binding, BINDING_SCHEMA, "binding")
    if not finite_number(width_m) or width_m <= 0 or profile_mode not in ("source", "circle"):
        raise WorldError("expected positive width_m and source or circle profile_mode")
    parts = {part["part_id"]: part for part in base["parts"]}
    meshes = dict(zip(parts, load_source_part_meshes(source_bytes, base, parts.values())))
    prism_tolerance, targets = reshape_profile_meshes(meshes, parts, binding, width_m, profile_mode)
    scene = trimesh.Scene(base_frame="__angrid_parametric__")
    positions, errors = {}, {}
    for name, mesh in meshes.items():
        stored, transform, errors[name] = encode_source_mesh(mesh, (0, 0, 0))
        scene.add_geometry(stored, node_name=name, geom_name=name, transform=transform)
        positions[name] = transform[:3, 3].tolist()
    blob = translated_scene_glb(scene, positions)
    asset = voxelize_glb(blob, base["voxel_size_m"], preserve_origin=True)
    for part in asset["parts"]:
        name = part["part_id"]
        if (parts[name].get("solid_topology", {}).get("volume_classifiable")
                and not part["solid_topology"]["volume_classifiable"]):
            raise WorldError(f"{name}: encoded output lost its solid certification")
    recipe = {"version": 1, "base_asset_ref": base["asset_ref"], "binding": binding,
              "width_m": width_m, "profile_mode": profile_mode, "output_source_sha256": asset["source"]["sha256"]}
    asset["parametric_parts"] = recipe
    asset["asset_ref"] = _asset_digest(asset)
    validate_voxel_asset(asset)
    receipt = {"operation": "edit_parametric_parts", "base_asset_ref": base["asset_ref"],
               "after_ref": asset["asset_ref"], "width_m": width_m, "profile_mode": profile_mode,
               "bound_parts": sorted(targets), "max_vertex_encoding_error_m": max(errors.values()),
               "source_rings": len(binding.get("rings", [])), "reconstructed_prisms": len(binding.get("extrusions", [])),
               "max_source_fit_tolerance_m": prism_tolerance,
               "surface_index_rebuild": "complete_output_asset"}
    return asset, blob, receipt
