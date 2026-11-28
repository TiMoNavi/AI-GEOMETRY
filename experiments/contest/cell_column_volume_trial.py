"""Import a closed mesh into conservative radial bounds, then count cubic occupancy by columns."""

import argparse
from fractions import Fraction
import json
import math
from pathlib import Path

import numpy as np
import trimesh

from angrid.geometry.topology.solid_topology import SolidTopology


def import_radial_bounds(mesh, units_per_m):
    """A centered ball missing every boundary triangle lies in the same material as its center."""
    topology = SolidTopology.from_mesh(mesh)
    center = mesh.bounds.mean(axis=0)
    if not topology.volume_classifiable or topology.classify_clear_point(center) != "solid":
        raise ValueError("the mesh must enclose material at its bounds center")
    # Use the exact dyadic vertex coordinates and bounds midpoint for all squared-distance comparisons.
    ratios = [float(v).as_integer_ratio() for v in mesh.vertices.ravel()]
    scale = max(den for _, den in ratios)
    vertices = np.array([num * (scale // den) for num, den in ratios], dtype=object).reshape(-1, 3)
    center_twice = vertices.min(axis=0) + vertices.max(axis=0)
    if any(Fraction(int(c), 2 * scale) != Fraction(float(v)) for c, v in zip(center_twice, center)):
        raise ValueError("mesh center must be representable at the checked material point")
    vertices = 2 * vertices - center_twice
    denominator = 2 * scale
    radius_sq = max((vertices * vertices).sum(axis=1)) * units_per_m ** 2
    outer = math.isqrt(radius_sq // denominator ** 2)
    if (outer * denominator) ** 2 < radius_sq:
        outer += 1
    a, b, c = np.moveaxis(vertices[mesh.faces], 1, 0)
    # Distance to each infinite face plane is a lower bound on distance to its finite triangle.
    v, w = b - a, c - a
    normal = np.stack([v[:, 1] * w[:, 2] - v[:, 2] * w[:, 1], v[:, 2] * w[:, 0] - v[:, 0] * w[:, 2],
                       v[:, 0] * w[:, 1] - v[:, 1] * w[:, 0]], axis=1)
    norm_sq = (normal * normal).sum(axis=1)
    if min(norm_sq) <= 0:
        raise ValueError("degenerate source triangle")
    dots = (normal * a).sum(axis=1)
    inner_sq = min((dots * units_per_m) ** 2 // (norm_sq * denominator ** 2))
    return math.isqrt(inner_sq), outer


def count_cubes(inner, outer):
    """Count each run using exact integer tests on its nearest and farthest corners."""
    if not 0 <= inner <= outer <= 16384:
        raise ValueError("this trial supports up to 16,384 radial cells")

    def roots(squares):
        result = np.sqrt(squares).astype(np.int64)
        if np.any(result ** 2 > squares) or np.any((result + 1) ** 2 <= squares):
            raise ArithmeticError("integer column endpoint check failed")
        return result

    rows = np.arange(outer + 1, dtype=np.int64)
    lower = upper = 0
    for i in range(outer + 1):
        far = inner ** 2 - (i + 1) ** 2 - (rows + 1) ** 2
        near = outer ** 2 - i ** 2 - rows ** 2
        lower += int(roots(np.maximum(far, 0)).sum())
        upper += int(np.where(near >= 0, roots(np.maximum(near, 0)) + 1, 0).sum())
    return 8 * lower, 8 * upper


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path,
                        default=Path(__file__).resolve().parents[2] / "competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb")
    parser.add_argument("--part", default="A001")
    parser.add_argument("--units-per-m", type=int, default=4096)
    args = parser.parse_args()
    if not 1 <= args.units_per_m <= 1_000_000:
        parser.error("units-per-m must be from 1 to 1,000,000")
    scene = trimesh.load_scene(args.source, process=False)
    pose, name = scene.graph[args.part]
    mesh = scene.geometry[name].copy()
    mesh.apply_transform(pose)
    mesh.merge_vertices(merge_tex=True, merge_norm=True)
    inner, outer = import_radial_bounds(mesh, args.units_per_m)
    lo, hi = count_cubes(inner, outer)
    print(json.dumps({"source_part": args.part, "source_faces_at_import": len(mesh.faces),
                      "method": "centered_material_ball_and_vertex_ball_quantized_to_cube_columns",
                      "pitch_m": 1 / args.units_per_m, "inner_outer_radii_cells": [inner, outer],
                      "volume_cubes": [lo, hi], "volume_interval_m3": [v / args.units_per_m ** 3 for v in (lo, hi)]},
                     indent=2))


if __name__ == "__main__":
    main()
