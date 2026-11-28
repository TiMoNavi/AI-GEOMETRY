"""Bounded triangle-mesh section extraction with explicit evidence coverage."""

from collections import defaultdict, deque
from fractions import Fraction
import math

from ...core.rotation import IDENTITY, rotate_vector, valid_axes
from ...core.errors import WorldError
from ...core.validation import finite_number


def _vector(value, label):
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        raise WorldError(f"{label} must contain three finite metre coordinates")
    if not all(finite_number(component) for component in value):
        raise WorldError(f"{label} must contain three finite metre coordinates")
    return tuple(float(component) for component in value)


def _subtract(first, second):
    return tuple(a - b for a, b in zip(first, second))


def _dot(first, second):
    return sum(a * b for a, b in zip(first, second))


def _cross(first, second):
    return (
        first[1] * second[2] - first[2] * second[1],
        first[2] * second[0] - first[0] * second[2],
        first[0] * second[1] - first[1] * second[0],
    )


def _add_scaled(origin, direction, scale):
    return tuple(value + scale * delta for value, delta in zip(origin, direction))


def _plane_basis(normal):
    reference = (1.0, 0.0, 0.0) if abs(normal[0]) < 0.8 else (0.0, 1.0, 0.0)
    first = _cross(normal, reference)
    first_length = math.sqrt(_dot(first, first))
    first = tuple(value / first_length for value in first)
    second = _cross(normal, first)
    return first, second


def _point_key(point_2d, tolerance_m):
    return tuple(round(component / tolerance_m) for component in point_2d)


def _signed_polygon_area(points):
    # Fan triangles around a contour vertex avoid subtracting products of large
    # absolute coordinates when a small feature is far from the world origin.
    x0, y0 = points[0]
    return 0.5 * math.fsum(
        (points[i][0] - x0) * (points[i + 1][1] - y0)
        - (points[i][1] - y0) * (points[i + 1][0] - x0)
        for i in range(1, len(points) - 1)
    )


def _point_on_segment(point, start, end, tolerance):
    edge = (end[0] - start[0], end[1] - start[1])
    offset = (point[0] - start[0], point[1] - start[1])
    length_squared = edge[0] * edge[0] + edge[1] * edge[1]
    if length_squared == 0:
        return math.hypot(*offset) <= tolerance
    cross = edge[0] * offset[1] - edge[1] * offset[0]
    if abs(cross) > tolerance * math.sqrt(length_squared):
        return False
    projection = offset[0] * edge[0] + offset[1] * edge[1]
    return -tolerance * math.sqrt(length_squared) <= projection <= length_squared + tolerance * math.sqrt(length_squared)


def _point_polygon_location(point, polygon, tolerance):
    inside = False
    for index, start in enumerate(polygon):
        end = polygon[(index + 1) % len(polygon)]
        if _point_on_segment(point, start, end, tolerance):
            return 0
        if (start[1] > point[1]) != (end[1] > point[1]):
            crossing_x = start[0] + (point[1] - start[1]) * (
                end[0] - start[0]
            ) / (end[1] - start[1])
            if point[0] < crossing_x:
                inside = not inside
    return 1 if inside else -1


