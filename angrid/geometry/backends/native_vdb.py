"""Sparse OpenVDB projection of the four material states of an AnGrid octree.

For a separate native runtime install the conda-forge packages python=3.12 and
openvdb=13.0.0, then set ANGRID_OPENVDB_PYTHON to that environment's Python.
"""

import json
import math
import os
from pathlib import Path
import subprocess
import sys


STATES = ("empty", "solid", "boundary", "unknown")
MAX_BATCH_POINTS = 1_000_000


def _layout(tree):
    depth = tree["max_depth"]
    default = tree["default_leaf_state"]
    if type(depth) is not int or not 0 <= depth <= 17 or default not in ("empty", "unknown"):
        raise ValueError("invalid material tree depth or background")
    origin = tree["origin_m"]
    if (len(origin) != 3 or not all(math.isfinite(x) for x in origin)
            or not math.isfinite(tree["root_size_m"]) or tree["root_size_m"] <= 0):
        raise ValueError("invalid octree frame")
    pitch = tree["root_size_m"] / (1 << depth)
    centers = [x + pitch / 2 for x in origin]
    if pitch == 0 or not all(math.isfinite(x) for x in centers):
        raise ValueError("unrepresentable voxel transform")
    nodes = tree["nodes"]
    lookup = {(n["depth"], n["morton"]): n for n in nodes}
    if not nodes or len(lookup) != len(nodes):
        raise ValueError("missing or duplicate material tree nodes")

    pending = [(0, 0, (0, 0, 0))]
    fills = []
    while pending:
        level, key, lo = pending.pop()
        node = lookup.pop((level, key), None)
        if node is None:
            raise ValueError("octree mask references a missing child")
        width = 1 << (depth - level)
        if "state" in node:
            state = node["state"]
            if state not in STATES or "child_mask" in node:
                raise ValueError("invalid material leaf")
            if state != default:
                fills.append((lo, width, STATES.index(state)))
        else:
            mask = node.get("child_mask")
            if type(mask) is not int or not 0 < mask <= 255 or level == depth:
                raise ValueError("invalid octree child mask")
            for octant in range(8):
                if mask & (1 << octant):
                    child_lo = tuple(value + ((octant >> i) & 1) * (width // 2)
                                     for i, value in enumerate(lo))
                    pending.append((level + 1, key * 8 + octant, child_lo))
    if lookup:
        raise ValueError("unreachable octree nodes")
    return {"depth": depth, "default": STATES.index(default), "pitch": pitch,
            "centers": centers, "fills": fills}


def _coordinates(points, side):
    result = []
    for point in points:
        if len(result) == MAX_BATCH_POINTS:
            raise ValueError(f"each native material batch accepts at most {MAX_BATCH_POINTS} points")
        if (not isinstance(point, (tuple, list)) or len(point) != 3
                or any(type(axis) is not int or not 0 <= axis < side for axis in point)):
            raise ValueError("material lookup requires three in-domain integer indices")
        result.append(tuple(point))
    return result


class NativeMaterialGrid:
    """Construct once in the native interpreter and query in finest-grid index space."""

    def __init__(self, tree):
        self._build(_layout(tree))

    def _build(self, layout):
        try:
            import openvdb as vdb
        except ImportError as exc:
            raise RuntimeError("install openvdb=13.0.0 from conda-forge or set ANGRID_OPENVDB_PYTHON") from exc
        self.side = 1 << layout["depth"]
        self.grid = vdb.FloatGrid(float(layout["default"]))
        self.grid.name = "material"
        self.grid.transform = vdb.createLinearTransform(layout["pitch"])
        self.grid.transform.postTranslate(tuple(layout["centers"]))
        accessor = self.grid.getAccessor()
        for lo, width, state in layout["fills"]:
            if width == 1:
                accessor.setValueOn(tuple(lo), float(state))
            else:
                hi = tuple(x + width - 1 for x in lo)
                self.grid.fill(tuple(lo), hi, float(state))
        self.grid.prune()
        self._value = self.grid.getConstAccessor().getValue
        self.stats = {"backend": "openvdb", "native_version": ".".join(map(str, vdb.LIBRARY_VERSION)),
                      "background": STATES[layout["default"]], "tree_bytes": self.grid.memUsage(),
                      "active_voxels": self.grid.activeVoxelCount(), "source_fills": len(layout["fills"])}

    def query(self, coordinates):
        points = _coordinates(coordinates, self.side)
        return {**self.stats, "states": [STATES[int(self._value(point))] for point in points]}


def query_material(tree, coordinates):
    """One material batch. An optional worker receives only leaf spans and query points."""
    executable = os.environ.get("ANGRID_OPENVDB_PYTHON")
    if not executable:
        return NativeMaterialGrid(tree).query(coordinates)
    layout = _layout(tree)
    points = _coordinates(coordinates, 1 << layout["depth"])
    try:
        response = subprocess.run([executable, "-I", str(Path(__file__).resolve()), "--batch"],
                                  input=json.dumps([layout, points], separators=(",", ":")),
                                  text=True, encoding="utf-8", capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError(f"OpenVDB worker failed: {getattr(exc, 'stderr', None) or exc}") from exc
    return json.loads(response.stdout)


if __name__ == "__main__" and sys.argv[1:] == ["--batch"]:
    layout, coordinates = json.load(sys.stdin)
    material = NativeMaterialGrid.__new__(NativeMaterialGrid)
    material._build(layout)
    json.dump(material.query(coordinates), sys.stdout)
