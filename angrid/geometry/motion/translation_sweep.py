"""Continuous contact of two versioned source surfaces under a world-space translation."""

from fractions import Fraction
from functools import lru_cache
from itertools import combinations
from math import gcd

from ..spatial.primitives import _along, _box_extent, _cross, _dot, _edges, _subtract
from ..queries.geometry_point import _vector
from ..queries.queries import MAX_CELLS
from ..spatial.oriented_box import BoxFrame, occupied_world_bounds
from ..assets.source_mesh import load_source_part_mesh
from ..assets.source_surfaces import source_surface
from ..spatial.triangle_contact import normal, triangle_contact
from ..assets.volume import part_volume_status
from ..editing.operations import translate
from ...core.errors import SurfaceIndexUnavailable, WorldError
from ...core.world import geometry_world, require_entity


def _clip_time(interval, a_min, a_max, b_min, b_max, speed):
    """Times in [0,1] when the two closed 1D projections intersect."""
    if speed == 0:
        return interval if a_min <= b_max and b_min <= a_max else None
    near = Fraction(b_min - a_max, speed)
    far = Fraction(b_max - a_min, speed)
    if speed < 0:
        near, far = far, near
    lo, hi = max(interval[0], near), min(interval[1], far)
    return (lo, hi) if lo <= hi else None


def _bounds_time(a, b, offset, displacement):
    interval = (Fraction(0), Fraction(1))
    for i, speed in enumerate(displacement):
        interval = _clip_time(interval, a[0][i] + offset[i], a[1][i] + offset[i],
                              b[0][i], b[1][i], speed)
        if interval is None:
            break
    return interval


