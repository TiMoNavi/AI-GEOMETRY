"""Budgeted point-to-source-surface distance over imported octrees."""

from fractions import Fraction

import numpy as np

from .adaptive import Frontier, IndexedAsset, classify_threshold, octree_parts
from .oriented_box import BoxFrame
from .source_mesh import load_source_part_mesh
from .voxel_assets import MAX_TRIANGLES, _cell_bounds, validate_voxel_asset
from .queries import MAX_CELLS, distance_interval, query_point
from .rotation import IDENTITY, inverse_axes, is_lattice_rotation, rotate_vector, valid_axes
from .solid_topology import SolidTopology, _winding
from .volume import part_volume_status
from .world import WorldError, finite_number


DEFAULT_TRIANGLE_BUDGET = MAX_TRIANGLES


def _vector(value, name):
    try:
        return query_point(value)
    except WorldError as exc:
        raise WorldError(f"{name} must contain three finite coordinates in metres") from exc


def _subtract(left, right):
    return tuple(a - b for a, b in zip(left, right))


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right))


def _closest_triangle(point, vertices):
    # Exact arithmetic on the reconstructed mesh coordinates makes an inclusive
    # threshold reproducible, even when its nearest point lies on a shared edge.
    a, b, c = [tuple(map(Fraction, vertex)) for vertex in vertices]
    ab, ac, ap = _subtract(b, a), _subtract(c, a), _subtract(point, a)
    aa, bb, cross = _dot(ab, ab), _dot(ac, ac), _dot(ab, ac)
    determinant = aa * bb - cross ** 2
    if determinant > 0:
        u = (_dot(ap, ab) * bb - _dot(ap, ac) * cross) / determinant
        v = (_dot(ap, ac) * aa - _dot(ap, ab) * cross) / determinant
        if u >= 0 and v >= 0 and u + v <= 1:
            closest = tuple(x + u * y + v * z for x, y, z in zip(a, ab, ac))
            offset = _subtract(point, closest)
            return _dot(offset, offset), closest

    candidates = []
    for first, second in ((a, b), (b, c), (c, a)):
        edge = _subtract(second, first)
        length_sq = _dot(edge, edge)
        t = max(0, min(1, _dot(_subtract(point, first), edge) / length_sq)) if length_sq else 0
        closest = tuple(x + t * y for x, y in zip(first, edge))
        offset = _subtract(point, closest)
        candidates.append((_dot(offset, offset), closest))
    return min(candidates)


def _coverage(part, count):
    evidence = part.get("surface_evidence") or {}
    if not count:
        return "candidate_refs_unavailable" if evidence else "unavailable_legacy"
    if evidence.get("candidate_coverage") != "conservative":
        return "unverified_candidate_subset"
    return "conservative_complete" if count == part["triangle_count"] else "conservative_incomplete"


def _cell_lower_squared(point, tree, depth, morton, frame):
    lower, upper = _cell_bounds(tree, depth, morton)
    if frame is not None:
        lower, upper = frame.bounds(lower, upper)
    return sum(max(Fraction(lo) - p, p - Fraction(hi), 0) ** 2
               for p, lo, hi in zip(point, lower, upper))


def _classify_volume(result, part, mesh, local_point, remaining):
    geometry = part.get("native_geometry")
    if geometry is not None:
        bounds = geometry["bounds_m"]
        inside = all(lo < x < hi for x, lo, hi in zip(local_point, bounds["min"], bounds["max"]))
        hole = geometry.get("hole_bounds_m")
        if hole is not None and all(hole["min"][i] < local_point[i] < hole["max"][i] for i in (0, 1)):
            inside = False
        distance = result["unsigned_distance_m"]
        result.update(point_classification="inside" if inside else "outside",
                      signed_distance_m=-distance if inside else distance,
                      volume_classification_basis="native_analytic_solid", stop_reason="native_analytic_solid")
        return
    topology = part.get("solid_topology") or {}
    if not part["closed_mesh"]:
        result.update(point_classification="unknown", stop_reason="open_mesh_surface_only")
        return
    if topology and part_volume_status(part) != "solid_for_closed_meshes":
        result.update(point_classification="undetermined", stop_reason=topology.get("reason") or "unknown_volume")
        return
    bounds = part["bounds_m"]
    if topology.get("volume_classifiable") and any(
        p < lo or p > hi for p, lo, hi in zip(local_point, bounds["min"], bounds["max"])
    ):
        state = "empty"
    elif part["triangle_count"] > remaining:
        result["stop_reason"] = "volume_triangle_budget_reached"
        return
    else:
        point = np.asarray(local_point, dtype=float)
        result["volume_classification_triangles"] = part["triangle_count"]
        if topology.get("volume_classifiable") and topology.get("shell_count"):
            # For verified, mutually separated shells, signed winding mod 2
            # equals containment parity for every choice of shell orientations.
            winding = _winding(mesh.triangles, point, shell_count=topology["shell_count"])
            state = "unknown" if winding is None else "solid" if winding % 2 else "empty"
        else:
            # Old manifests lack the importer's shell certification.
            verified = SolidTopology.from_mesh(mesh)
            state = verified.classify_clear_point(point)
            if verified.reason:
                result["stop_reason"] = verified.reason
                return
    if state == "unknown":
        result["stop_reason"] = "closed_mesh_topology_ambiguous"
        return
    distance = result["unsigned_distance_m"]
    result.update(point_classification="inside" if state == "solid" else "outside",
                  signed_distance_m=-distance if state == "solid" else distance,
                  volume_classification_basis="nested_shell_topology", stop_reason="closed_mesh_shell_topology")


