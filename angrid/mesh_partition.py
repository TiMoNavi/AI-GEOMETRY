"""Split a closed oriented triangle mesh by a plane, with matching caps on both sides."""

from collections import defaultdict
from fractions import Fraction
import math

import numpy as np
from shapely import constrained_delaunay_triangles
from shapely.errors import ShapelyError, UnsupportedGEOSVersionError
from shapely.geometry import Polygon
import trimesh

from .solid_topology import SolidTopology
from .world import WorldError, finite_number


def _vector(value, name):
    vector = np.asarray(value)
    if vector.shape != (3,) or vector.dtype.kind not in "fiu" or not np.isfinite(vector).all():
        raise WorldError(f"{name} must have three finite coordinates")
    return vector.astype(float)


def _signed_distances(vertices, anchor, raw_normal):
    scale = float(np.max(np.abs(raw_normal)))
    if not scale:
        raise WorldError("plane_normal must be nonzero")
    unit = raw_normal / scale
    norm = math.hypot(*unit)
    unit /= norm
    origin = vertices[0]
    # The anchor can be anywhere on this plane. Evaluate its single offset
    # relative to the mesh without cancellation from distant tangential coordinates.
    offset = sum(Fraction(float(n)) * (Fraction(float(x)) - Fraction(float(a)))
                 for n, x, a in zip(raw_normal, origin, anchor))
    try:
        offset = float(offset / (Fraction(scale) * Fraction(norm)))
    except OverflowError as exc:
        raise WorldError("plane offset exceeds the supported coordinate range") from exc
    distances = (vertices - origin) @ unit + offset
    if not np.isfinite(distances).all():
        raise WorldError("plane distances exceed the supported coordinate range")
    return distances, unit


def _boundary(faces):
    """Extract unpaired directed edges and reject multiply covered edges."""
    faces = np.asarray(faces)
    edges = np.vstack((faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]))
    _, first, counts = np.unique(np.sort(edges, axis=1), axis=0, return_index=True, return_counts=True)
    if np.any(counts > 2):
        raise WorldError("clipped surface has nonmanifold edges")
    return {tuple(edge) for edge in edges[first[counts == 1]]}


def _rings(boundary):
    adjacent = defaultdict(set)
    for a, b in boundary:
        adjacent[a].add(b)
        adjacent[b].add(a)
    if not adjacent or any(len(nbrs) != 2 for nbrs in adjacent.values()):
        raise WorldError("the plane intersection must form simple closed contours")
    remaining = set(adjacent)
    rings = []
    while remaining:
        start = min(remaining)
        loop = [start]
        prev, current = start, min(adjacent[start])
        while current != start:
            remaining.remove(current)
            loop.append(current)
            prev, current = current, next(v for v in adjacent[current] if v != prev)
        remaining.remove(start)
        rings.append(loop)
    return rings


