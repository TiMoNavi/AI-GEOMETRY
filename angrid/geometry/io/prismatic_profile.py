"""Recover straight extrusions from closed mesh caps and their connecting triangles."""

from collections import Counter
from fractions import Fraction
import math

import numpy as np
from scipy.spatial import cKDTree

from ...core.errors import WorldError
from ...core.validation import finite_number


def _boundary_edges(faces):
    edges = np.sort(faces[:, [[0, 1], [1, 2], [2, 0]]].reshape(-1, 2), axis=1)
    edges, counts = np.unique(edges, axis=0, return_counts=True)
    return edges[counts == 1]


def _rings(edges):
    neighbours = {}
    for a, b in edges:
        neighbours.setdefault(a, []).append(b)
        neighbours.setdefault(b, []).append(a)
    if any(len(other) != 2 for other in neighbours.values()):
        return None
    remaining = set(neighbours)
    rings = []
    while remaining:
        start = current = min(remaining)
        previous = None
        ring = []
        while current in remaining:
            ring.append(current)
            remaining.remove(current)
            first, second = neighbours[current]
            previous, current = current, (second if first == previous else first)
        if current != start or len(ring) < 3:
            return None
        rings.append(ring)
    return rings


def _profile_along(mesh, direction, tolerance):
    vertices, faces = np.asarray(mesh.vertices), np.asarray(mesh.faces)
    heights = (vertices - vertices[0]) @ direction
    low, high = heights.min(), heights.max()
    thickness = high - low
    if thickness <= 4 * tolerance:
        return None
    lower, upper = heights <= low + tolerance, heights >= high - tolerance
    if not np.all(lower | upper):
        return None
    lower_faces, upper_faces = lower[faces].all(axis=1), upper[faces].all(axis=1)
    if not lower_faces.any() or not upper_faces.any():
        return None
    low_edges = _boundary_edges(faces[lower_faces])
    high_edges = _boundary_edges(faces[upper_faces])
    # Keep the index compact. Other parts retain their regular tree.
    if not 3 <= len(low_edges) <= 512 or len(high_edges) != len(low_edges):
        return None
    low_ids, high_ids = np.unique(low_edges), np.unique(high_edges)
    distances, matches = cKDTree(vertices[low_ids]).query(vertices[high_ids] - thickness * direction)
    if (distances.max() > tolerance or len(high_ids) != len(low_ids)
            or len(np.unique(matches)) != len(low_ids)):
        return None
    to_low = np.full(len(vertices), -1, dtype=np.int64)
    to_low[low_ids], to_low[high_ids] = low_ids, low_ids[matches]
    edge_keys = set(map(tuple, low_edges))
    if set(map(tuple, np.sort(to_low[high_edges], axis=1))) != edge_keys:
        return None
    side_ids = np.flatnonzero(~(lower_faces | upper_faces))
    if len(side_ids) != 2 * len(edge_keys):
        return None
    strips = Counter(tuple(sorted(set(triangle))) for triangle in to_low[faces[side_ids]])
    if set(strips) != edge_keys or any(count != 2 for count in strips.values()):
        return None
    loops = _rings(low_edges)
    if not loops:
        return None
    # The outer ring has the largest projected area. Publish it first and keep
    # opposite winding for holes when looking along the extrusion direction.
    areas = []
    for ring in loops:
        points = vertices[ring] - vertices[ring[0]]
        areas.append(float(np.sum(np.cross(points, np.roll(points, -1, axis=0)) @ direction)))
    order = sorted(range(len(loops)), key=lambda i: abs(areas[i]), reverse=True)
    outlines = []
    for rank, i in enumerate(order):
        if areas[i] == 0:
            return None
        ring = loops[i] if (areas[i] > 0) == (rank == 0) else loops[i][::-1]
        outlines.append(vertices[ring].tolist())
    anchors = [vertices[low_ids[0]], vertices[high_ids[0]]]
    # The query uses this slab only to exclude cap faces. Keep a numerical margin
    # around the dot products so residual tilt and rebase roundoff are enclosed.
    deviations = [np.max(np.abs((vertices[mask] - anchor) @ direction))
                  for mask, anchor in zip((lower, upper), anchors)]
    padding = 64 * np.finfo(float).eps * max(1., np.max(np.abs(vertices)))
    return {"coordinate_space": "asset_local", "axis": direction.tolist(), "thickness_m": float(thickness),
            "base_rings_m": outlines, "side_face_ids": side_ids.tolist(),
            "cap_anchors_m": [a.tolist() for a in anchors], "cap_slab_error_m": float(max(deviations) + padding),
            "max_rail_error_m": float(distances.max())}