def query_point_to_part(asset, source_bytes, part_id, point_m, *,
                        translation_m=(0, 0, 0), rotation_axes=IDENTITY, triangle_budget=DEFAULT_TRIANGLE_BUDGET,
                        max_cells=MAX_CELLS, threshold_m=None, _suspend=None):
    """Search source surfaces in increasing cell-distance order. Thresholds are inclusive."""
    indexed = isinstance(asset, IndexedAsset)
    if not indexed:
        validate_voxel_asset(asset)
    if not isinstance(part_id, str) or not part_id:
        raise WorldError("part_id must be a non-empty string")
    if type(triangle_budget) is not int or not 1 <= triangle_budget <= MAX_TRIANGLES:
        raise WorldError(f"triangle_budget must be an integer from 1 to {MAX_TRIANGLES}")
    if type(max_cells) is not int or not 1 <= max_cells <= MAX_CELLS:
        raise WorldError(f"max_cells must be an integer from 1 to {MAX_CELLS}")
    if threshold_m is not None and (not finite_number(threshold_m) or threshold_m < 0):
        raise WorldError("threshold_m must be a finite non-negative distance")
    point = _vector(point_m, "point_m")
    translation = _vector(translation_m, "translation_m")
    if not valid_axes(rotation_axes):
        raise WorldError("rotation_axes must represent a proper rotation")
    frame = None
    if is_lattice_rotation(rotation_axes):
        local = rotate_vector(inverse_axes(rotation_axes), _subtract(point, translation))
        search_point = local
    else:
        frame = BoxFrame({"rotation_axes": rotation_axes, "translation_m": translation})
        local = frame.local_point(point)
        search_point = point
    part = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
    if part is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    if indexed:
        count = part["indexed_surface_face_count"]
    else:
        count = len({face for node in part["octree"]["nodes"] for face in node.get("surface_refs", ())})
    coverage = _coverage(part, count)
    complete = coverage == "conservative_complete"
    native = part.get("native_geometry") is not None
    initial = {
        "asset_ref": asset["asset_ref"], "part_id": part_id, "point_m": list(point_m),
        "translation_m": list(translation_m), "rotation_axes": list(rotation_axes),
        "geometry_basis": "native_analytic_surface" if native else "source_triangle_surface_candidates",
        "candidate_coverage_status": coverage, "complete_for_source_surface": complete,
        "candidate_triangle_count": count, "source_triangle_count": part["triangle_count"],
        "triangle_budget": triangle_budget, "max_cells": max_cells, "threshold_m": threshold_m,
        "visited_nodes": 0, "triangles_tested": 0, "volume_classification_triangles": 0,
        "source_mesh_decoded": False,
        "closed_mesh": part["closed_mesh"], "point_classification": "undetermined",
        "unsigned_distance_m": None, "signed_distance_m": None,
        "nearest_point_local_m": None, "nearest_point_world_m": None, "nearest_face_id": None,
        "distance_interval_m": [0, None], "distance_exact": False, "meets_threshold": None,
        "unresolved_count": 0, "next_region": None, "stop_reason": "incomplete_surface_candidate_coverage",
    }
    if not complete:
        return initial
    _, tree, read_node = next(octree_parts(asset, part_id))
    frontier = Frontier()
    frontier.push(_cell_lower_squared(search_point, tree, 0, 0, frame), (0, 0))
    threshold_sq = Fraction(threshold_m) ** 2 if threshold_m is not None else None
    tested = set()
    best = mesh = None
    node_allowance = face_allowance = visited = 0
    pending_leaf = None

    def search(max_cells, triangle_budget=None):
        nonlocal node_allowance, face_allowance, visited, pending_leaf, best, mesh
        node_allowance += max_cells
        face_allowance += triangle_budget or 0
        result = dict(initial, max_cells=node_allowance, triangle_budget=face_allowance)
        while frontier or pending_leaf is not None:
            lower = pending_leaf[0] if pending_leaf is not None else frontier.lower_bound
            if best is not None and (best[0] <= lower or len(tested) == count):
                break
            if threshold_sq is not None:
                decision = classify_threshold(lower, best[0] if best else None, threshold_sq)
                if decision is not None:
                    result["stop_reason"] = "threshold_decided"
                    break
            if pending_leaf is not None:
                lower, (depth, morton), node = pending_leaf
                pending_leaf = None
            else:
                if visited >= node_allowance:
                    result["stop_reason"] = "node_budget_reached"
                    break
                lower, (depth, morton) = frontier.pop()
                node = read_node(depth, morton)
                visited += 1
            if node is None:
                raise WorldError(f"missing indexed octree node in {part_id}")
            if "child_mask" in node:
                for octant in range(8):
                    if node["child_mask"] & (1 << octant):
                        child = (depth + 1, morton * 8 + octant)
                        bound = _cell_lower_squared(search_point, tree, *child, frame)
                        if best is None or bound < best[0]:
                            frontier.push(bound, child)
                continue

            remaining = face_allowance - len(tested)
            unseen = [face for face in node.get("surface_refs", ()) if face not in tested]
            if unseen and remaining and mesh is None:
                raw = b"" if native else source_bytes() if callable(source_bytes) else source_bytes
                mesh = load_source_part_mesh(raw, asset, part)
            for face in unseen[:remaining]:
                vertices = mesh.vertices[mesh.faces[face]]
                if frame is not None:
                    vertices = [frame.point(vertex) for vertex in vertices]
                squared, witness = _closest_triangle(search_point, vertices)
                candidate = (squared, face, witness)
                if best is None or candidate < best:
                    best = candidate
                tested.add(face)
                # One genuine surface point nearer than the requested minimum settles
                # the predicate, including when a coarse leaf references thousands of faces.
                if threshold_sq is not None and best[0] < threshold_sq:
                    frontier.push(lower, (depth, morton))
                    break
            if threshold_sq is not None and best is not None and best[0] < threshold_sq:
                break
            if len(unseen) > remaining:
                pending_leaf = (lower, (depth, morton), node)
                result["stop_reason"] = "triangle_budget_reached"
                break

        upper = best[0] if best else None
        lower = frontier.lower_bound if frontier else upper
        if pending_leaf is not None:
            lower = pending_leaf[0] if lower is None else min(lower, pending_leaf[0])
        if upper is not None:
            lower = upper if len(tested) == count else min(lower, upper)
        if lower is None:
            raise WorldError("certified surface index contains no reachable triangle references")
        exact = upper == lower
        interval = [distance_interval(lower)[0], distance_interval(upper)[1] if best else None]
        result.update(visited_nodes=visited, triangles_tested=len(tested), source_mesh_decoded=mesh is not None and not native,
                      distance_interval_m=interval, distance_exact=exact)
        if threshold_sq is not None:
            result["meets_threshold"] = classify_threshold(lower, upper, threshold_sq)
        if not exact and (threshold_sq is None or result["meets_threshold"] is None):
            depth, morton = pending_leaf[1] if pending_leaf is not None else frontier.peek()[1]
            result.update(unresolved_count=len(frontier) + int(pending_leaf is not None),
                          next_region={"depth": depth, "morton": morton})
        if best:
            _, face, nearest = best
            if frame is None:
                witness_world = [float(x + offset) for x, offset in zip(rotate_vector(rotation_axes, nearest), translation)]
            else:
                witness_world = list(map(float, nearest))
                nearest = frame.local_point(nearest)
            if exact:
                result.update(nearest_face_id=face, nearest_point_local_m=list(map(float, nearest)),
                              nearest_point_world_m=witness_world)
            else:
                result.update(witness_face_id=face, witness_point_world_m=witness_world)
        if exact:
            result["unsigned_distance_m"] = interval[1]
            result["stop_reason"] = "nearest_native_surface" if native else "nearest_source_triangle"
        if threshold_sq is not None:
            if result["meets_threshold"] is not None:
                result["stop_reason"] = "threshold_decided"
        elif exact:
            # Preserve the source query's historical tolerance for classifying points
            # on a floating-point mesh, independently of exact threshold comparisons.
            bounds = part["bounds_m"]
            scale = max(1, *(abs(float(v)) for v in (*local, *bounds["min"], *bounds["max"])))
            tolerance = 0.0 if native else 128 * np.finfo(float).eps * scale
            result.update(surface_tolerance_m=tolerance, volume_classification_basis="unknown")
            if upper <= Fraction(tolerance) ** 2:
                result.update(point_classification="surface", signed_distance_m=0.0)
                if native:
                    result["volume_classification_basis"] = "native_analytic_solid"
            else:
                _classify_volume(result, part, mesh, local, face_allowance - len(tested))
        if _suspend is not None and result["stop_reason"] in (
                "node_budget_reached", "triangle_budget_reached", "volume_triangle_budget_reached"):
            _suspend(search)
        return result

    return search(max_cells, triangle_budget)
