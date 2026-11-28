"""Material volume of versioned parts, using closed source shells or stored octree leaves."""

from fractions import Fraction
import math

from ..topology.solid_topology import SolidTopology
from ..assets.source_mesh import load_source_part_meshes
from ..assets.volume import part_volume_status
from ...core.errors import WorldError


def _mesh_volume(mesh, topology):
    """Integrate each normalized face once on the exact binary lattice of its vertices."""
    axes, scale = [], 1
    for coordinates in mesh.vertices.T:
        ratios = [float(value).as_integer_ratio() for value in coordinates]
        denominator = max(den for _, den in ratios)
        axis = [number * (denominator // den) for number, den in ratios]
        origin = axis[0]
        axes.append([number - origin for number in axis])
        scale *= denominator
    vertices = list(zip(*axes))
    faces = mesh.faces.tolist()
    numerator = 0
    for shell in topology.shells:
        determinants = 0
        for face_id in shell.face_ids:
            a, b, c = faces[face_id]
            x, y, z = vertices[a]
            bx, by, bz = vertices[b]
            cx, cy, cz = vertices[c]
            determinants += x * (by * cz - bz * cy) + y * (bz * cx - bx * cz) + z * (bx * cy - by * cx)
        magnitude = abs(determinants)
        numerator += -magnitude if shell.nesting_depth % 2 else magnitude
    return Fraction(numerator, 6 * scale)


def _source_part(part, mesh):
    topology = SolidTopology.from_mesh(mesh)
    evidence = {"part_id": part["part_id"], "source_triangle_count": len(mesh.faces),
                "shell_count": len(topology.shells)}
    if not topology.volume_classifiable:
        return None, None, {**evidence, "stop_reason": topology.reason}
    volume = _mesh_volume(mesh, topology)
    return volume, volume, {**evidence, "stop_reason": "closed_nested_shells_integrated"}


def _octree_part(part):
    tree = part["octree"]
    evidence = {"part_id": part["part_id"]}
    if (part_volume_status(part) != "solid_for_closed_meshes"
            or part.get("surface_evidence", {}).get("candidate_coverage") != "conservative"):
        reason = part.get("solid_topology", {}).get("reason") or "uncertified_octree_material"
        return None, None, {**evidence, "stop_reason": reason}
    # A compressed leaf contributes 8**(D-depth) finest-cell volumes. Branches
    # contribute only their implicit default children. Refined assets can contain
    # leaves at different depths, so the import-time voxel counts cannot be used.
    units = dict.fromkeys(("solid", "empty", "boundary", "unknown"), 0)
    depth = tree["max_depth"]
    for node in tree["nodes"]:
        leaf_units = 8 ** (depth - node["depth"])
        if "state" in node:
            units[node["state"]] += leaf_units
        else:
            omitted = 8 - node["child_mask"].bit_count()
            units[tree["default_leaf_state"]] += omitted * (leaf_units // 8)
    unit_volume = (Fraction(tree["root_size_m"]) / 2**depth) ** 3
    lower = units["solid"] * unit_volume
    unresolved = (units["unknown"] + units["boundary"]) * unit_volume
    return lower, lower + unresolved, {
        **evidence, "stop_reason": "stored_leaves_aggregated",
        "stored_node_count": len(tree["nodes"]),
        "unresolved_cell_volume_m3": _rounded(unresolved, upper=True),
    }


def _rounded(value, *, upper):
    """Round outwards when publishing a rational bound through JSON numbers."""
    if value is None:
        return None
    try:
        result = float(value)
    except OverflowError as exc:
        raise WorldError("volume exceeds the finite output range") from exc
    if (upper and result < value) or (not upper and result > value):
        result = math.nextafter(result, math.inf if upper else -math.inf)
    if not math.isfinite(result):
        raise WorldError("volume exceeds the finite output range")
    return result


def _measurement(lower, upper):
    exact = lower is not None and lower == upper
    return {"status": "measured" if exact else "unknown" if upper is None else "bounded",
            "lower_bound_m3": _rounded(lower, upper=False), "upper_bound_m3": _rounded(upper, upper=True),
            "volume_m3": float(lower) if exact else None}


def measure_cube_volume(width, *, method="source_mesh"):
    """Measure a lattice cube using the same output rounding as a closed source mesh."""
    volume = Fraction(width) ** 3
    return {"method": method, "geometry_basis": "analytic_cube", "unit": "m^3",
            "aggregation": "material_union", "stop_reason": "analytic_cube_volume",
            **_measurement(volume, volume)}


def _box_volume(box):
    return math.prod(b - a for a, b in zip(*box))


def _box_union_measure(boxes, axis=0):
    """Measure an axis-aligned union by exact slab integration for small selections."""
    cuts = sorted({side[axis] for box in boxes for side in box})
    total = 0
    for a, b in zip(cuts, cuts[1:]):
        active = [box for box in boxes if box[0][axis] <= a and b <= box[1][axis]]
        if active:
            total += (b - a) * (1 if axis == 2 else _box_union_measure(active, axis + 1))
    return total


def _union_bounds(measures, boxes):
    if len(measures) == 1:
        lower, upper, evidence = measures[0]
        return lower, upper, evidence["stop_reason"]
    if any(upper is None for _, upper, _ in measures):
        return None, None, "uncertified_part_material"
    lowers = [lower for lower, _, _ in measures]
    uppers = [upper for _, upper, _ in measures]
    # If all AABBs are disjoint along one axis then no pair of solids can overlap.
    for axis in range(3):
        ranges = sorted((low[axis], high[axis]) for low, high in boxes)
        if all(first[1] <= second[0] for first, second in zip(ranges, ranges[1:])):
            return sum(lowers), sum(uppers), "disjoint_part_bounds"
    if len(boxes) <= 24:
        box_union = _box_union_measure(boxes)
        box_sum = sum(map(_box_volume, boxes))
        # Redundant material can never exceed the multiplicity excess of its
        # enclosing boxes. This also resolves arbitrary overlaps of solid boxes.
        lower = max(max(lowers), sum(lowers) - (box_sum - box_union))
        upper = min(sum(uppers), box_union)
        return lower, upper, "part_union_bounded_by_box_overlay"
    return max(lowers), sum(uppers), "part_union_bounded_by_individual_volumes"


def measure_asset_volume(asset, source_bytes=None, *, part_id=None, method="source_mesh"):
    """Measure one material set or the union of all parts of the selected asset."""
    if method not in ("source_mesh", "octree_bounds"):
        raise WorldError("method must be source_mesh or octree_bounds")
    parts = [part for part in asset["parts"] if part_id is None or part_id == part["part_id"]]
    if not parts:
        raise WorldError(f"unknown part_id: {part_id}")
    measures, boxes = [], []
    native = asset.get("source", {}).get("format") == "angrid_native"
    if method == "source_mesh":
        if not native and source_bytes is None:
            raise WorldError("source_mesh volume requires the archived source mesh")
        basis = "native_boundary_triangles" if native else "hash_verified_source_triangles"
        for part, mesh in zip(parts, load_source_part_meshes(source_bytes, asset, parts)):
            measures.append(_source_part(part, mesh))
            boxes.append(tuple(tuple(map(Fraction, row)) for row in mesh.bounds))
    else:
        basis = "stored_octree_cells"
        for part in parts:
            measures.append(_octree_part(part))
            bounds = part["bounds_m"]
            boxes.append(tuple(tuple(map(Fraction, bounds[key])) for key in ("min", "max")))
    lower, upper, reason = _union_bounds(measures, boxes)
    return {"asset_ref": asset["asset_ref"], "part_id": part_id, "part_count": len(parts),
            "aggregation": "material_union", "method": method, "geometry_basis": basis, "unit": "m^3",
            **_measurement(lower, upper), "stop_reason": reason,
            "parts": [{**evidence, **_measurement(low, high)} for low, high, evidence in measures[:64]],
            "parts_truncated": len(measures) > 64}