def build_prismatic_profile(mesh, topology):
    """Certify two congruent cap boundaries with one two-triangle strip per edge."""
    if not topology.get("volume_classifiable") or topology.get("shell_count") != 1:
        return None
    vertices, faces = np.asarray(mesh.vertices), np.asarray(mesh.faces)
    # Any vertex of this mesh lies on a cap. Its incident faces supply cap-normal
    # candidates at any orientation. Try the thinnest extrusion first on boxes.
    incident = np.flatnonzero((faces == faces[0, 0]).any(axis=1))
    normals = mesh.face_normals
    directions = []
    for face in incident:
        axis = normals[face].copy()
        if axis[np.argmax(np.abs(axis))] < 0:
            axis *= -1
        if any(np.allclose(axis, seen, rtol=0, atol=1e-8) for seen in directions):
            continue
        directions.append(axis)
        if len(directions) == 8:
            break
    centered = vertices - vertices[0]
    span = float(np.max(np.ptp(vertices, axis=0)))
    tolerance = max(64 * math.ulp(max(1., float(np.abs(vertices).max()))), 1e-7 * span)
    for axis in sorted(directions, key=lambda axis: np.ptp(centered @ axis)):
        profile = _profile_along(mesh, axis, tolerance)
        if profile is not None:
            return profile
    return None


def profile_summary(profile):
    return {key: profile[key] for key in ("axis", "thickness_m", "cap_slab_error_m", "max_rail_error_m")} | {
        "coordinate_space": "asset_local", "ring_count": len(profile["base_rings_m"])}


def profile_section_candidates(profile, normal, offset, guard, bounds):
    """Exclude the two complete caps only when the measured plane misses both slabs."""
    axis = tuple(map(Fraction, profile["axis"]))
    k = max(range(3), key=lambda i: abs(axis[i]))
    ratio = normal[k] / axis[k]
    # Decompose the query normal into an axial term and a residual. The latter
    # is bounded over the full part extents, including tilted planes and holes.
    reach = abs(ratio) * Fraction(profile["cap_slab_error_m"]) + guard
    for n, a, low, high in zip(normal, axis, bounds["min"], bounds["max"]):
        reach += abs(n - ratio * a) * (Fraction(high) - Fraction(low))
    signs = []
    for anchor in profile["cap_anchors_m"]:
        distance = offset + sum(n * Fraction(p) for n, p in zip(normal, anchor))
        if abs(distance) <= reach:
            return None
        signs.append(distance > 0)
    return profile["side_face_ids"] if signs[0] != signs[1] else []


def validate_prismatic_profile(profile, face_count):
    def xyz(value):
        return isinstance(value, list) and len(value) == 3 and all(map(finite_number, value))

    if not isinstance(profile, dict):
        raise WorldError("malformed prismatic profile")
    rings, anchors, sides = (profile.get(key) for key in ("base_rings_m", "cap_anchors_m", "side_face_ids"))
    if (profile.get("coordinate_space") != "asset_local" or not xyz(profile.get("axis"))
            or not math.isclose(math.hypot(*profile["axis"]), 1., abs_tol=1e-10)
            or not all(finite_number(profile.get(k)) and profile[k] >= 0
                       for k in ("thickness_m", "cap_slab_error_m", "max_rail_error_m"))
            or profile["thickness_m"] <= 0 or not isinstance(anchors, list) or len(anchors) != 2
            or not all(map(xyz, anchors)) or not isinstance(rings, list) or not rings
            or not all(isinstance(r, list) and len(r) >= 3 and all(map(xyz, r)) for r in rings)
            or sum(map(len, rings)) > 512 or type(face_count) is not int
            or not isinstance(sides, list) or len(sides) != 2 * sum(map(len, rings))
            or any(type(i) is not int or not 0 <= i < face_count for i in sides)
            or sides != sorted(set(sides))):
        raise WorldError("malformed prismatic profile")
