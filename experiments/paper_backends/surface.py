"""Opt-in, asset-local signed-distance and Hermite reconstruction experiments."""

from collections import defaultdict
from fractions import Fraction
from itertools import product
from math import floor, isfinite, nextafter

import numpy as np

from angrid.geometry.queries.queries import distance_interval
from angrid.geometry.spatial.primitives import _along, _closest_triangle, _cross, _dot, _edges, _pierce, _subtract
from angrid.geometry.topology.solid_topology import SolidTopology


def _rational_point(point):
    return tuple(Fraction(x) for x in point)


def _outward(x, direction):
    value = float(x)
    if (Fraction(value) - x) * direction < 0:
        value = nextafter(value, float("inf") * direction)
    return value


def build_distance_field(triangles, *, resolution=6):
    """Build a padded cubic vertex grid for one certified closed source part."""
    source = np.asarray(triangles, dtype=float)
    if (source.ndim != 3 or source.shape[1:] != (3, 3) or not len(source)
            or not np.isfinite(source).all()):
        raise ValueError("expected nonempty finite source triangles in asset-local metres")
    if type(resolution) is not int or not 3 <= resolution <= 32:
        raise ValueError("field resolution must be an integer between 3 and 32")
    if (resolution + 1) ** 3 * len(source) > 200_000:
        raise ValueError("dense field exceeds the 200,000 grid-vertex/triangle work budget")
    topology = SolidTopology.from_triangles(source)
    if not topology.volume_classifiable:
        raise ValueError(f"signed field requires a certified closed solid ({topology.reason})")
    return DistanceField(source, resolution)


