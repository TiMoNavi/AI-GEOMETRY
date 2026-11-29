"""Measure the Q04 original and Q05 position 3 chair-to-door checks.

Run from the project root with python -m experiments.contest.contest_door_clearance.
All geometry comes from registered tools on independent in-memory sessions.
"""

from contextlib import closing
import json
import math

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


SOURCE = "GLTF/AI_Geometry_Input.glb"
C_NODES = [f"C{i:03d}" for i in (1, 2, 3, 4, 5, 6, 7, 11, 12, 20, 21, 30, 31, 40)]


def call(session, name, **args):
    response = session.invoke(name, args, expected_revision=session.revision)
    if response["status"] != "ok":
        raise RuntimeError(f"{name}: {response}")
    return response["result"]


def room_reference(session):
    def bounds(part):
        report = call(session, "query_entity_bounds", entity_id="room", part_id=part)
        return report["source_geometry_bounds_world_m"]

    floor, left, back = (bounds(part) for part in ("C001", "C002", "C003"))
    wall_x, front_y, floor_z = left["max"][0], floor["min"][1], floor["max"][2]
    assert math.isclose(wall_x, floor["min"][0], abs_tol=1e-6)
    assert math.isclose(back["min"][1], floor["max"][1], abs_tol=1e-6)

    # The wall alone, seen from inside the room. At floor height the two
    # horizontal edges of its silhouette bound the opening in the Y direction.
    elevation = call(session, "geometry-measure-projection", entity_id="room",
                     part_ids=["C002"], plane_normal=[1, 0, 0])
    assert elevation["source_complete"] and elevation["axis_u"] == [0, 1, 0]
    assert elevation["axis_v"] == [0, 0, 1]
    outline, = elevation["covered_regions"]
    ring = outline["exterior_uv_m"]
    spans = sorted(sorted((a[0], b[0])) for a, b in zip(ring, ring[1:])
                   if a[1] == b[1] == floor_z and a[0] != b[0])
    front, rear = spans
    assert front[1] < rear[0]
    gate = [[wall_x, front[1]], [wall_x, rear[0]]]

    # The floor plane is coplanar with some wall triangles. Its observed edge
    # endpoints certify the inner-face location. The full silhouette above
    # independently shows that the interval between the endpoints is open.
    section = call(session, "geometry-measure-section", entity_id="room", part_id="C002",
                   plane_point_m=[0, 0, floor_z], plane_normal=[0, 0, 1])
    edge_points = [p for segment in section["segments"] for p in segment["points_m"]]
    assert all([*end, floor_z] in edge_points for end in gate)
    return gate, front_y, floor_z


def chair_footprint(session, entity):
    projection = call(session, "geometry-measure-projection", entity_id=entity,
                      part_ids=["C040"], plane_normal=[0, 0, 1])
    assert projection["source_complete"] and projection["axis_u"] == [1, 0, 0]
    assert projection["axis_v"] == [0, 1, 0]
    region, = projection["covered_regions"]
    box = region["bounds_uv_m"]
    center = [(lo + hi) / 2 for lo, hi in zip(box["min"], box["max"])]
    return center, box, projection["projected_area_m2"]


def measure(session, layout):
    imported = call(session, "import_model", source_path=SOURCE, part_ids=C_NODES,
                    voxel_size_m=0.4)
    matrix = imported["source"]["source_to_asset"]
    # Restore the official scene origin after the importer's GLB-to-Z-up change.
    placement = [-matrix[k] for k in (3, 7, 11)]
    call(session, "instantiate_geometry_asset", base_version=session.world["version"],
         asset_ref=imported["asset_ref"], translation_m=placement, entity_id="room")
    gate, front_y, floor_z = room_reference(session)
    entity = "room"
    center, footprint, area = chair_footprint(session, entity)
    original_center = center
    delta = [0, 0, 0]
    if layout == "Q05_position_3":
        call(session, "geometry-extract-part", base_version=session.world["version"],
             entity_id="room", part_id="C040", new_entity_id="chair")
        entity = "chair"
        target = [gate[0][0] + 1.20, front_y + 2.40]
        delta = [target[0] - center[0], target[1] - center[1], 0]
        call(session, "translate", base_version=session.world["version"],
             ids=[entity], unit="m", delta=delta)
        center, footprint, area = chair_footprint(session, entity)
        assert math.dist(center, target) < 1e-8

    bounds = call(session, "query_entity_bounds", entity_id=entity, part_id="C040")
    assert math.isclose(bounds["source_geometry_bounds_world_m"]["min"][2], floor_z, abs_tol=1e-6)
    distance = call(session, "geometry-measure-projection-distance", entity_id=entity,
                    part_id="C040", gate_segment_m=gate, threshold_m=1)
    assert distance["source_complete"] and distance["distance_exact"]
    return {
        "layout": layout, "source_sha256": distance["source_blob_sha256_verified"],
        "branch": distance["branch"], "step": distance["step"],
        "chair_query_asset_ref": distance["asset_ref"],
        "front_y_m": front_y, "floor_z_m": floor_z, "gate_xy_m": gate,
        "original_center_xy_m": original_center, "delta_m": delta,
        "center_xy_m": center, "footprint_bounds_xy_m": footprint, "footprint_area_m2": area,
        **{k: distance[k] for k in ("distance_interval_m", "distance_exact", "threshold_m",
                                    "meets_threshold", "source_completeness_basis", "search_method",
                                    "triangles_available", "triangles_tested", "visited_nodes",
                                    "stop_reason", "witness")},
    }


if __name__ == "__main__":
    cases = []
    for layout in ("Q04_original", "Q05_position_3"):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            cases.append(measure(session, layout))
    print(json.dumps(cases, indent=2))
