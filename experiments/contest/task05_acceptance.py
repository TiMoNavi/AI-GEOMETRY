"""Rebuild and independently verify the official Q04 and Q05 room layouts.

From the repository root run python -m experiments.contest.task05_acceptance.
"""

from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory

import numpy as np
from shapely import get_parts, union_all
from shapely.geometry import LineString, Point, Polygon
import trimesh

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.importers.gltf import MODEL_ROOT
from .contest_door_clearance import C_NODES, SOURCE, call, chair_footprint, room_reference


OUTPUT = Path(__file__).resolve().parents[2] / "outputs/task05-acceptance/report.json"
WALLS = ("C002", "C003", "C004")
CHAIR, FLOOR = "C040", "C001"
TARGETS = ((.70, 1.62), (1.60, 1.62), (1.20, 2.40))
ROLES = {"floor": [FLOOR], "walls": list(WALLS), "door_and_frame": ["C005", "C006", "C007", "C011", "C012"],
         "window_and_frame": ["C020", "C021"], "wall_art": ["C030", "C031"], "furniture": [CHAIR]}


def outline(triangles, axes):
    polygons = (Polygon(t[:, axes]) for t in triangles)
    return union_all([p for p in polygons if p.area > 0])


def read_reference(path):
    """Read the unedited glTF scene independently in official X,-Z,Y world axes."""
    scene = trimesh.load_scene(path, process=False, merge_primitives=True, skip_materials=True)
    triangles = {}
    for part in sorted(n for n in scene.graph.nodes_geometry if n.startswith("C")):
        pose, mesh_id = scene.graph[part]
        mesh = scene.geometry[mesh_id].copy()
        mesh.apply_transform(pose)
        triangles[part] = mesh.triangles[:, :, [0, 2, 1]] * [1, -1, 1]
    assert set(triangles) == set(C_NODES) == {node for group in ROLES.values() for node in group}
    floor_z = float(triangles[FLOOR][:, :, 2].max())
    floor_faces = triangles[FLOOR][(triangles[FLOOR][:, :, 2] == floor_z).all(axis=1)]
    floor = outline(floor_faces, [0, 1])
    gaps = {}
    for part, axis in zip(WALLS, [1, 0, 1]):
        wall = outline(triangles[part], [axis, 2])
        low, _, high, _ = wall.bounds
        base = LineString([(low, floor_z), (high, floor_z)])
        gaps[part] = [segment.bounds[::2] for segment in get_parts(base.difference(wall)) if segment.length > 0]
    (door_span,), no_back_door, no_right_door = [gaps[part] for part in WALLS]
    assert not no_back_door and not no_right_door
    left = float(triangles[WALLS[0]][:, :, 0].max())
    gate = [[left, y] for y in door_span]
    return triangles, floor, floor_z, gate, gaps


def reference_case(reference, delta):
    triangles, floor, floor_z, gate, _ = reference
    chair = triangles[CHAIR] + delta
    footprint = outline(chair, [0, 1])
    x0, y0, x1, y1 = footprint.bounds
    center = [(x0 + x1) / 2, (y0 + y1) / 2]
    bottom = float(chair[:, :, 2].min())
    feet = outline(chair[(chair[:, :, 2] == bottom).all(axis=1)], [0, 1])
    axis_separation = {}
    for part in WALLS:
        wall = triangles[part]
        # A positive gap on any world axis proves the complete solids disjoint.
        gaps = np.maximum(wall.min(axis=(0, 1)) - chair.max(axis=(0, 1)),
                          chair.min(axis=(0, 1)) - wall.max(axis=(0, 1)))
        axis = int(np.argmax(gaps))
        axis_separation[part] = {"axis": "xyz"[axis], "separating_gap_m": float(gaps[axis])}
    foot_contacts = [float(p.intersection(floor).area) for p in get_parts(feet)] if bottom == floor_z else []
    return {"center_world_xy_m": center, "outside_area_m2": footprint.difference(floor).area,
            "contained": floor.covers(footprint), "floor_contains_center": floor.covers(Point(center)),
            "door_distance_m": footprint.boundary.distance(LineString(gate)), "footprint_area_m2": footprint.area,
            "floor_to_feet_height_m": bottom - floor_z, "foot_contact_patch_areas_m2": foot_contacts,
            "separation_from_wall_material": axis_separation}