def _cap(vertices, normal, boundary):
    rings = _rings(boundary)
    origin = vertices[rings[0][0]]
    first = np.cross(normal, np.eye(3)[int(np.argmin(np.abs(normal)))])
    first /= math.hypot(*first)
    basis = np.stack((first, np.cross(normal, first))).T
    xy = {}
    polygons = []
    for ring in rings:
        coords = (vertices[ring] - origin) @ basis
        for key, coord in zip(ring, coords):
            pair = tuple(coord)
            if pair in xy:
                raise WorldError("cut contours touch or have indistinguishable projected vertices")
            xy[pair] = key
        polygon = Polygon(coords)
        if not polygon.is_valid or polygon.area <= 0:
            raise WorldError("cut contour is self-intersecting or degenerate")
        polygons.append(polygon)
    # Strictly disjoint boundaries nest by parity. Odd-depth contours cut holes
    # in their immediate parent; deeper even-depth islands form separate caps.
    parents = [None] * len(rings)
    depths = [0] * len(rings)
    for i, polygon in enumerate(polygons):
        containers = []
        for j, other in enumerate(polygons):
            if i == j:
                continue
            if i < j and polygon.boundary.intersects(other.boundary):
                raise WorldError("cut contours intersect or touch")
            if other.contains(polygon):
                containers.append(j)
        if containers:
            parents[i] = min(containers, key=lambda j: polygons[j].area)
        depths[i] = len(containers)

    faces = []
    areas = []
    for i, polygon in enumerate(polygons):
        if depths[i] % 2:
            continue
        holes = [p.exterior.coords for parent, p in zip(parents, polygons) if parent == i]
        domain = Polygon(polygon.exterior.coords, holes)
        triangulation = constrained_delaunay_triangles(domain)
        areas.append(domain.area)
        for tri in triangulation.geoms:
            coords = list(tri.exterior.coords)[:-1]
            if len(coords) != 3 or any(tuple(p) not in xy for p in coords):
                raise WorldError("cap triangulation changed contour vertices")
            ids = [xy[tuple(p)] for p in coords]
            if not tri.exterior.is_ccw:
                ids.reverse()
            faces.append(ids)
    if not faces or _boundary(faces) != {(b, a) for a, b in boundary}:
        raise WorldError("cap constraints do not reproduce every oriented seam edge")
    return np.asarray(faces), math.fsum(areas), len(rings)


def _volume(vertices, faces, origin):
    triangles = vertices[faces] - origin
    triple = np.einsum("ij,ij->i", triangles[:, 0], np.cross(triangles[:, 1], triangles[:, 2]))
    return math.fsum(triple) / 6


