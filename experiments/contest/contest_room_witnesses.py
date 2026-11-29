"""Replay the frozen Q09 observer's geometric checks against the anonymous GLB."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import trimesh
from shapely import get_parts, polygonize
from shapely.geometry import LineString, Polygon

from angrid.geometry.assets.source_mesh import load_source_part_mesh
from .anonymous_scene import PART, ROOT, anonymous_session


def rectangle(u, v, width, height):
    return [[u, v], [u + width, v], [u + width, v + height], [u, v + height]]


def boundary_witness(call, point):
    address = {"depth": 0, "morton": 0}
    common = {"part_id": PART, "entity_id": "scene"}
    path = []
    while True:
        view = call("geometry-observe-cells", **common, **address, levels=1, max_nodes=9)
        if not view["complete"]:
            raise ValueError("incomplete one-level traversal")
        cell = next(cell for cell in reversed(view["cells"]) if all(
            low <= value < high for value, low, high in
            zip(point, cell["bounds_m"]["min"], cell["bounds_m"]["max"])
        ))
        address = {"depth": cell["depth"], "morton": cell["morton"]}
        path.append({**address, "width_m": cell["size_m"], "state": cell["state"]})
        if cell["state"] != "mixed":
            break
    if cell["state"] != "boundary":
        return {"path": path, "face_ids": []}
    offset, ids = 0, []
    while offset is not None:
        page = call("geometry-read-cell-surface", **common, **address, offset=offset)
        ids.extend(patch["face_id"] for patch in page["patches"])
        offset = page["next_offset"]
    return {"path": path, "face_ids": ids, "patch_coverage": page["evidence"]["patch_coverage"]}


def witness_gaps(mesh, regions):
    """One vertex/surface witness proves an upper bound on the closest gap."""
    gaps = {}
    for child, host in [("S", "F"), ("P1", "W2"), ("P2", "P1"),
                        ("V1", "W3"), ("V2", "V1"), ("D5", "D4")]:
        child_mesh = mesh.submesh([regions[child]], append=True, repair=False)
        host_mesh = mesh.submesh([regions[host]], append=True, repair=False)
        candidates = []
        for surface, opposite in [(child_mesh, host_mesh), (host_mesh, child_mesh)]:
            points, distances, _ = trimesh.proximity.closest_point_naive(opposite, surface.vertices)
            index = distances.argmin()
            child_point, host_point = surface.vertices[index], points[index]
            if surface is host_mesh:
                child_point, host_point = host_point, child_point
            candidates.append((float(distances[index]), child_point.tolist(), host_point.tolist()))
        gap, point_a, point_b = min(candidates)
        gaps[f"{child}/{host}"] = {"upper_bound_m": gap, "point_on_child_m": point_a,
                                   "point_on_host_m": point_b}
    return gaps


def run(raw, predictions):
    if predictions["anonymous_sha256"] != sha256(raw).hexdigest():
        raise ValueError("predictions refer to a different anonymous GLB")
    regions = {r["id"]: r["face_ids"] for r in predictions["regions"]}
    with anonymous_session(raw, 0.25) as (asset, call):
        if asset["asset_ref"] != predictions["asset_ref"]:
            raise ValueError("predictions refer to a different voxel asset")

        def projection(normal, clip=None, **selection):
            opts = {"clip_polygon_uv_m": clip} if clip else {}
            return call("geometry-measure-projection", part_ids=[PART], entity_id="scene",
                        plane_normal=normal, plane_point_m=[0, 0, 0], **selection, **opts)

        # Aperture tests use the host faces only. Insets keep probes clear of the
        # fitted opening edges. For +Y the public tool's UV frame is (X, -Z).
        probes = [
            ("open_frame", [0, 1, 0], rectangle(2, -2.35, 1.25, 1.25),
             {"component_ids": ["surface:component:36"]}),
            ("backed_frame", [1, 0, 0], rectangle(1.61, 1.41, 1.02, .72),
             {"face_ids": regions["W2"]}),
            ("floor_level_opening", [1, 0, 0], rectangle(.51, .13, .88, 2.03),
             {"face_ids": regions["W1"]}),
            ("opposite_walls_control", [1, 0, 0], rectangle(.51, .13, .88, 2.03),
             {"component_ids": ["surface:component:0"]}),
        ]
        host_evidence = {}
        for name, normal, clip, selection in probes:
            receipt = projection(normal, clip, **selection)
            host_evidence[name] = {key: receipt[key] for key in (
                "domain_area_m2", "projected_area_m2", "uncovered_area_m2", "source_complete",
                "axis_u", "axis_v", "traversal", "selected_source_triangle_count")}
        chair_faces = set(regions["S"])
        chair_sections = []
        for height in [.25, .545, .64, .9]:
            section = call("geometry-measure-section", entity_id="scene", part_id=PART,
                           plane_normal=[0, 0, 1], plane_point_m=[0, 0, height])
            edges = [LineString([point[:2] for point in edge["points_m"]])
                     for edge in section["segments"] if chair_faces.intersection(edge["face_ids"])]
            shapes = list(get_parts(polygonize(edges)))
            chair_sections.append({"height_m": height, "loop_count": len(shapes),
                                   "loop_bounds_xy_m": [s.bounds for s in shapes]})

        def footprint(region):
            receipt = projection([0, 0, 1], face_ids=regions[region])
            exterior, = receipt["covered_regions"]
            return Polygon(exterior["exterior_uv_m"], exterior["holes_uv_m"])

        floor, chair = footprint("F"), footprint("S")
        mesh = load_source_part_mesh(raw, asset, asset["parts"][0])
        return {"host_projections": host_evidence, "wall_leaf": boundary_witness(call, [5.04, 2.0, 1.8]),
                "chair_sections": chair_sections, "floor_covers_chair": floor.covers(chair),
                "footprint_margin_m": floor.boundary.distance(chair),
                "vertex_to_surface_witnesses": witness_gaps(mesh, regions)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("anonymous", type=Path)
    parser.add_argument("--predictions", type=Path,
                        default=ROOT / "experiments/evidence/Q09-geometry-only-predictions.json")
    args = parser.parse_args()
    print(json.dumps(run(args.anonymous.read_bytes(), json.loads(args.predictions.read_text(encoding="utf8"))),
                     indent=2))


if __name__ == "__main__":
    main()