def snapshot(session):
    state = call(session, "state_read")
    return {k: state[k] for k in ("branch", "step", "world_version")}


def inspect(session, chair_entity, original_center, gate, independent, delta):
    before = snapshot(session)
    center, bounds, area = chair_footprint(session, chair_entity)
    inside = call(session, "geometry-query-projection-containment", entity_id=chair_entity,
                  part_ids=[CHAIR], container_entity_id="room", container_part_ids=[FLOOR])
    door = call(session, "geometry-measure-projection-distance", entity_id=chair_entity, part_id=CHAIR,
                projection_target="boundary", gate_segment_m=gate, threshold_m=1)
    relations = {}
    for part in (FLOOR, *WALLS):
        result = call(session, "query_entity_relation", entity_a_id=chair_entity, part_a_id=CHAIR,
                      entity_b_id="room", part_b_id=part, query_options={"source_policy": "source_topology"})
        assert before == {k: result[k] for k in before} and result["stop_reason"] == "classification_complete"
        relations[part] = {k: result[k] for k in ("boundary_relation", "boundary_witness", "interiors_overlap",
                                                   "solid_relation", "stop_reason", "triangle_pairs_tested")}
    entities = session.world["entities"]
    ids_by_entity = {e["id"]: [p["part_id"] for p in call(session, "list_geometry_parts",
                     asset_ref=e["geometry_ref"], limit=256)["parts"]] for e in entities}
    assert sorted(p for parts in ids_by_entity.values() for p in parts) == sorted(C_NODES)
    observed = reference_case(independent, delta)
    furniture = [part for parts in ids_by_entity.values() for part in parts if part in ROLES["furniture"]]
    count = len(furniture) if observed["floor_contains_center"] else 0
    checks = {"room_has_furniture": count >= 1, "full_footprint_on_floor": inside["contained"],
              "distance_to_every_door_at_least_1m": door["meets_threshold"],
              "no_wall_penetration": all(relations[p]["interiors_overlap"] is False for p in WALLS)}
    grounded = relations[FLOOR]["boundary_relation"] == "area" and relations[FLOOR]["interiors_overlap"] is False
    assert snapshot(session) == before and all(isinstance(v, bool) for v in checks.values())
    assert math.dist(center, observed["center_world_xy_m"]) < 1e-7
    assert inside["contained"] == observed["contained"] and abs(inside["outside_area_m2"] - observed["outside_area_m2"]) < 1e-9
    assert abs(area - observed["footprint_area_m2"]) < 1e-9
    assert door["source_complete"] and door["distance_exact"]
    assert all(abs(d - observed["door_distance_m"]) < 1e-7 for d in door["distance_interval_m"])
    assert checks["distance_to_every_door_at_least_1m"] == (observed["door_distance_m"] >= 1)
    assert all(row["separating_gap_m"] > 0 for row in observed["separation_from_wall_material"].values())
    assert checks["no_wall_penetration"] and all(relations[p]["solid_relation"] == "disjoint" for p in WALLS)
    assert grounded and len(observed["foot_contact_patch_areas_m2"]) == 4 and min(observed["foot_contact_patch_areas_m2"]) > 0
    return {"snapshot_before_queries": before, "snapshot_after_queries": snapshot(session), "chair_entity": chair_entity,
            "parts_by_entity": ids_by_entity, "room_furniture_count": count, "room_furniture": furniture,
            "checks": checks, "all_four_pass": all(checks.values()), "grounded": grounded, "center_world_xy_m": center,
            "footprint_bounds_m": bounds, "footprint_area_m2": area, "outside_area_m2": inside["outside_area_m2"],
            "from_original_delta_m": delta, "distance_moved_from_original_m": math.dist(original_center, center),
            "door": {k: door[k] for k in ("distance_interval_m", "witness", "search_method", "projection_target",
                                          "source_complete", "triangles_tested", "meets_threshold", "stop_reason")},
            "floor_and_wall_topology": relations, "independent_glb_mesh_check": observed}


