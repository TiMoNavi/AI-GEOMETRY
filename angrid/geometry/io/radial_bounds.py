"""Certified concentric material bounds for a sufficiently round closed mesh."""

from fractions import Fraction
from itertools import chain

import numpy as np

from ..queries.queries import distance_interval


MIN_RADIUS_RATIO = .875


def _integer_offsets(vertices, center):
    """Represent each original binary64 coordinate and the emitted center on one lattice."""
    scale = max(float(value).as_integer_ratio()[1] for value in chain(vertices.flat, center))

    def scaled(value):
        numerator, denominator = float(value).as_integer_ratio()
        return numerator * (scale // denominator)

    origin = list(map(scaled, center))
    offsets = [tuple(scaled(value) - shift for value, shift in zip(point, origin)) for point in vertices]
    return offsets, scale


def build_radial_bounds(mesh, topology_summary, pitch):
    """Return inward/outward rounded radii around an asset-local point, or omit this optimization."""
    if not topology_summary.get("volume_classifiable") or topology_summary.get("shell_count") != 1:
        return None
    shell = topology_summary["shells"][0]
    if not shell["closed"] or shell["orientation"] not in ("outward", "inward"):
        return None
    low, high = mesh.bounds
    extents = high - low
    # Skip subcell geometry and shells too elongated to admit a useful thin band.
    if extents.max() < 2 * pitch or extents.min() < MIN_RADIUS_RATIO * extents.max():
        return None
    center = low * .5 + high * .5
    vertices = np.asarray(mesh.vertices)
    vertex_radii = np.linalg.norm(vertices - center, axis=1)
    if vertex_radii.min() < MIN_RADIUS_RATIO * vertex_radii.max():
        return None
    direction = 1 if shell["orientation"] == "outward" else -1
    # Sample geometric face planes before paying for the exact all-face check.
    sampled = vertices[mesh.faces[::max(1, len(mesh.faces) // 32)]] - center
    a, b, c = sampled.transpose(1, 0, 2)
    normals = np.cross(b - a, c - a)
    offsets = direction * np.einsum("ij,ij->i", normals, a)
    if np.any(offsets < MIN_RADIUS_RATIO * vertex_radii.max() * np.linalg.norm(normals, axis=1)):
        return None

    points, scale = _integer_offsets(vertices, center)
    outer_sq = max(x * x + y * y + z * z for x, y, z in points)
    numerator, denominator = outer_sq, 1
    for i, j, k in mesh.faces:
        a, b, c = points[i], points[j], points[k]
        ux, uy, uz = (value - start for value, start in zip(b, a))
        vx, vy, vz = (value - start for value, start in zip(c, a))
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        offset = direction * (nx * a[0] + ny * a[1] + nz * a[2])
        # The kernel of a simple closed polyhedron is the intersection of its inward
        # face halfspaces. A strict positive offset at every face certifies the center.
        if offset <= 0:
            return None
        length_sq = nx * nx + ny * ny + nz * nz
        if offset * offset * denominator < numerator * length_sq:
            numerator, denominator = offset * offset, length_sq
    # Bounding every vertex bounds every triangle by convexity of the outer ball.
    # The minimum supporting-plane distance bounds a ball in all inward halfspaces.
    inner = distance_interval(Fraction(numerator, denominator * scale * scale))[0]
    outer = distance_interval(Fraction(outer_sq, scale * scale))[1]
    if inner <= 0 or inner < MIN_RADIUS_RATIO * outer:
        return None
    return {"center_m": center.tolist(), "inner_radius_m": inner, "outer_radius_m": outer}
