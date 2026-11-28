"""Material volume of versioned parts, using closed source shells or stored octree leaves."""

from fractions import Fraction
import math

from ..topology.solid_topology import SolidTopology
from ..assets.source_mesh import indexed_part_mesh, load_source_part_meshes
from ..assets.volume import part_volume_status
from ...core.errors import WorldError
from ...core.validation import finite_number


def _integer_vertices(mesh, anchor):
    """Use a per-axis binary lattice with its origin at the supplied point."""
    axes, scale = [], 1
    scales = []
    for coordinates, reference in zip(mesh.vertices.T, anchor):
        ratios = [float(value).as_integer_ratio() for value in coordinates]
        reference_num, reference_den = reference.as_integer_ratio()
        denominator = max(reference_den, max(den for _, den in ratios))
        axis = [number * (denominator // den) for number, den in ratios]
        origin = reference_num * (denominator // reference_den)
        axes.append([number - origin for number in axis])
        scale *= denominator
        scales.append(denominator)
    return list(zip(*axes)), scales, 6 * scale


def _determinant(a, b, c):
    x, y, z = a
    bx, by, bz = b
    cx, cy, cz = c
    return x * (by * cz - bz * cy) + y * (bz * cx - bx * cz) + z * (bx * cy - by * cx)


def _mesh_volume(mesh, topology):
    """Integrate each normalized face once on the exact binary lattice of its vertices."""
    vertices, _, denominator = _integer_vertices(mesh, mesh.vertices[0])
    faces = mesh.faces.tolist()
    numerator = 0
    for shell in topology.shells:
        determinants = 0
        for face_id in shell.face_ids:
            a, b, c = faces[face_id]
            determinants += _determinant(vertices[a], vertices[b], vertices[c])
        magnitude = abs(determinants)
        numerator += -magnitude if shell.nesting_depth % 2 else magnitude
    return Fraction(numerator, denominator)


def _plane_volumes(mesh, topology, anchor, normal):
    """Integrate both material half-spaces without constructing or exporting cut meshes."""
    vertices, scales, denominator = _integer_vertices(mesh, anchor)
    weights = [Fraction(n) / scale for n, scale in zip(normal, scales)]
    unit = max(w.denominator for w in weights)
    nx, ny, nz = [int(w * unit) for w in weights]
    distances = [nx * x + ny * y + nz * z for x, y, z in vertices]
    faces = mesh.faces.tolist()
    total = lower = upper = 0
    # The cut cap contributes zero because the tetrahedron origin is on the plane.
    # A clipped triangle contributes its retained area fraction times its original
    # determinant. Round each rational term outwards on a fixed fine lattice to
    # bound the sum without accumulating unrelated edge denominators.
    precision = 1 << 64
    for shell in topology.shells:
        outward = shell.orientation == "outward"
        sign = 1 if outward == (shell.nesting_depth % 2 == 0) else -1
        for face_id in shell.face_ids:
            i, j, k = faces[face_id]
            term = sign * _determinant(vertices[i], vertices[j], vertices[k]) * precision
            total += term
            a, b, c = sorted((distances[i], distances[j], distances[k]))
            if a >= 0:
                lower += term
                upper += term
            elif c > 0:
                # One vertex in the retained half gives a similar triangle; two
                # vertices give its complement. Zero-distance vertices need no epsilon.
                if b <= 0:
                    num, den = c * c, (c - a) * (c - b)
                else:
                    den = (b - a) * (c - a)
                    num = den - a * a
                q, remainder = divmod(term * num, den)
                lower += q
                upper += q + bool(remainder)
    scale = precision * denominator
    low, high = max(0, lower), min(total, upper)
    return (Fraction(total, scale), (Fraction(total - high, scale), Fraction(total - low, scale)),
            (Fraction(low, scale), Fraction(high, scale)))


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


def measure_asset_volume(asset, source_bytes=None, *, part_id=None, method="source_mesh", indexed_only=False,
                         plane_point_m=None, plane_normal=None):
    """Measure one material set or the union of all parts of the selected asset."""
    if method not in ("source_mesh", "octree_bounds"):
        raise WorldError("method must be source_mesh or octree_bounds")
    split = plane_point_m is not None or plane_normal is not None
    if split and (method != "source_mesh" or part_id is None or
                  any(not isinstance(v, (tuple, list)) or len(v) != 3 or not all(map(finite_number, v))
                      for v in (plane_point_m, plane_normal)) or not any(plane_normal)):
        raise WorldError("plane volumes require one part_id, source_mesh, a finite asset-local point and a nonzero normal")
    parts = [part for part in asset["parts"] if part_id is None or part_id == part["part_id"]]
    if not parts:
        raise WorldError(f"unknown part_id: {part_id}")
    measures, boxes = [], []
    native = asset.get("source", {}).get("format") == "angrid_native"
    if method == "source_mesh":
        if indexed_only:
            meshes = (indexed_part_mesh(asset, part["part_id"]) for part in parts)
            basis = "indexed_surface_triangles"
        else:
            if not native and source_bytes is None:
                raise WorldError("source_mesh volume requires the archived source mesh")
            meshes = load_source_part_meshes(source_bytes, asset, parts)
            basis = "native_boundary_triangles" if native else "hash_verified_source_triangles"
        for part, mesh in zip(parts, meshes):
            if split:
                topology = SolidTopology.from_mesh(mesh)
                total, neg, pos = None, (None, None), (None, None)
                if topology.volume_classifiable:
                    total, neg, pos = _plane_volumes(mesh, topology, plane_point_m, plane_normal)
                return {"asset_ref": asset["asset_ref"], "part_id": part_id, "method": method,
                        "unit": "m^3", "geometry_basis": basis, "coordinate_space": "asset_local",
                        "source_triangle_count": len(mesh.faces), "shell_count": len(topology.shells),
                        "plane_point_m": list(plane_point_m), "plane_normal": list(plane_normal),
                        "stop_reason": "closed_shell_halfspace_integration" if total is not None else topology.reason,
                        **_measurement(total, total), "negative_halfspace": _measurement(*neg),
                        "positive_halfspace": _measurement(*pos)}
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