def run():
    source = MODEL_ROOT / SOURCE
    independent = read_reference(source)
    def open_session(path):
        return closing(Session(read_json(EMPTY_WORLD), db_path=path))

    with TemporaryDirectory() as folder:
        base = Path(folder) / "original.angrid"
        with open_session(base) as session:
            asset = call(session, "import_model", source_path=SOURCE, part_ids=C_NODES, voxel_size_m=.4)
            origin = [-asset["source"]["source_to_asset"][i] for i in (3, 7, 11)]
            call(session, "instantiate_geometry_asset", entity_id="room", asset_ref=asset["asset_ref"],
                 translation_m=origin, base_version=session.world["version"])
            gate, front, z = room_reference(session)
            assert np.allclose(gate, independent[3], atol=1e-8, rtol=0) and (front, z) == (independent[1].bounds[1], independent[2])
            original_center, _, _ = chair_footprint(session, "room")
            original = inspect(session, "room", original_center, gate, independent, [0, 0, 0])
            assert original["checks"] == {"room_has_furniture": True, "full_footprint_on_floor": True,
                                         "distance_to_every_door_at_least_1m": False, "no_wall_penetration": True}

        cases = {}
        for number, offsets in enumerate(TARGETS, 1):
            path = Path(folder) / f"position_{number}.angrid"
            shutil.copyfile(base, path)
            with open_session(path) as session:
                assert snapshot(session) == original["snapshot_before_queries"]
                call(session, "geometry-extract-part", entity_id="room", part_id=CHAIR, new_entity_id="chair",
                     base_version=session.world["version"])
                frozen = {e["id"]: dict(e) for e in session.world["entities"]}
                target = [gate[0][0] + offsets[0], front + offsets[1]]
                commanded = [target[0] - original_center[0], target[1] - original_center[1], 0]

                def move_and_verify(action):
                    call(session, "translate", base_version=session.world["version"], ids=["chair"], unit="m", delta=action)
                    current = {e["id"]: e for e in session.world["entities"]}
                    assert current["room"] == frozen["room"] and all(current["chair"].get(k) == frozen["chair"].get(k)
                           for k in ("geometry_ref", "rotation_axes", "local_cell", "local_bounds_m"))
                    delta = [a-b for a,b in zip(current["chair"]["translation_m"], frozen["chair"]["translation_m"])]
                    measured = inspect(session, "chair", original_center, gate, independent, delta)
                    measured.update(chair_asset_ref=current["chair"]["geometry_ref"], room_asset_ref=current["room"]["geometry_ref"],
                                    chair_rotation_axes=current["chair"].get("rotation_axes", [1, 2, 3]))
                    return measured

                label = f"position_{number}"
                cases[label] = move_and_verify(commanded)
                cases[label].update(target_center_from_left_front_m=list(offsets), cloned_from="Q04_original/main/1")
                assert math.dist(cases[label]["center_world_xy_m"], target) < 1e-7
                if not cases[label]["all_four_pass"]:
                    assert number == 1
                    repaired = move_and_verify([.60, 0, 0])
                    repaired.update(repair_from=label, repair_right_back_up_m=[.6, 0, 0])
                    assert repaired["all_four_pass"]
        with open_session(base) as session:
            assert snapshot(session) == original["snapshot_before_queries"] and chair_footprint(session, "room")[0] == original_center

    ranked = sorted((key for key, case in cases.items() if case["all_four_pass"]),
                    key=lambda key: cases[key]["distance_moved_from_original_m"])
    assert ranked == ["position_2", "position_3"] and not cases["position_1"]["all_four_pass"]
    assert cases["position_1"]["distance_moved_from_original_m"] < cases[ranked[0]]["distance_moved_from_original_m"]
    return {"source": SOURCE, "source_sha256": sha256(source.read_bytes()).hexdigest(), "roles": ROLES,
            "scope": "Official Model C, one room; official semantic inventory. X right, Y back, Z up, metres.",
            "method": "Registered source projection, boundary-to-door-segment and solid topology tools. Independent raw GLB triangles verify floor top, full chair silhouette, door gaps on every wall, each foot and wall separation.",
            "voxel_size_m": .4, "source_asset_ref": asset["asset_ref"], "gate_world_xy_m": gate,
            "floor_front_y_m": front, "floor_top_z_m": z, "independent_floor_level_wall_gaps_m": independent[4],
            "original_q04": original, "original_candidates_q05": cases, "repaired": repaired,
            "eligible_original_candidates_by_movement": ranked, "winner": ranked[0],
            "reproduce": "python -m experiments.contest.task05_acceptance"}


if __name__ == "__main__":
    report = run()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    print(OUTPUT, report["winner"])