def _segments_intersect(first_start, first_end, second_start, second_end, tolerance):
    def orientation(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    values = (
        orientation(first_start, first_end, second_start),
        orientation(first_start, first_end, second_end),
        orientation(second_start, second_end, first_start),
        orientation(second_start, second_end, first_end),
    )
    scale = max(
        math.hypot(first_end[0] - first_start[0], first_end[1] - first_start[1]),
        math.hypot(second_end[0] - second_start[0], second_end[1] - second_start[1]),
        1.0,
    )
    epsilon = tolerance * scale
    if values[0] * values[1] < -epsilon * epsilon and values[2] * values[3] < -epsilon * epsilon:
        return True
    return (
        (abs(values[0]) <= epsilon and _point_on_segment(second_start, first_start, first_end, tolerance))
        or (abs(values[1]) <= epsilon and _point_on_segment(second_end, first_start, first_end, tolerance))
        or (abs(values[2]) <= epsilon and _point_on_segment(first_start, second_start, second_end, tolerance))
        or (abs(values[3]) <= epsilon and _point_on_segment(first_end, second_start, second_end, tolerance))
    )


def _components(adjacency):
    remaining = set(adjacency)
    while remaining:
        start = min(remaining)
        queue = deque([start])
        component = set()
        while queue:
            vertex = queue.popleft()
            if vertex in component:
                continue
            component.add(vertex)
            queue.extend(adjacency[vertex] - component)
        remaining.difference_update(component)
        yield component


def _trace_loop(component, adjacency):
    if len(component) < 3 or any(len(adjacency[vertex]) != 2 for vertex in component):
        return None
    start = min(component)
    previous = None
    current = start
    ordered = []
    while True:
        ordered.append(current)
        candidates = sorted(adjacency[current] - ({previous} if previous is not None else set()))
        if not candidates:
            return None
        following = candidates[0]
        if following == start:
            return ordered if len(ordered) == len(component) else None
        if following in ordered:
            return None
        previous, current = current, following


def _loop_self_intersects(points, tolerance):
    count = len(points)
    for first_index in range(count):
        first_next = (first_index + 1) % count
        for second_index in range(first_index + 1, count):
            second_next = (second_index + 1) % count
            if first_index == second_index or first_next == second_index or second_next == first_index:
                continue
            if _segments_intersect(
                points[first_index], points[first_next],
                points[second_index], points[second_next],
                tolerance,
            ):
                return True
    return False


def _section_result(
    *,
    plane_point_m,
    plane_normal,
    coordinate_space,
    tolerance_m,
    source_complete,
    closed_mesh,
    triangles_count,
    triangles_tested,
    intersected_face_ids,
    segments,
    contours,
    touch_points,
    coplanar_face_ids,
    area,
    area_status,
    stop_reason,
):
    return {
        "metric": "triangle_mesh_plane_section",
        "geometry_basis": "source_triangles",
        "unit": "m",
        "coordinate_space": coordinate_space,
        "plane_point_m": list(plane_point_m),
        "plane_normal": list(plane_normal),
        "tolerance_m": tolerance_m,
        "source_complete": source_complete,
        "closed_mesh": closed_mesh,
        "candidate_triangle_count": triangles_count,
        "triangles_tested": triangles_tested,
        "intersected_face_ids": sorted(intersected_face_ids),
        "segments": segments,
        "contours": contours,
        "touch_points_m": touch_points,
        "coplanar_face_ids": sorted(coplanar_face_ids),
        "section_area_m2": area,
        "area_status": area_status,
        "complete_for_section": area_status == "determined",
        "stop_reason": stop_reason,
    }


def measure_triangle_mesh_section(
    triangles_m,
    face_ids,
    plane_point_m,
    plane_normal,
    *,
    source_complete=False,
    closed_mesh=None,
    volume_classifiable=None,
    coordinate_space="asset_local",
    translation_m=(0, 0, 0),
    rotation_axes=IDENTITY,
    tolerance_m=1e-9,
    triangle_budget=None,
    section_candidates_complete=False,
    mesh_origin=None,
):
    """Intersect source triangles with a plane and measure closed contours.

    The caller must set source_complete only when every source face for the
    requested object or part is represented in triangles_m. Section area is
    determined only for complete, topology-certified material whose plane
    intersection forms non-branching contours without coplanar faces. A caller
    supplying volume_classifiable can reuse a prior certification of these faces.
    Otherwise a candidate area triggers a topology check. rotation_axes followed
    by translation_m places source vertices in the frame of the requested plane.

    A conservative index may supply only the faces that can touch the plane's
    tolerance slab. In that case section_candidates_complete certifies this
    particular section, and volume_classifiable must come from the entire part.
    mesh_origin preserves the full mesh's contour quantization frame.
    """
    if type(section_candidates_complete) is not bool:
        raise WorldError("section_candidates_complete must be a boolean")
    if section_candidates_complete and volume_classifiable is None:
        raise WorldError("indexed section coverage requires a whole-part topology classification")
    if not isinstance(triangles_m, (list, tuple)) or (not triangles_m and not section_candidates_complete):
        raise WorldError("triangles_m must contain source triangles")
    if not isinstance(face_ids, (list, tuple)) or len(face_ids) != len(triangles_m):
        raise WorldError("face_ids must contain one stable ID per triangle")
    if any(type(face_id) is not int or face_id < 0 for face_id in face_ids):
        raise WorldError("face_ids must contain non-negative integer IDs")
    if len(set(face_ids)) != len(face_ids):
        raise WorldError("face_ids must be unique")
    if type(source_complete) is not bool:
        raise WorldError("source_complete must be a boolean")
    if closed_mesh is not None and type(closed_mesh) is not bool:
        raise WorldError("closed_mesh must be true, false, or null")
    if volume_classifiable is not None and type(volume_classifiable) is not bool:
        raise WorldError("volume_classifiable must be true, false, or null")
    if not isinstance(coordinate_space, str) or not coordinate_space.strip():
        raise WorldError("coordinate_space must be a non-empty string")
    if not finite_number(tolerance_m) or tolerance_m <= 0:
        raise WorldError("tolerance_m must be finite and positive")
    if triangle_budget is None:
        triangle_budget = max(1, len(triangles_m))
    if type(triangle_budget) is not int or triangle_budget < 1:
        raise WorldError("triangle_budget must be a positive integer")

    plane_point = _vector(plane_point_m, "plane_point_m")
    raw_normal = _vector(plane_normal, "plane_normal")
    translation = _vector(translation_m, "translation_m")
    if not valid_axes(rotation_axes):
        raise WorldError("rotation_axes must specify a proper rotation")
    normal_scale = max(map(abs, raw_normal))
    if normal_scale == 0:
        raise WorldError("plane_normal must be non-zero")
    scaled_normal = tuple(value / normal_scale for value in raw_normal)
    normal_length = math.hypot(*scaled_normal)
    normal = tuple(value / normal_length for value in scaled_normal)
    basis = _plane_basis(normal)

    tested_count = min(len(triangles_m), triangle_budget)
    tested_triangles = []
    for index, triangle in enumerate(triangles_m[:tested_count]):
        if not isinstance(triangle, (list, tuple)) or len(triangle) != 3:
            raise WorldError(f"face {face_ids[index]} must contain three vertices")
        tested_triangles.append([
            rotate_vector(rotation_axes, _vector(vertex, f"face {face_ids[index]} vertex")) for vertex in triangle
        ])

    effective_source_complete = source_complete and tested_count == len(triangles_m)
    plane_coverage_complete = (source_complete or section_candidates_complete) and tested_count == len(triangles_m)
    point_records = {}
    segments_by_key = {}
    touch_point_keys = set()
    coplanar_face_ids = set()
    intersected_face_ids = set()

    # The normal component of a distant in-plane anchor may cancel completely.
    # Form this single offset from the exact input floats before normalizing.
    # Every per-vertex and contour calculation then uses mesh-local differences.
    if mesh_origin is not None:
        origin = rotate_vector(rotation_axes, _vector(mesh_origin, "mesh_origin"))
    else:
        origin = tested_triangles[0][0] if tested_triangles else (0., 0., 0.)
    offset_numerator = sum(
        Fraction(coefficient) * (Fraction(local) + Fraction(shift) - Fraction(anchor))
        for coefficient, local, shift, anchor in zip(raw_normal, origin, translation, plane_point)
    )
    offset_denominator = Fraction(normal_scale) * Fraction(normal_length)
    try:
        origin_distance = float(offset_numerator / offset_denominator)
    except OverflowError as error:
        raise WorldError("section plane distance exceeds the supported finite metre range") from error

    def signed_distance(point):
        return math.fsum((origin_distance, normal[0] * point[0],
                          normal[1] * point[1], normal[2] * point[2]))

    def register_point(point):
        snapped = _add_scaled(point, normal, -signed_distance(point))
        projected = (_dot(snapped, basis[0]), _dot(snapped, basis[1]))
        key = _point_key(projected, tolerance_m)
        output_point = tuple(math.fsum(values) for values in zip(snapped, origin, translation))
        point_records.setdefault(key, {"point_m": output_point, "point_2d_m": projected})
        return key

    for index, vertices in enumerate(tested_triangles):
        triangle = [_subtract(vertex, origin) for vertex in vertices]
        distances = [signed_distance(vertex) for vertex in triangle]
        on_plane = [abs(distance) <= tolerance_m for distance in distances]
        if all(on_plane):
            coplanar_face_ids.add(face_ids[index])
            intersected_face_ids.add(face_ids[index])
            continue

        intersections = []
        for vertex_index, is_on_plane in enumerate(on_plane):
            if is_on_plane:
                intersections.append(triangle[vertex_index])
        for first in range(3):
            second = (first + 1) % 3
            first_distance, second_distance = distances[first], distances[second]
            if ((first_distance < -tolerance_m and second_distance > tolerance_m)
                    or (first_distance > tolerance_m and second_distance < -tolerance_m)):
                fraction = first_distance / (first_distance - second_distance)
                intersections.append(_add_scaled(
                    triangle[first], _subtract(triangle[second], triangle[first]), fraction
                ))

        unique_keys = sorted({register_point(point) for point in intersections})
        if not unique_keys:
            continue
        intersected_face_ids.add(face_ids[index])
        if len(unique_keys) == 1:
            touch_point_keys.add(unique_keys[0])
            continue
        if len(unique_keys) != 2:
            coplanar_face_ids.add(face_ids[index])
            continue

        first_key, second_key = unique_keys
        segment_key = (first_key, second_key)
        segment = segments_by_key.setdefault(segment_key, {"face_ids": set()})
        segment["face_ids"].add(face_ids[index])

    adjacency = defaultdict(set)
    for first_key, second_key in segments_by_key:
        if first_key == second_key:
            touch_point_keys.add(first_key)
            continue
        adjacency[first_key].add(second_key)
        adjacency[second_key].add(first_key)

    segment_results = []
    for segment_id, ((first_key, second_key), data) in enumerate(sorted(segments_by_key.items())):
        if first_key == second_key:
            continue
        segment_results.append({
            "segment_id": segment_id,
            "face_ids": sorted(data["face_ids"]),
            "points_m": [
                list(point_records[first_key]["point_m"]),
                list(point_records[second_key]["point_m"]),
            ],
        })

    loop_records = []
    open_components = []
    for component in _components(adjacency):
        ordered = _trace_loop(component, adjacency)
        if ordered is None:
            open_components.append(sorted(component))
            continue
        points_2d = [point_records[key]["point_2d_m"] for key in ordered]
        points_3d = [point_records[key]["point_m"] for key in ordered]
        signed_area = _signed_polygon_area(points_2d)
        loop_records.append({
            "points_m": [list(point) for point in points_3d],
            "points_2d_m": [list(point) for point in points_2d],
            "signed_area_m2": signed_area,
            "area_m2": abs(signed_area),
        })

    contours = []
    for index, loop in enumerate(loop_records):
        contours.append({
            "contour_id": index,
            "closed": True,
            "nesting_depth": None,
            "points_m": loop["points_m"],
            "signed_area_m2": loop["signed_area_m2"],
            "area_m2": loop["area_m2"],
        })
    area = None
    area_status = "unknown"
    stop_reason = None
    if triangle_budget < len(triangles_m):
        stop_reason = "triangle_budget_reached"
    elif not plane_coverage_complete:
        stop_reason = "incomplete_source_surface_coverage"
    elif closed_mesh is not True:
        stop_reason = "closed_mesh_status_unknown" if closed_mesh is None else "open_mesh_section"
    elif volume_classifiable is False:
        stop_reason = "unknown_volume"
    elif coplanar_face_ids:
        stop_reason = "plane_coplanar_with_surface"
    elif open_components:
        stop_reason = "open_or_branched_section"
    elif loop_records:
        crossing_contours = any(
            _loop_self_intersects(loop["points_2d_m"], tolerance_m)
            for loop in loop_records
        )
        for first_index, first in enumerate(loop_records):
            if crossing_contours:
                break
            first_points = first["points_2d_m"]
            for second in loop_records[first_index + 1:]:
                second_points = second["points_2d_m"]
                for first_edge in range(len(first_points)):
                    for second_edge in range(len(second_points)):
                        if _segments_intersect(
                            first_points[first_edge],
                            first_points[(first_edge + 1) % len(first_points)],
                            second_points[second_edge],
                            second_points[(second_edge + 1) % len(second_points)],
                            tolerance_m,
                        ):
                            crossing_contours = True
                            break
                    if crossing_contours:
                        break
                if crossing_contours:
                    break
            if crossing_contours:
                break

        if crossing_contours:
            stop_reason = "intersecting_or_touching_contours"
        else:
            for index, loop in enumerate(loop_records):
                point = loop["points_2d_m"][0]
                depth = 0
                for other_index, other in enumerate(loop_records):
                    if other_index == index:
                        continue
                    location = _point_polygon_location(point, other["points_2d_m"], tolerance_m)
                    if location == 0:
                        crossing_contours = True
                        break
                    depth += location == 1
                if crossing_contours:
                    break
                loop["nesting_depth"] = depth
            if crossing_contours:
                stop_reason = "ambiguous_contour_nesting"
            else:
                area = max(0.0, math.fsum(loop["area_m2"] if loop["nesting_depth"] % 2 == 0
                                          else -loop["area_m2"] for loop in loop_records))
                area_status = "determined"
                stop_reason = "closed_source_contours"
                contours = [
                    {
                        "contour_id": index,
                        "closed": True,
                        "nesting_depth": loop["nesting_depth"],
                        "points_m": loop["points_m"],
                        "signed_area_m2": loop["signed_area_m2"],
                        "area_m2": loop["area_m2"],
                    }
                    for index, loop in enumerate(loop_records)
                ]
    elif not segments_by_key and not coplanar_face_ids:
        area = 0.0
        area_status = "determined"
        stop_reason = "empty_or_point_tangent_section"
    else:
        stop_reason = "section_topology_unresolved"

    if stop_reason is None:
        stop_reason = "section_topology_unresolved"

    if area_status == "determined" and volume_classifiable is None:
        from ..topology.solid_topology import SolidTopology

        if not SolidTopology.from_triangles(tested_triangles).volume_classifiable:
            area = None
            area_status = "unknown"
            stop_reason = "unknown_volume"

    return _section_result(
        plane_point_m=plane_point,
        plane_normal=normal,
        coordinate_space=coordinate_space,
        tolerance_m=tolerance_m,
        source_complete=effective_source_complete,
        closed_mesh=closed_mesh,
        triangles_count=len(triangles_m),
        triangles_tested=tested_count,
        intersected_face_ids=intersected_face_ids,
        segments=segment_results,
        contours=contours,
        touch_points=[
            list(point_records[key]["point_m"])
            for key in sorted(touch_point_keys)
            if key not in adjacency
        ],
        coplanar_face_ids=coplanar_face_ids,
        area=area,
        area_status=area_status,
        stop_reason=stop_reason,
    )
