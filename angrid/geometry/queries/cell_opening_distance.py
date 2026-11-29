"""Measure finite openings between straight wall-base sections in a shared plane."""

import math
from fractions import Fraction
from itertools import pairwise

from shapely import LineString, box, get_parts, intersection_all, union_all
from shapely.affinity import affine_transform
from shapely.ops import nearest_points

from ...core.errors import WorldError
from ...core.rotation import is_lattice_rotation, rotation_matrix
from ...core.validation import finite_number
from ..io.projected_grid import grid_phases
from .queries import distance_interval


def _covers(grid):
    pitch = grid["pitch_m"]
    certain, possible = [], []
    for (hx, hy), blocks in grid_phases(grid):
        dx, dy = hx / 2, hy / 2
        inner, uncertain = [], []
        for x, y, right, top, state in blocks:
            rectangle = box((x+dx)*pitch, (y+dy)*pitch, (right+dx)*pitch, (top+dy)*pitch)
            (inner if state == "solid" else uncertain).append(rectangle)
        inside = union_all(inner)
        certain.append(inside)
        possible.append(union_all([inside, *uncertain]))
    return union_all(certain), intersection_all(possible)


def _nearby_cells(grid, point):
    """Address supporting projected cells in each indexed phase, including their containing block."""
    pitch = grid["pitch_m"]
    refs = []
    for (hx, hy), blocks in grid_phases(grid):
        u, v = point[0]/pitch - hx/2, point[1]/pitch - hy/2
        closest = {}
        for index, (x, y, right, top, state) in enumerate(blocks):
            distance = max(0., x-u, u-right)**2 + max(0., y-v, v-top)**2
            if state not in closest or distance < closest[state][0]:
                cell = [max(x, min(right-1, math.floor(u))), max(y, min(top-1, math.floor(v)))]
                closest[state] = (distance, {"state": state, "block": index, "cell_uv": cell})
        refs.append({"half_cell_offset": [hx, hy], "cells": [entry[1] for entry in closest.values()]})
    return refs


def _exact_grid_transforms(inputs, max_coordinate):
    """A common binary lattice keeps all planar coordinate additions exact in the identity/quarter-turn case."""
    if any(not is_lattice_rotation(pose[0]) for grid, pose in inputs):
        return False
    coordinates = [Fraction(v) for grid, pose in inputs for v in (*grid["origin_m"], *pose[1], grid["pitch_m"]/2)]
    scale = max(v.denominator for v in coordinates)
    return max(float(max_coordinate), *(abs(float(v)) for v in coordinates)) * scale < 2**49


def _frame(grid, pose):
    """The import grid is translated by origin_m before applying the instance pose."""
    import numpy as np

    matrix = np.array(rotation_matrix(pose[0]))
    origin = np.array(pose[1]) + matrix @ grid["origin_m"]
    axis = "xyz".index(grid["axis"])
    return matrix[:, [i for i in range(3) if i != axis]], matrix[:, axis], origin


def _bounds_of_blocks(inner, outer, tangent):
    blocks = []
    for part in sorted(get_parts(outer), key=lambda item: item.bounds[tangent]):
        material = inner.intersection(part)
        # This operation measures straight wall bases. It must not bridge a
        # recessed or curved jamb, nor use a thickness unrelated to that jamb.
        if part.geom_type != "Polygon" or not part.equals(part.envelope) or material.is_empty:
            return None
        if material.geom_type != "Polygon" or not material.equals(material.envelope):
            return None
        blocks.append((material.bounds, part.bounds))
    return blocks


def _cover_terms(shape, segment):
    boundary = shape.boundary.distance(segment)
    if shape.covers(segment):
        return 0., boundary
    return shape.distance(segment), 0.


def _minimum_status(lower, upper, threshold):
    if threshold is None:
        return None
    if lower >= threshold:
        return "pass"
    return "fail" if upper < threshold else "unresolved"