def partition_mesh(mesh, plane_point_m, plane_normal, *, tolerance_m=1e-9, candidate_face_ids=None):
    """Return (negative mesh, positive mesh, report) in the input coordinate frame.

    source_face_ids on each side refer to input face order, with None for new caps.
    A positive normal points out of the negative half. Coplanar face cuts and cuts
    with tangential or branched contours require a different plane or tolerance.
    A conservative set of plane candidates lets off-plane faces pass straight
    through to the output. If its coverage disagrees with the vertex signs,
    fall back to the full cut, preserving the same topology and provenance.
    """
    if not isinstance(mesh, trimesh.Trimesh) or not len(mesh.faces):
        raise WorldError("partition requires a nonempty indexed triangle mesh")
    if not finite_number(tolerance_m) or tolerance_m <= 0:
        raise WorldError("tolerance_m must be finite and positive")
    anchor = _vector(plane_point_m, "plane_point_m")
    raw_normal = _vector(plane_normal, "plane_normal")
    vertices = np.asarray(mesh.vertices, dtype=float)
    topology = SolidTopology.from_mesh(mesh)
    if not topology.volume_classifiable:
        raise WorldError(f"partition requires verified closed solid geometry: {topology.reason}")
    # A shell can consistently face in either direction. Orient material and
    # cavity boundaries from proven nesting, preserving input face numbering.
    faces = np.array(mesh.faces, copy=True)
    for shell in topology.shells:
        required = "inward" if shell.nesting_depth % 2 else "outward"
        if shell.orientation != required:
            faces[shell.face_ids] = faces[shell.face_ids, ::-1]
    distances, normal = _signed_distances(vertices, anchor, raw_normal)
    sides = np.sign(distances).astype(int)
    sides[np.abs(distances) <= tolerance_m] = 0
    if not (np.any(sides < 0) and np.any(sides > 0)):
        raise WorldError("plane must cross material on both sides")
    face_sides = sides[faces]
    if np.any(np.all(face_sides == 0, axis=1)):
        raise WorldError("partition plane is coplanar with an input face")
    skip_clipping = np.zeros(len(faces), dtype=bool)
    fallback = False
    if candidate_face_ids is not None:
        skip_clipping.fill(True)
        skip_clipping[candidate_face_ids] = False
        # Independently verify one-sidedness for faces the index excludes.
        # Comparisons on packed arrays are much cheaper than edge clipping.
        excluded = face_sides[skip_clipping]
        if np.any(excluded[:, 0] == 0) or np.any(excluded != excluded[:, :1]):
            skip_clipping.fill(False)
            fallback = True
    snapped = vertices.copy()
    on = sides == 0
    snapped[on] -= distances[on, None] * normal
    positions = list(snapped)
    intersections = {}

    def cut_vertex(a, b):
        edge = (min(a, b), max(a, b))
        if edge not in intersections:
            t = distances[a] / (distances[a] - distances[b])
            intersections[edge] = len(positions)
            positions.append(vertices[a] + t * (vertices[b] - vertices[a]))
        return intersections[edge]

    surfaces = {-1: [], 1: []}
    labels = {-1: [], 1: []}
    for face_id, face in enumerate(faces):
        if skip_clipping[face_id]:
            side = face_sides[face_id, 0]
            surfaces[side].append(face)
            labels[side].append(face_id)
            continue
        for sign in (-1, 1):
            polygon = []
            for k, a in enumerate(face):
                b = face[(k + 1) % 3]
                if sides[a] * sign >= 0:
                    polygon.append(a)
                if sides[a] * sides[b] < 0:
                    polygon.append(cut_vertex(a, b))
            for k in range(1, len(polygon) - 1):
                surfaces[sign].append((polygon[0], polygon[k], polygon[k + 1]))
                labels[sign].append(face_id)
    seam = _boundary(surfaces[-1])
    if seam != {(b, a) for a, b in _boundary(surfaces[1])}:
        raise WorldError("clipped sides have inconsistent seam edges")
    positions = np.asarray(positions)
    try:
        cap, expected_area, loops = _cap(positions, normal, seam)
    except (ShapelyError, UnsupportedGEOSVersionError) as exc:
        raise WorldError(f"could not triangulate the cut contours: {exc}") from exc
    a, b, c = positions[cap].transpose(1, 0, 2)
    area = 0.5 * math.fsum(np.linalg.norm(np.cross(b-a, c-a), axis=1))
    extent = float(np.max(np.ptp(vertices, axis=0)))
    if not math.isclose(area, expected_area, rel_tol=1e-9, abs_tol=tolerance_m ** 2):
        raise WorldError("triangulated cap area differs from the material section")
    source_volume = _volume(vertices, faces, vertices[0])
    results = []
    report = {"plane_point_m": anchor.tolist(), "plane_normal": normal.tolist(),
              "tolerance_m": tolerance_m, "loop_count": loops, "seam_edge_count": len(seam),
              "cap_area_m2": area, "source_volume_m3": source_volume,
              "source_triangle_count": len(faces),
              "candidate_triangle_count": len(faces) - int(np.count_nonzero(skip_clipping))}
    if fallback:
        report["fallback_reason"] = "excluded_faces_reached_plane"
    for name, sign in (("negative", -1), ("positive", 1)):
        cap_faces = cap if sign == -1 else cap[:, ::-1]
        ordered = np.vstack((surfaces[sign], cap_faces))
        used, inverse = np.unique(ordered.ravel(), return_inverse=True)
        result = trimesh.Trimesh(vertices=positions[used], faces=inverse.reshape(-1, 3), process=False)
        volume = _volume(positions, ordered, vertices[0])
        if not result.is_watertight or not result.is_winding_consistent or volume <= 0:
            raise WorldError(f"{name} cut result is not a consistently wound closed solid")
        report[f"{name}_volume_m3"] = volume
        report[name] = {"source_face_ids": labels[sign] + [None] * len(cap),
                        "cap_face_ids": list(range(len(labels[sign]), len(ordered)))}
        results.append(result)
    if not math.isclose(report["negative_volume_m3"] + report["positive_volume_m3"], source_volume,
                        rel_tol=1e-10, abs_tol=8 * tolerance_m * extent**2):
        raise WorldError("partition output volumes do not conserve input material")
    return results[0], results[1], report
