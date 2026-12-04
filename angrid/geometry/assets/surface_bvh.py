"""A part-local bounding volume hierarchy over immutable indexed source triangles."""

from array import array
from functools import lru_cache
from math import frexp

from ...core.errors import SurfaceIndexUnavailable
from ..spatial.oriented_box import BoxFrame
from .source_surfaces import _Region


SAH_MAX_FACES = 256
_BIN_COUNT = 16


def _half_area(low, high):
    x, y, z = (high - low).T
    return x * y + y * z + z * x


def _binned_partition(face_ids, axis_centers, origin, span, low, high):
    import numpy as np

    # The first and last bins are occupied; every candidate has two nonempty sides.
    with np.errstate(under="ignore"):
        bins = np.minimum(_BIN_COUNT - 1, ((axis_centers - origin) / span * _BIN_COUNT).astype(int))
    counts = np.bincount(bins, minlength=_BIN_COUNT)
    lower = np.full((_BIN_COUNT, 3), np.inf)
    upper = np.full((_BIN_COUNT, 3), -np.inf)
    np.minimum.at(lower, bins, low[face_ids])
    np.maximum.at(upper, bins, high[face_ids])

    # Rescale by the same power of two on all axes to keep area scores finite.
    # Only scores use these scaled bounds. Stored source extrema stay unchanged.
    occupied = np.flatnonzero(counts)
    lower, upper = lower[occupied], upper[occupied]
    scale = -frexp(max(abs(lower.min()), abs(upper.max())))[1]
    with np.errstate(under="ignore"):
        lower = np.ldexp(lower, scale)
        upper = np.ldexp(upper, scale)
        left_area = _half_area(np.minimum.accumulate(lower)[:-1], np.maximum.accumulate(upper)[:-1])
        right_area = _half_area(np.minimum.accumulate(lower[::-1])[-2::-1],
                                np.maximum.accumulate(upper[::-1])[-2::-1])
        left_count = counts[occupied].cumsum()[:-1]
        cost = left_area * left_count + right_area * (len(face_ids) - left_count)
    left = bins <= occupied[cost.argmin()]
    return face_ids[left], face_ids[~left]


class SurfaceBVH:
    """Store local extrema and source face IDs. Pose and witness reads are per query."""

    def __init__(self, triangles, *, split_strategy="auto"):
        import numpy as np

        triangles = np.asarray(triangles, dtype=np.float64)
        if (triangles.ndim != 3 or triangles.shape[1:] != (3, 3)
                or not len(triangles) or not np.isfinite(triangles).all()):
            raise SurfaceIndexUnavailable("surface BVH requires finite, indexed triangles")
        if split_strategy not in ("auto", "sah", "median"):
            raise ValueError("split_strategy must be auto, sah or median")
        if split_strategy == "auto":
            split_strategy = "sah" if len(triangles) <= SAH_MAX_FACES else "median"
        self.split_strategy = split_strategy
        low = triangles.min(axis=1)
        high = triangles.max(axis=1)
        # Half-scale the box centers so their span also fits in binary64.
        # These values choose the split only. Bounds always use the source extrema.
        with np.errstate(under="ignore"):
            centers = low * 0.25 + high * 0.25
        self._bounds = array("d")
        self._links = array("i")
        self._faces = array("I")
        self._build(np.arange(len(triangles)), low, high, centers)

    def _build(self, face_ids, low, high, centers, sah_levels=None):
        node_id = len(self._links) // 2
        self._links.extend((0, 0))
        self._bounds.extend(low[face_ids].min(axis=0))
        self._bounds.extend(high[face_ids].max(axis=0))

        if len(face_ids) <= 4:
            # A negative first link identifies a leaf and encodes its offset.
            first, second = ~len(self._faces), len(face_ids)
            self._faces.extend(face_ids.tolist())
        else:
            group = centers[face_ids]
            origin = group.min(axis=0)
            spans = group.max(axis=0) - origin
            axis = spans.argmax()
            if sah_levels is None:
                # Bound chains of one-face splits, even for highly skewed input.
                sah_levels = 2 * len(face_ids).bit_length() if self.split_strategy == "sah" else 0
            if sah_levels > 0 and spans[axis] > 0:
                left, right = _binned_partition(face_ids, group[:, axis], origin[axis], spans[axis], low, high)
            else:
                ordered = face_ids[group[:, axis].argsort(kind="stable")]
                middle = len(ordered) // 2
                left, right = ordered[:middle], ordered[middle:]
            first = self._build(left, low, high, centers, sah_levels - 1)
            second = self._build(right, low, high, centers, sah_levels - 1)
        self._links[2 * node_id] = first
        self._links[2 * node_id + 1] = second
        return node_id

    @property
    def nbytes(self):
        return sum(len(items) * items.itemsize for items in (self._bounds, self._links, self._faces))

    def axis_slab_faces(self, signed_axis, origin, offset, tolerance):
        """Return candidate face IDs and the number of tested boxes for an axis-aligned section.

        signed_axis is the signed one-based local axis mapped to the section's world axis.
        origin and offset are the rotated grid origin and its translated offset from the plane
        along that world axis.
        """
        axis = abs(signed_axis) - 1
        ids = []
        pending = [0]
        visited = 0
        while pending:
            node = pending.pop()
            visited += 1
            i = 6 * node + axis
            low, high = self._bounds[i], self._bounds[i + 3]
            if signed_axis < 0:
                low, high = -high, -low
            # Match the section kernel's two rounded operations; each is monotone.
            if (low - origin) + offset > tolerance or (high - origin) + offset < -tolerance:
                continue
            left, right = self._links[2 * node:2 * node + 2]
            if left < 0:
                start = ~left
                ids.extend(self._faces[start:start + right])
            else:
                pending.extend((left, right))
        ids.sort()
        return ids, visited

    def root(self, entity, part_id, read_faces):
        frame = BoxFrame(entity)

        @lru_cache(maxsize=512)
        def triangle(face_id):
            vertices = read_faces(part_id, [face_id])[0]
            return tuple(frame.point(map(float, vertex)) for vertex in vertices)

        @lru_cache(maxsize=4096)
        def node(node_id):
            offset = 6 * node_id
            bounds = frame.bounds(self._bounds[offset:offset + 3], self._bounds[offset + 3:offset + 6])
            address = {"entity_id": entity["id"], "part_id": part_id, "bvh_node": node_id}
            first, second = self._links[2 * node_id:2 * node_id + 2]

            def inspect():
                if first < 0:
                    start = ~first
                    return (), self._faces[start:start + second]
                return (node(first), node(second)), ()

            return _Region(bounds, address, inspect, triangle)

        return node(0)
