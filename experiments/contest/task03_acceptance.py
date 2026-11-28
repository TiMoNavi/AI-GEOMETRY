"""Run the four official Q03 measurements and save their source and cell evidence."""

from contextlib import closing
import hashlib
import json
import math
from pathlib import Path

from shapely.geometry import Polygon
from shapely.ops import unary_union

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.importers.gltf import MODEL_ROOT
from experiments.contest.cell_slice_trial import mesh_reference
from experiments.contest.contest_door_clearance import SOURCE, call


ROOT = Path(__file__).resolve().parents[2]
LENGTH_TOL_M = .001
AREA_TOL_M2 = 1e-5


def close_to(actual, expected, tolerance):
    if abs(actual - expected) > tolerance:
        raise ValueError(f"Measured {actual}, expected {expected} within {tolerance}")


def place(session, name, parts):
    asset = call(session, "import_model", source_path=SOURCE, voxel_size_m=.25, part_ids=parts)
    call(session, "instantiate_geometry_asset", base_version=session.world["version"],
         entity_id=name, asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])
    return asset


def room_measurements(session):
    ids = ["C001", "C002", "C003", "C004", "C040"]
    asset = place(session, "room", ids)
    bounds = {p: call(session, "query_entity_bounds", entity_id="room", part_id=p)["source_geometry_bounds_world_m"]
              for p in ids}

    def silhouette(part, normal):
        receipt = call(session, "geometry-measure-projection", entity_id="room", part_ids=[part], plane_normal=normal)
        if not receipt["source_complete"]:
            raise ValueError(f"Incomplete projection of {part}")
        return unary_union([Polygon(r["exterior_uv_m"], r["holes_uv_m"]) for r in receipt["covered_regions"]])

    floor, left, back, right = (bounds[p] for p in ids[:4])
    dimensions = {"clear_width_m": right["min"][0] - left["max"][0],
                  "clear_depth_m": back["min"][1] - floor["min"][1],
                  "wall_height_m": left["max"][2] - floor["max"][2]}
    for key, expected in zip(dimensions, (4.8, 4, 3)):
        close_to(dimensions[key], expected, LENGTH_TOL_M)
    apertures = {}
    for role, part, normal, expected in (("door", "C002", [1, 0, 0], (1, 2.1)),
                                         ("window", "C003", [0, -1, 0], (1.4, 1.4))):
        wall = silhouette(part, normal)
        # Project the entire thickness of the host; the door reaches the floor-level boundary.
        void = wall.envelope.difference(wall)
        if void.geom_type != "Polygon" or void.is_empty or void.interiors:
            raise ValueError(f"Expected one rectangular opening in {part}")
        u0, v0, u1, v1 = void.bounds
        close_to(void.area, (u1 - u0) * (v1 - v0), AREA_TOL_M2)
        for measured, reference in zip((u1 - u0, v1 - v0), expected):
            close_to(measured, reference, LENGTH_TOL_M)
        apertures[role] = {"host": part, "width_m": u1 - u0, "height_m": v1 - v0, "bounds_uv_m": list(void.bounds)}
    floor_xy = silhouette("C001", [0, 0, 1])
    chair_xy = silhouette("C040", [0, 0, 1])
    remaining = floor_xy.difference(chair_xy).area
    close_to(floor_xy.area, 4.8 * 4, AREA_TOL_M2)
    return {"asset_ref": asset["asset_ref"], "step": session.head, "geometry_basis": "source_triangle_projections",
            "roles": dict(zip(("floor", "left", "back", "right", "chair"), ids)), **dimensions,
            "openings": apertures, "floor_top_area_m2": floor_xy.area,
            "chair_union_on_floor_m2": floor_xy.intersection(chair_xy).area, "remaining_floor_area_m2": remaining}


def model_a_measurements(session, source):
    asset = place(session, "model-A", ["A001", "A002"])
    results = {}
    for part, ideal in (("A001", 4 * math.pi / 3), ("A002", 2.5**3)):
        args = {"entity_id": "model-A", "part_id": part}
        mesh = call(session, "geometry-measure-volume", **args, method="source_mesh")
        cells = call(session, "geometry-measure-volume", **args, method="octree_bounds")
        volume = mesh["volume_m3"]
        if not cells["lower_bound_m3"] <= volume <= cells["upper_bound_m3"]:
            raise ValueError(f"Cell volume misses source volume for {part}")
        close_to(volume / ideal, 1, .003 if part == "A001" else 1e-6)
        results[part] = {"source_volume_m3": volume, "ideal_volume_m3": ideal,
                         "source_minus_ideal_percent": 100 * (volume / ideal - 1),
                         "cell_volume_interval_m3": [cells["lower_bound_m3"], cells["upper_bound_m3"]]}
    sphere = next(p for p in asset["parts"] if p["part_id"] == "A001")
    bottom = sphere["bounds_m"]["min"][2]
    search = call(session, "geometry-find-section", entity_id="model-A", part_id="A001", plane_normal=[0, 0, 1],
                  plane_point_m=[0, 0, bottom], offset_range_m=[0, 1], target_area_m2=1, area_tolerance_m2=1e-7)
    if search["search_status"] != "found":
        raise ValueError(search["stop_reason"])
    # The import tool's public summary omits GLB mesh IDs. The immutable manifest
    # gives the independent mesh reader the original node and its transform.
    with session.locked_store() as store:
        manifest = store.get_asset(asset["asset_ref"])
    source_sphere = next(p for p in manifest["parts"] if p["part_id"] == "A001")
    reference = mesh_reference(source, {**manifest, "parts": [source_sphere]})
    lo, hi = reference["mesh_height_above_bottom_m"]
    height = search["offset_m"]
    close_to(height, (lo + hi) / 2, LENGTH_TOL_M)
    if not reference["endpoint_areas_m2"][0] <= 1 <= reference["endpoint_areas_m2"][1]:
        raise ValueError("Independent mesh sections do not bracket one square metre")
    close_to(search["section"]["section_area_m2"], 1, AREA_TOL_M2)
    return {"volumes": results, "step": session.head, "asset_ref": asset["asset_ref"],
            "section": {"geometry_basis": "lower_half_source_mesh", "height_from_bottom_m": height,
                        "section_area_m2": search["section"]["section_area_m2"], "independent_mesh_check": reference}}


def main():
    source = (MODEL_ROOT / SOURCE).read_bytes()
    with closing(Session(new_world())) as session:
        report = {"source": SOURCE, "source_sha256": hashlib.sha256(source).hexdigest(),
                  "frame": "AnGrid metres, Z up, cube lower Z face is bottom; official room axes",
                  "length_tolerance_m": LENGTH_TOL_M, "area_tolerance_m2": AREA_TOL_M2,
                  "sphere_relative_volume_tolerance": .003, "asset_import_pitch_m": .25,
                  "room": room_measurements(session), "model_a": model_a_measurements(session, source)}
    output = ROOT / "outputs/task03-acceptance/report.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