class DistanceField:
    def __init__(self, source, resolution):
        self.triangles = [tuple(map(_rational_point, tri)) for tri in source]
        self.normals = [_cross(_subtract(b, a), _subtract(c, a)) for a, b, c in self.triangles]
        self.lo = _rational_point(source.min(axis=(0, 1)))
        self.hi = _rational_point(source.max(axis=(0, 1)))
        self.resolution = resolution
        self.pitch = max(_subtract(self.hi, self.lo)) / (resolution - Fraction(8, 5))
        self.origin = tuple(lo - self.pitch * pad for lo, pad in
                            zip(self.lo, (Fraction(71, 100), Fraction(73, 100), Fraction(79, 100))))
        shape = (resolution + 1,) * 3
        self.intervals = np.empty((*shape, 2), dtype=float)
        self.signs = np.empty(shape, dtype=np.int8)
        for key in np.ndindex(shape):
            point = self._vertex(key)
            sign, squared, _ = self._nearest_signed(point)
            self.signs[key] = sign
            self.intervals[key] = self._interval(sign, squared)

    def _vertex(self, key):
        return tuple(o + self.pitch * int(i) for o, i in zip(self.origin, key))

    def _nearest_signed(self, point):
        squared, face = min((_closest_triangle(point, tri)[0], i) for i, tri in enumerate(self.triangles))
        if squared == 0:
            return 0, squared, face
        if any(p < lo or p > hi for p, lo, hi in zip(point, self.lo, self.hi)):
            return 1, squared, face
        # A ray striking an edge or lying in a face plane has ambiguous parity.
        # Retry another direction; all intersection and incidence tests are exact.
        for k in range(1, 33):
            direction = (1, k, k * k)
            crossings = 0
            for tri, normal in zip(self.triangles, self.normals):
                offset = _dot(normal, _subtract(tri[0], point))
                denominator = _dot(normal, direction)
                if not denominator:
                    if not offset:
                        break
                    continue
                t = offset / denominator
                if t <= 0:
                    continue
                hit = _along(point, direction, t)
                sides = [_dot(normal, _cross(_subtract(b, a), _subtract(hit, a))) for a, b in _edges(tri)]
                if min(sides) < 0:
                    continue
                if min(sides) == 0:
                    break
                crossings += 1
            else:
                return (-1 if crossings % 2 else 1), squared, face
        raise ValueError("source sign unresolved after 32 exact ray directions")

    @staticmethod
    def _interval(sign, squared):
        low, high = distance_interval(squared)
        return (-high, -low) if sign < 0 else (low, high)

    def query(self, points, threshold_m):
        """Test signed exterior distance >= threshold_m for each supplied point."""
        xyz = np.asarray(points, dtype=float)
        if xyz.ndim != 2 or xyz.shape[1:] != (3,) or not np.isfinite(xyz).all() or len(xyz) > 8192:
            raise ValueError("query requires at most 8192 finite three-dimensional points")
        if not isfinite(threshold_m):
            raise ValueError("threshold_m must be finite")
        threshold = Fraction(threshold_m)
        results = []
        for query in xyz:
            point = _rational_point(query)
            location = [(x - o) / self.pitch for x, o in zip(point, self.origin)]
            if all(0 <= x <= self.resolution for x in location):
                cell = [min(floor(x), self.resolution - 1) for x in location]
                bounds = []
                for corner in product((0, 1), repeat=3):
                    key = tuple(i + j for i, j in zip(cell, corner))
                    delta = _subtract(point, self._vertex(key))
                    radius = Fraction(distance_interval(_dot(delta, delta))[1])
                    lo, hi = map(Fraction, self.intervals[key])
                    bounds.append((lo - radius, hi + radius))
                lower = max(lo for lo, _ in bounds)
                upper = min(hi for _, hi in bounds)
                if lower >= threshold or upper < threshold:
                    results.append({"method": "corner_bounds", "meets_threshold": lower >= threshold,
                                    "interval_m": [_outward(lower, -1), _outward(upper, 1)]})
                    continue
            sign, squared, face = self._nearest_signed(point)
            if sign < 0:
                meets = threshold <= 0 and squared <= threshold ** 2
            else:
                meets = threshold <= 0 or squared >= threshold ** 2
            results.append({"method": "source_triangles", "meets_threshold": meets, "face_id": face,
                            "interval_m": list(self._interval(sign, squared))})
        fallbacks = sum(row["method"] == "source_triangles" for row in results)
        return {"results": results, "exact_fallbacks": fallbacks, "corner_decisions": len(results) - fallbacks,
                "threshold_m": threshold_m, "grid_vertices": self.signs.size, "coordinate_space": "asset_local"}

    def dual_contour(self):
        """Fit one bounded QEF vertex per active grid cell using source edge hits."""
        if (self.signs == 0).any():
            raise ValueError("grid vertex lies on the source; change the reconstruction resolution")
        cells = defaultdict(list)
        rings, hits = [], []
        for axis in range(3):
            crossings = np.argwhere(np.diff(self.signs, axis=axis) != 0)
            u, v = (axis + 1) % 3, (axis + 2) % 3
            for key in crossings:
                start_key = tuple(map(int, key))
                start = self._vertex(start_key)
                end = list(start)
                end[axis] += self.pitch
                intersections = defaultdict(list)
                for face, tri in enumerate(self.triangles):
                    hit = _pierce(start, end, tri)
                    if hit is not None:
                        intersections[hit].append(face)
                if len(intersections) != 1:
                    raise ValueError("grid edge has unresolved source crossings; refine the reconstruction grid")
                point, faces = next(iter(intersections.items()))
                ring = []
                for du, dv in ((-1, -1), (0, -1), (0, 0), (-1, 0)):
                    cell = list(start_key)
                    cell[u] += du
                    cell[v] += dv
                    if not all(0 <= i < self.resolution for i in cell):
                        raise ValueError("source touches the reconstruction grid boundary")
                    ring.append(tuple(cell))
                    cells[tuple(cell)].append(len(hits))
                rings.append(ring if self.signs[start_key] < 0 else ring[::-1])
                hits.append({"grid_edge": [*start_key, axis], "point_m": list(map(float, point)), "face_ids": faces})

        indices, vertices, triangles = {}, [], []
        fallback_count = 0
        normals = np.array(self.normals, dtype=float)
        normals /= np.linalg.norm(normals, axis=1)[:, None]
        for key, witnesses in cells.items():
            points = [hits[i]["point_m"] for i in witnesses for _ in hits[i]["face_ids"]]
            planes = normals[[f for i in witnesses for f in hits[i]["face_ids"]]]
            center = np.mean(points, axis=0)
            offset = np.linalg.lstsq(planes, np.sum(planes * (points - center), axis=1), rcond=1e-10)[0]
            vertex = center + offset
            low = np.array(self._vertex(key), dtype=float)
            high = np.array(self._vertex(tuple(i + 1 for i in key)), dtype=float)
            if np.any(vertex < low) or np.any(vertex > high):
                vertex = center
                fallback_count += 1
            indices[key] = len(vertices)
            vertices.append(vertex.tolist())
        for ring in rings:
            a, b, c, d = [indices[key] for key in ring]
            triangles.extend(([a, b, c], [a, c, d]))
        return {"vertices_m": vertices, "faces": triangles, "source_edge_hits": hits,
                "qef_fallbacks": fallback_count, "resolution": self.resolution,
                "topology_certified": False, "grid_pitch_m": float(self.pitch),
                "geometry_basis": "approximate_dual_contour", "coordinate_space": "asset_local"}