def _boundary_witness(segment, inner, outer):
    """A point of the true boundary lies between a material and an exterior witness."""
    candidates = []
    for cover in (inner, outer):
        g, _ = nearest_points(segment, cover.boundary)
        if not outer.covers(g):
            _, material = nearest_points(g, inner)
            ray = LineString([g.coords[0], material.coords[0]])
            crossings = ray.intersection(outer)
            exterior = g if crossings.is_empty else nearest_points(g, crossings)[1]
        elif inner.covers(g):
            _, exterior = nearest_points(g, outer.boundary)
            if exterior.equals(g):
                material = g
            else:
                ray = LineString([g.coords[0], exterior.coords[0]])
                crossings = ray.intersection(inner.boundary)
                material = g if crossings.is_empty else nearest_points(g, crossings)[1]
        else:
            _, exterior = nearest_points(g, outer.boundary)
            _, material = nearest_points(g, inner)
        # The distance to any point of the witness chord is bounded by its endpoints.
        upper = max(g.distance(material), g.distance(exterior))
        radius = material.distance(exterior) / 2
        midpoint = [(a+b)/2 for a, b in zip(material.coords[0], exterior.coords[0])]
        candidates.append((upper, radius, midpoint, g.coords[0]))
    return min(candidates)


def opening_footprint_distances(wall, floor, subject, normal_axis, side, tolerance_m, threshold_m):
    import numpy as np

    if normal_axis not in ("x", "y", "z") or normal_axis == wall[0]["axis"] or side not in ("min", "max"):
        raise WorldError("normal_axis must be a wall-grid in-plane axis; side must be min or max")
    if (not finite_number(tolerance_m) or tolerance_m <= 0
            or threshold_m is not None and (not finite_number(threshold_m) or threshold_m < 0)):
        raise WorldError("tolerance_m must be positive and threshold_m nonnegative")
    w, f, s = [g for g, pose in (wall, floor, subject)]
    plane, up, origin = _frame(*wall)
    world_scales = [1., *map(abs, origin)]

    def in_wall_grid(pair):
        basis, direction, offset = _frame(*pair)
        # A footprint computed about another axis is never a valid substitute
        # for projecting the tilted solid. Arbitrary in-plane yaw is allowed.
        if not np.array_equal(up, direction):
            raise WorldError("support and projection grid normals must match at the selected poses")
        rotation = plane.T @ basis
        delta = offset - origin
        shift = plane.T @ delta
        transform = [*rotation[0], *rotation[1], *shift]
        inner, outer = _covers(pair[0])
        world_scales.extend(abs(x) for x in (*offset, *delta, *outer.bounds))
        return affine_transform(inner, transform), affine_transform(outer, transform), np.dot(up, delta)

    floor_inner, _, floor_h = in_wall_grid(floor)
    subject_inner, subject_outer, _ = in_wall_grid(subject)
    wall_inner, wall_outer = _covers(w)
    world_scales.extend(map(abs, wall_outer.bounds))
    # Support endpoints and distance bounds include the error of the floating
    # point rigid transform as well as the measured cell enclosure.
    pad = 128 * math.ulp(max(world_scales))
    wi = [index * w["pitch_m"] for index in w["support_index"]]
    fi = [float(floor_h + index * f["pitch_m"]) for index in f["support_index"]]
    height_delta = [wi[0] - fi[1] - pad, wi[1] - fi[0] + pad]
    result = {"geometry_basis": "imported_projected_square_cells", "openings": [],
              "wall_minus_floor_height_interval_m": height_delta, "threshold_m": threshold_m,
              "tolerance_m": tolerance_m, "wall_normal_axis_local": normal_axis, "wall_side": side,
              "indexed_projection_blocks": sum(len(rows) for grid in (w, f, s) for _, rows in grid_phases(grid))}
    if max(map(abs, height_delta)) > tolerance_m:
        return dict(result, status="unresolved_wall_floor_height")
    plane_axes = [a for a in "xyz" if a != w["axis"]]
    n = plane_axes.index(normal_axis)
    t = 1 - n
    blocks = _bounds_of_blocks(wall_inner, wall_outer, t)
    if blocks is None or not blocks:
        return dict(result, status="unresolved_wall_base_geometry")
    if floor_inner.is_empty or subject_inner.is_empty:
        return dict(result, status="unresolved_no_inner_cover")

    def world_point(uv):
        return [float(v) for v in origin + plane @ uv + up * (sum(fi) / 2)]

    for (left, left_outer), (right, right_outer) in pairwise(blocks):
        if left_outer[t+2] >= right_outer[t]:
            return dict(result, status="unresolved_nonseparated_base_sections")
        at = n + (2 if side == "max" else 0)
        lateral_bounds = sorted((left[at], left_outer[at], right[at], right_outer[at]))
        lateral = [lateral_bounds[0], lateral_bounds[-1]]
        tangents = [(left[t+2], left_outer[t+2]), (right_outer[t], right[t])]
        endpoint_intervals, nominal, errors = [], [], []
        for span in tangents:
            rect = [lateral, span] if n == 0 else [span, lateral]
            uv = [sum(r) / 2 for r in rect]
            nominal.append(uv)
            endpoint_intervals.append(rect)
            errors.append(math.hypot(*(b - a for a, b in rect)) / 2 + pad)
        segment = LineString(nominal)
        shift = max(errors)
        params = {"endpoints_world_m": [world_point(uv) for uv in nominal],
                  "endpoint_boxes_wall_grid_uv_m": endpoint_intervals,
                  "endpoint_planar_error_upper_m": errors,
                  "floor_height_error_upper_m": (fi[1] - fi[0]) / 2 + pad,
                  "wall_grid_origin_world_m": origin.tolist(), "wall_grid_uv_world_axes": plane.T.tolist()}
        if lateral[1] - lateral[0] > 2*tolerance_m:
            result["openings"].append(dict(params, status="unresolved_wall_face_alignment"))
            continue
        # With a setback along the full base the projected gap is still a
        # candidate, but it cannot be presented as a wall-to-floor opening.
        floor_slack = tolerance_m - shift
        floor_meets = floor_slack >= 0 and floor_inner.buffer(floor_slack).covers(segment)
        if not floor_meets:
            result["openings"].append(dict(params, status="unresolved_floor_edge"))
            continue
        to_outer, from_outer = _cover_terms(subject_outer, segment)
        to_inner, from_inner = _cover_terms(subject_inner, segment)
        lo = max(0., max(to_outer, from_inner) - shift - pad)
        hi = max(to_inner, from_outer) + shift + pad
        row = dict(params, status="bounded", distance_interval_m=[lo, hi], threshold_status=_minimum_status(lo, hi, threshold_m),
                   distance_midpoint_error_upper_m=(hi-lo)/2 + pad,
                   opening_model="straight segment joining facing edges of adjacent wall-base sections",
                   wall_evidence="each wall-base section is enclosed between inner and outer grid rectangles",
                   straight_wall_certified=wall_inner.equals(wall_outer) and lateral[0] == lateral[1])
        if (all(rect[0][0] == rect[0][1] and rect[1][0] == rect[1][1] for rect in endpoint_intervals)
                and subject_inner.equals(subject_outer) and _exact_grid_transforms((wall, floor, subject), max(world_scales))):
            gp, sp = nearest_points(segment, subject_inner.boundary)
            squared = sum((Fraction(a) - Fraction(b))**2 for a, b in zip(gp.coords[0], sp.coords[0]))
            lo, hi = distance_interval(squared)
            squared_threshold = None if threshold_m is None else Fraction(threshold_m)**2
            row.update(distance_interval_m=[lo, hi], distance_midpoint_error_upper_m=hi-lo,
                       threshold_status=_minimum_status(squared, squared, squared_threshold))
        upper, radius, midpoint, segment_point = _boundary_witness(segment, subject_inner, subject_outer)
        subject_plane, _, subject_origin = _frame(*subject)
        subject_uv = subject_plane.T @ (np.array(world_point(midpoint)) - subject_origin)
        row["nearest_pair"] = {"footprint_world_m": world_point(midpoint), "segment_world_m": world_point(segment_point),
            "footprint_planar_error_upper_m": radius + pad, "segment_planar_error_upper_m": shift,
            "distance_suboptimality_upper_m": max(0., upper + shift + pad - lo), "basis": "boundary_crossing_enclosure",
            "footprint_evidence": {"input": "subject", "nearby_cells": _nearby_cells(s, subject_uv)},
            "segment_evidence": {"input": "wall", "endpoint_cells": [_nearby_cells(w, uv) for uv in nominal],
                                 "segment_fraction": float((segment_point[t]-nominal[0][t]) / (nominal[1][t]-nominal[0][t])),
                                 "height_input": "floor"}}
        result["openings"].append(row)
    return dict(result, status="complete" if all(r["status"] == "bounded" for r in result["openings"]) else "unresolved")
