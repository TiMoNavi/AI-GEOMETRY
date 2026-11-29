"""Contest 03.4 on the official GLB. Run python -m experiments.geometry.contest_sphere_section."""

import argparse
from contextlib import closing
import math
from pathlib import Path

from angrid.application.session import Session
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[2]
SOURCE = "GLTF/AI_Geometry_Input.glb"


def run(session, pitch, target):
    def call(name, **arguments):
        reply = session.invoke(name, arguments, expected_revision=session.revision)
        if reply["status"] != "ok":
            raise RuntimeError(f"{name}: {reply.get('error')}")
        return reply["result"]

    asset = call("import_model", source_path=SOURCE, voxel_size_m=pitch, part_ids=["A001", "A002"])
    call("instantiate_geometry_asset", base_version=0, asset_ref=asset["asset_ref"],
         translation_m=[0, 0, 0], entity_id="model-A")
    sphere = dict(entity_id="model-A", part_id="A001", branch="main", step=1)
    bounds = call("query_entity_bounds", **sphere)
    source = bounds["source_geometry_bounds_local_m"]
    bottom = source["min"][2]
    radius = (source["max"][2] - bottom) / 2
    print(f"source={asset['source']['sha256']} asset={asset['asset_ref']} main/1")
    print(f"Z-up, cube bottom = -Z face; sphere source Z bounds={bottom:g}..{source['max'][2]:g} m, "
          f"occupied lower Z={bounds['occupied_representation_bounds_local_m']['min'][2]:g} m")

    def measure(height, **options):
        return call("geometry-measure-section", **sphere, coordinate_space="asset_local",
                    plane_point_m=[0, 0, bottom + height], plane_normal=[0, 0, 1], **options)

    def area_at(height):
        cut = measure(height)
        if not (cut["complete_for_section"] and cut["area_status"] == "determined"
                and cut["closed_mesh"] and all(loop["closed"] for loop in cut["contours"])):
            raise RuntimeError(f"Unresolved section at h={height:g} m: {cut['stop_reason']}")
        return cut["section_area_m2"]

    lo, hi = 0.0, radius
    a_lo, a_hi = area_at(lo), area_at(hi)
    print(f"initial h=[{lo:g}, {hi:g}] m, A=[{a_lo:.10f}, {a_hi:.10f}] m2")
    if not a_lo < target < a_hi:
        raise ValueError("Choose a target strictly between the bottom and center section areas.")

    # Finding one height only needs continuity and a sign bracket. Proving
    # uniqueness or rejecting other intervals would need additional evidence.
    iterations = 0
    while hi - lo > 1e-6:
        h = (hi + lo) / 2
        area = area_at(h)
        if area < target:
            lo, a_lo = h, area
        else:
            hi, a_hi = h, area
        iterations += 1
        if iterations <= 4:
            print(f"h={h:g} m, A={area:.10f} m2 -> keep [{lo:g}, {hi:g}] m")

    h = (lo + hi) / 2
    cut = measure(h)
    if not cut["complete_for_section"] or cut["area_status"] != "determined":
        raise RuntimeError(cut["stop_reason"])
    print(f"after {iterations} halvings: h=[{lo:.12f}, {hi:.12f}] m, "
          f"A=[{a_lo:.10f}, {a_hi:.10f}] m2")
    print(f"h_mid={h:.12f} m, A={cut['section_area_m2']:.10f} m2; "
          f"{len(cut['contours'])} closed contour(s), {len(cut['segments'])} segments, "
          f"{cut['triangles_tested']}/{cut['source_triangle_count']} triangles via {cut['search_method']}")

    # The horizontal section in each solid leaf contributes its full square.
    # Boundary leaves carry the candidate source faces and need a closer look.
    cells = call("geometry-observe-cells", **sphere, axis="z", slice_m=bottom + h,
                 levels=17, max_nodes=4096)
    if not cells["complete"] or any(c["state"] == "unknown" for c in cells["cells"]):
        raise RuntimeError("Slice coverage or volume classification is incomplete.")
    full = sum(c["size_m"]**2 for c in cells["cells"] if c["state"] == "solid")
    boundary = [c for c in cells["cells"] if c["state"] == "boundary"]
    outer = full + sum(c["size_m"]**2 for c in boundary)
    print(f"pitch={pitch:g} m: {len(boundary)} boundary leaves, cell area bounds=[{full:g}, {outer:g}] m2")
    sample = boundary[0]
    offset = 0
    patch_count = crossing = 0
    while offset is not None:
        page = call("geometry-read-cell-surface", **sphere, depth=sample["depth"],
                    morton=sample["morton"], offset=offset, limit=256)
        if page["evidence"]["patch_coverage"] != "complete_for_source_mesh":
            raise RuntimeError("Missing source patch coverage.")
        for patch in page["patches"]:
            z_coords = [v[2] for v in patch["vertices_m"]]
            crossing += min(z_coords) <= bottom + h <= max(z_coords)
        patch_count += len(page["patches"])
        offset = page["next_offset"]
    print(f"boundary leaf (depth={sample['depth']}, morton={sample['morton']}): "
          f"{patch_count} clipped source patches, {crossing} meet this plane")

    ideal_h = radius - math.sqrt(radius**2 - target / math.pi)
    print(f"ideal h={ideal_h:.12f} m, mesh A there={area_at(ideal_h):.10f} m2, "
          f"mesh h_mid - ideal h={(h - ideal_h) * 1000:.6f} mm")
    limited = measure(h, triangle_budget=1)
    print(f"one-triangle budget: area={limited['section_area_m2']}, stop={limited['stop_reason']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pitch", default=.25, type=float, help="import grid width, in metres")
    parser.add_argument("--area", default=1., type=float, help="target section area, in square metres")
    args = parser.parse_args()
    with closing(Session(read_json(ROOT / "examples/m1/empty.json"))) as session:
        run(session, args.pitch, args.area)