def _triangle_time(a, b, displacement):
    # Binary mesh coordinates and stored instance pose coefficients lie on a
    # common power-of-two lattice. Integer projections keep SAT exact and cheap.
    points = (*a, *b, displacement)
    scale = max(q.denominator for p in points for q in p)
    points = [tuple(q.numerator * (scale // q.denominator) for q in p) for p in points]
    a, b, speed = points[:3], points[3:6], points[-1]
    basis = [(1, 0, 0), (0, 1, 0), (0, 0, 1)]
    interval = (Fraction(0), Fraction(1))
    for i in range(3):
        axis_a, axis_b = [p[i] for p in a], [p[i] for p in b]
        interval = _clip_time(interval, min(axis_a), max(axis_a), min(axis_b), max(axis_b), speed[i])
        if interval is None:
            return None

    # Normals of the faces of the Minkowski difference: every such face
    # is spanned by two edge directions. A flat difference also needs the
    # in-plane edge normals. The line/point cases cover degenerate triangles.
    edges = [_subtract(q, p) for tri in (a, b) for p, q in _edges(tri)]
    axes = [_cross(u, v) for u, v in combinations(edges, 2)]
    plane = next((axis for axis in axes if any(axis)), None)
    if plane is not None and all(_dot(plane, e) == 0 for e in edges):
        axes.extend(_cross(plane, e) for e in edges)
    elif plane is None:
        edge = next((edge for edge in edges if any(edge)), None)
        if edge is not None:
            axes.extend([edge, *(_cross(edge, e) for e in basis)])

    seen = set()
    for axis in axes:
        divisor = gcd(*axis)
        if not divisor:
            continue
        if next(x for x in axis if x) < 0:
            divisor = -divisor
        axis = tuple(x // divisor for x in axis)
        if axis in seen:
            continue
        seen.add(axis)
        projection_a = [_dot(axis, p) for p in a]
        projection_b = [_dot(axis, p) for p in b]
        interval = _clip_time(interval, min(projection_a), max(projection_a), min(projection_b),
                              max(projection_b), _dot(axis, speed))
        if interval is None:
            break
    return interval


def _target_bounds(entity, parts, root):
    if parts is None:
        return root.bounds
    low = tuple(min(p["bounds_m"]["min"][i] for p in parts) for i in range(3))
    high = tuple(max(p["bounds_m"]["max"][i] for p in parts) for i in range(3))
    return BoxFrame(entity).bounds(low, high)


def _occupied_bounds(entity, parts, root):
    if parts is None:
        return root.bounds
    frame = BoxFrame(entity)
    boxes = []
    for part in parts:
        tree = part["octree"]
        bounds = part.get("inventory", {}).get("occupied_representation_bounds_m")
        if (bounds is None or tree.get("default_leaf_state") != "empty"
                or part.get("indexed_unknown_leaf_count") != 0):
            return None
        boxes.append(occupied_world_bounds(frame, tree, bounds))
    return tuple(tuple(fn(box[side][i] for box in boxes) for i in range(3))
                 for side, fn in enumerate((min, max)))


def _inspect_contact(a, b, interval, displacement, certified, pair, report):
    """Supply witnesses for the two independent predicates tested on this face pair."""
    lo, hi = interval
    fixed_normal = normal(b)
    if (hi == 1 and report["end_area_witness"] is None and any(fixed_normal)
            and not any(_cross(fixed_normal, displacement))):
        end = tuple(_along(p, displacement, 1) for p in a)
        dimension, polygon, _ = triangle_contact(end, b)
        if dimension == 2:
            report["end_area_witness"] = {**pair, "polygon_m": [list(map(float, p)) for p in polygon]}
    if not certified or report["penetration"] is True:
        return
    t = (lo + hi) / 2
    pose = tuple(_along(p, displacement, t) for p in a)
    dimension, polygon, crossing = triangle_contact(pose, b)
    # A positive-area coplanar meeting with nonzero normal velocity at an interior
    # time forces overlap on one side of that time regardless of shell winding.
    through = dimension == 2 and 0 < t < 1 and _dot(fixed_normal, displacement) != 0
    if crossing or through:
        report["penetration"] = True
        report["penetration_witness"] = {
            **pair, "contact_t": float(t), "points_m": [list(map(float, p)) for p in polygon],
            "reason": "transverse_boundary_crossing" if crossing else "interior_time_face_passage",
        }


def _first_contact_target(snapshot, world, report, first, offset, displacement, initially_separate):
    """Express the contact displacement in metres and check its actual stored pose."""
    exact = tuple(first * d for d in displacement)
    numeric = [float(d) for d in exact]
    target = {"displacement_exact_m": [str(d) for d in exact],
              "displacement_m": None, "translate_args": None}
    if tuple(map(Fraction, numeric)) != exact:
        return {**target, "status": "displacement_not_representable"}
    target["displacement_m"] = numeric
    if first == 0 or any(offset):
        return {**target, "status": "contact_at_start" if first == 0 else "virtual_start_pose"}
    if not initially_separate or report.get("has_uncertified_solids"):
        return {**target, "status": "initial_separation_or_solid_topology_unresolved"}

    moving, fixed = report["moving_entity_id"], report["fixed_entity_id"]
    args = {"base_version": snapshot["version"], "ids": [moving], "unit": "m", "delta": numeric}
    try:
        moved = geometry_world(translate(snapshot, **args))
    except (WorldError, OverflowError):
        return {**target, "status": "target_pose_not_representable"}
    for key, expected in ((moving, exact), (fixed, (0, 0, 0))):
        before = require_entity(world, key)["translation_m"]
        after = require_entity(moved, key)["translation_m"]
        shift = tuple(Fraction(b) - Fraction(a) for a, b in zip(before, after))
        if shift != expected:
            return {**target, "status": "target_pose_not_representable"}
    # Only the path ending at first is under consideration here. The old,
    # longer query retains its original penetration and support conclusions.
    return {**target, "status": "target_pose_representable", "translate_args": args}


def query_translation_sweep(world, moving_entity_id, fixed_entity_id, displacement_m, *,
                            moving_part_id=None, fixed_part_id=None, start_offset_m=(0, 0, 0),
                            max_cells=100_000, triangle_budget=100_000,
                            geometry_assets=None, source_loader=None, surface_policy="source_mesh"):
    """Check current world poses at offset + t * displacement for the entire closed interval [0,1]."""
    snapshot = world
    world = geometry_world(snapshot)
    if surface_policy not in ("source_mesh", "indexed_only"):
        raise WorldError("surface_policy must be source_mesh or indexed_only")
    displacement = _vector(displacement_m, "displacement_m")
    offset = _vector(start_offset_m, "start_offset_m")
    if not any(displacement):
        raise WorldError("displacement_m must be nonzero")
    if moving_entity_id == fixed_entity_id and (moving_part_id is None or fixed_part_id is None
                                                 or moving_part_id == fixed_part_id):
        raise WorldError("the two geometry targets must be distinct")
    for name, value in (("max_cells", max_cells), ("triangle_budget", triangle_budget)):
        if type(value) is not int or not 1 <= value <= MAX_CELLS:
            raise WorldError(f"{name} must be an integer between 1 and {MAX_CELLS}")
    assets = geometry_assets or {}

    @lru_cache(maxsize=8)
    def load_mesh(ref, part_id):
        asset = assets[ref]
        part = next(p for p in asset["parts"] if p["part_id"] == part_id)
        if not part.get("native_geometry") and source_loader is None:
            raise WorldError("source mesh bytes required for translation sweep")
        blob = b"" if part.get("native_geometry") else source_loader(ref)
        return load_source_part_mesh(blob, asset, part)

    roots, bounds, certified_parts, envelopes = [], [], [], []
    report = {"world_version": world["version"], "moving_entity_id": moving_entity_id,
              "fixed_entity_id": fixed_entity_id, "moving_part_id": moving_part_id, "fixed_part_id": fixed_part_id,
              "start_offset_m": list(start_offset_m), "displacement_m": list(displacement_m),
              "coordinate_space": "world", "parameter_interval": [0, 1],
              "geometry_basis": ("continuous_translation_indexed_triangles" if surface_policy == "indexed_only"
                                 else "continuous_translation_source_triangles"),
              "complete": False, "penetration": None, "end_support_contact": None,
              "first_boundary_contact_t": None, "first_boundary_contact_t_exact": None,
              "first_contact_target": None,
              "first_boundary_witness": None, "end_area_witness": None, "support_witness": None,
              "penetration_witness": None, "visited_pairs": 0, "candidate_pairs_checked": 0,
              "triangle_pairs_tested": 0, "next_pair": None}
    for entity_id, part_id in ((moving_entity_id, moving_part_id), (fixed_entity_id, fixed_part_id)):
        entity = require_entity(world, entity_id)
        root, _ = source_surface(world, entity, part_id, assets, load_mesh,
                                 indexed_only=surface_policy == "indexed_only")
        if root is None:
            return {**report, "stop_reason": "incomplete_source_surface_coverage"}
        parts = None
        if entity.get("geometry_ref"):
            parts = [p for p in assets[entity["geometry_ref"]]["parts"] if part_id in (p["part_id"], None)]
        certified_parts.append({None} if parts is None else {
            p["part_id"] for p in parts if part_volume_status(p) == "solid_for_closed_meshes"})
        roots.append(root)
        if surface_policy == "indexed_only" and parts:
            # The union of occupied cells is a conservative whole-asset bound,
            # including when one part of that asset is selected. Loose bounds
            # may leave containment unresolved, but cannot certify false separation.
            # The persisted instance also stores this bound; document loading
            # validates it against the asset's occupied representation.
            cover = entity.get("local_bounds_m") or assets[entity["geometry_ref"]].get("voxel_bounds_m")
            bounds.append(BoxFrame(entity).bounds(cover["min"], cover["max"]) if cover else root.bounds)
        else:
            bounds.append(_target_bounds(entity, parts, root))
        if parts and len(certified_parts[-1]) != len(parts):
            report["has_uncertified_solids"] = True
        if surface_policy == "indexed_only":
            envelopes.append(_occupied_bounds(entity, parts, root))

    initial_bounds_time = _bounds_time(*bounds, offset, displacement)
    initially_separate = initial_bounds_time is None or initial_bounds_time[0] > 0
    if surface_policy == "indexed_only" and all(envelopes) and not report.get("has_uncertified_solids"):
        # The selected parts can start disjoint even when both instances use
        # the same full-scene asset and its bounds overlap at all times.
        occupied_time = _bounds_time(*envelopes, offset, displacement)
        if occupied_time is None:
            return {**report, "complete": True, "penetration": False, "end_support_contact": False,
                    "stop_reason": "disjoint_swept_occupied_envelopes",
                    "separation_proof": {"basis": "stored_occupied_bounds", "parameter_interval": [0, 1],
                                         "world_bounds_exact_m": [[[str(v) for v in side] for side in box]
                                                                  for box in envelopes]}}
        initially_separate = initially_separate or occupied_time[0] > 0
    first = first_witness = None
    seen = set()
    pending = [tuple(roots)]
    while pending:
        left, right = pending.pop()
        addresses = [left.address, right.address]
        if report["visited_pairs"] >= max_cells:
            return {**report, "stop_reason": "node_budget_reached", "next_pair": addresses}
        report["visited_pairs"] += 1
        if _bounds_time(left.bounds, right.bounds, offset, displacement) is None:
            continue
        children_a, faces_a = left.inspect()
        children_b, faces_b = right.inspect()
        if not (children_a or faces_a) or not (children_b or faces_b):
            continue
        if children_a or children_b:
            if children_a and (not children_b or _box_extent(left.bounds) >= _box_extent(right.bounds)):
                pending.extend((child, right) for child in children_a)
            else:
                pending.extend((left, child) for child in children_b)
            continue
        for face_a in faces_a:
            for face_b in faces_b:
                if report["candidate_pairs_checked"] >= triangle_budget:
                    return {**report, "stop_reason": "triangle_budget_reached", "next_pair": addresses}
                report["candidate_pairs_checked"] += 1
                key = (left.address["part_id"], face_a, right.address["part_id"], face_b)
                if key in seen:
                    continue
                seen.add(key)
                try:
                    a = tuple(_along(point, offset, 1) for point in left.triangle(face_a))
                    b = right.triangle(face_b)
                except SurfaceIndexUnavailable as error:
                    return {**report, "stop_reason": "surface_index_unavailable", "next_pair": addresses,
                            "detail": str(error), "next_action": "model-prepare-surface-index"}
                report["triangle_pairs_tested"] += 1
                interval = _triangle_time(a, b, displacement)
                if interval is None:
                    continue
                pair = {"moving_part_id": key[0], "moving_face_id": face_a,
                        "fixed_part_id": key[2], "fixed_face_id": face_b}
                if first is None or interval[0] < first:
                    first, first_witness = interval[0], pair
                certified = key[0] in certified_parts[0] and key[2] in certified_parts[1]
                _inspect_contact(a, b, interval, displacement, certified, pair, report)

    report.update(complete=True, first_boundary_witness=first_witness,
                  first_boundary_contact_t=None if first is None else float(first),
                  first_boundary_contact_t_exact=None if first is None else str(first))
    if report["penetration"] is True:
        reason = "penetration_witness"
    elif report.get("has_uncertified_solids"):
        reason = "uncertified_solid_topology"
    elif not initially_separate:
        reason = "initial_interiors_undetermined"
    elif first is not None and first < 1:
        reason = "earlier_boundary_contact_without_interior_certificate"
    else:
        # Initially disjoint regular closed solids cannot gain an open interior
        # intersection before their boundaries first meet, or at that first instant.
        reason = "separated_until_end" if first is not None else "disjoint_throughout"
        report["penetration"] = False
    area = report["end_area_witness"]
    if area is None:
        report["end_support_contact"] = False
    elif report["penetration"] is False:
        report.update(end_support_contact=True, support_witness=area)
    report["stop_reason"] = reason
    if first is not None:
        report["first_contact_target"] = _first_contact_target(
            snapshot, world, report, first, offset, displacement, initially_separate)
    return report
