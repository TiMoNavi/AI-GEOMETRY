"""Replay Q08 on two independent copies of the official GLB.

Run from the repository root with python -m experiments.contest.contest_door_sweep.
Model data and the sweep results come through the public tool registry.
"""

import argparse
from contextlib import closing
import json
import math

from shapely.geometry import Point, Polygon, box

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from experiments.contest.contest_door_clearance import (
    C_NODES, SOURCE, call, chair_footprint, room_reference,
)


def bounds(session, entity, part):
    report = call(session, "query_entity_bounds", entity_id=entity, part_id=part)
    return report["source_geometry_bounds_world_m"]


def door_reference(session, gate):
    result = call(session, "geometry-measure-projection", entity_id="room",
                  part_ids=["C011"], plane_normal=[0, 0, 1])
    assert result["source_complete"] and result["axis_u"] == [1, 0, 0]
    assert result["axis_v"] == [0, 1, 0]
    region, = result["covered_regions"]
    ring = region["exterior_uv_m"]
    assert len(ring) == 5 and not region["holes_uv_m"]
    edges = sorted((math.dist(a, b), [(a[i] + b[i]) / 2 for i in (0, 1)])
                   for a, b in zip(ring, ring[1:]))
    handle = bounds(session, "room", "C012")
    handle_xy = [(a + b) / 2 for a, b in zip(handle["min"][:2], handle["max"][:2])]
    near, hinge = sorted((e[1] for e in edges[:2]), key=lambda p: math.dist(handle_xy, p))
    # The open side of this room faces -Y. The hinge is at the front jamb,
    # so the closed leaf points +Y and opening into the room is about -Z.
    assert math.dist(hinge, gate[0]) < math.dist(hinge, gate[1])
    dx, dy = (b - a for a, b in zip(hinge, near))
    reference = math.degrees(math.atan2(dx, dy))
    assert 0 < reference < 90
    return hinge, reference, Polygon(ring), edges[0][0] / 2, handle


def section_polygon(session, entity, part, height):
    section = call(session, "geometry-measure-section", entity_id=entity, part_id=part,
                   plane_point_m=[0, 0, height], plane_normal=[0, 0, 1])
    contour, = section["contours"]
    assert section["complete_for_section"] and section["area_status"] == "determined"
    assert section["closed_mesh"] and contour["closed"] and contour["nesting_depth"] == 0
    return Polygon([p[:2] for p in contour["points_m"]]), section["visited_nodes"]


def check_cross_section(session, chair, height, chair_box, door_plan, hinge, half_thickness):
    """Check the two contest layouts independently at an interior seat height."""
    door, door_nodes = section_polygon(session, "room", "C011", height)
    seat, chair_nodes = section_polygon(session, chair, "C040", height)
    assert door.symmetric_difference(door_plan).area < 1e-10
    chair_plan = box(*chair_box["min"], *chair_box["max"])
    assert seat.symmetric_difference(chair_plan).area < 1e-10
    radius = max(math.dist(hinge, p) for p in door_plan.exterior.coords)
    chair_distance = chair_plan.distance(Point(hinge))
    check = {"height_m": height, "door_area_m2": door.area, "chair_area_m2": seat.area,
             "visited_section_nodes": [door_nodes, chair_nodes], "door_max_radius_m": radius,
             "chair_min_radius_m": chair_distance, "boundary_angles_deg": []}
    if chair_distance > radius:
        return check

    # For this rectangle in the positive XY quadrant, these two seat corners
    # attain its minimum and maximum bearing from the hinge (from +Y toward +X).
    # Offset each bearing by the angle subtended by half the leaf thickness.
    lo_x, lo_y, hi_x, hi_y = seat.bounds
    assert lo_x > hinge[0] + half_thickness and lo_y > hinge[1] + half_thickness
    leaf_length = math.sqrt(radius**2 - half_thickness**2)
    for px, py, sign in [(lo_x, hi_y, -1), (hi_x, lo_y, 1)]:
        x, y = px - hinge[0], py - hinge[1]
        distance = math.hypot(x, y)
        assert math.sqrt(distance**2 - half_thickness**2) < leaf_length
        angle = math.atan2(x, y) + sign * math.asin(half_thickness / distance)
        check["boundary_angles_deg"].append(math.degrees(angle))
    return check


def prepare_layout(session, move_chair):
    asset = call(session, "import_model", source_path=SOURCE, part_ids=C_NODES, voxel_size_m=0.4)
    matrix = asset["source"]["source_to_asset"]
    call(session, "instantiate_geometry_asset", base_version=session.world["version"],
         asset_ref=asset["asset_ref"], translation_m=[-matrix[k] for k in (3, 7, 11)], entity_id="room")
    gate, front, floor = room_reference(session)
    hinge, reference, door_plan, half_thickness, handle = door_reference(session, gate)
    chair = "room"
    original, footprint, area = chair_footprint(session, chair)
    center, delta = original, [0, 0, 0]
    if move_chair:
        chair = "chair"
        call(session, "geometry-extract-part", base_version=session.world["version"],
             entity_id="room", part_id="C040", new_entity_id=chair)
        target = [gate[0][0] + 0.55, front + 0.95]
        delta = [target[0] - original[0], target[1] - original[1], 0]
        call(session, "translate", base_version=session.world["version"], ids=[chair], unit="m", delta=delta)
        center, footprint, moved_area = chair_footprint(session, chair)
        assert math.dist(center, target) < 1e-8 and math.isclose(moved_area, area, abs_tol=1e-10)
    chair_bounds = bounds(session, chair, "C040")
    assert math.isclose(chair_bounds["min"][2], floor, abs_tol=1e-6)
    height_gap = handle["min"][2] - chair_bounds["max"][2]
    assert height_gap > 0
    static = call(session, "query_entity_relation", entity_a_id="room", part_a_id="C011",
                  entity_b_id=chair, part_b_id="C040", query_options={"source_policy": "source_topology"})
    check = check_cross_section(session, chair, floor + 0.44, footprint, door_plan, hinge, half_thickness)

    sweep_args = {"moving": [{"entity_id": "room", "part_id": p} for p in ("C011", "C012")],
                  "obstacles": [{"entity_id": chair, "part_id": "C040"}],
                  "pivot_m": [*hinge, floor], "axis": [0, 0, -1], "angle_range_deg": [0, 90],
                  "reference_angle_deg": reference}
    return {"layout": "moved" if move_chair else "original", "source_sha256": asset["source"]["sha256"],
            "gate_xy_m": gate, "front_y_m": front, "floor_z_m": floor, "original_center_xy_m": original,
            "chair_center_xy_m": center, "delta_m": delta, "footprint_bounds_m": footprint,
            "chair_foot_z_m": chair_bounds["min"][2], "handle_to_chair_z_gap_m": height_gap,
            "reference_static_check": {k: static[k] for k in ("step", "solid_relation", "solid_reason")},
            "sweep_input": sweep_args, "independent_section_check": check}


def check_layout(session, layout):
    sweep_args = layout["sweep_input"]
    check = layout["independent_section_check"]
    reference = sweep_args["reference_angle_deg"]
    limited = None
    if layout["layout"] == "moved":
        limited = call(session, "motion-check-rotation", **sweep_args, feature_budget=1)
        assert not limited["complete"] and limited["unresolved_intervals_deg"]
        assert limited["first_contact_deg"] is None
    sweep = call(session, "motion-check-rotation", **sweep_args)
    assert sweep["complete"] and not sweep["unresolved_intervals_deg"]
    intervals = sweep["overlap_intervals_deg"]
    if check["boundary_angles_deg"]:
        span, = intervals
        calculated = [span["start_deg"], span["end_deg"]]
        assert not span["include_start"] and not span["include_end"]
        assert abs(sweep["first_contact_deg"] - calculated[0]) < 1e-6
        assert max(abs(x - y) for x, y in zip(calculated, check["boundary_angles_deg"])) < 0.01
    else:
        assert not intervals and sweep["first_contact_deg"] is None
    reference_inside = any(span["start_deg"] < reference < span["end_deg"] for span in intervals)
    assert layout["reference_static_check"]["solid_relation"] == ("overlap" if reference_inside else "disjoint")
    leaves = [inspect_witness(session, body, layout["reference_static_check"]["step"])
              for body in sweep["surface_traversal"] if body.get("witness_cells")]
    return {**layout, "low_budget_control": limited, "sweep": sweep, "leaf_readback": leaves}


def inspect_witness(session, body, step):
    witness = body["witness_cells"][0]
    part = {"branch": "main", "step": step, "entity_id": body["entity_id"], "part_id": body["part_id"]}
    depth, morton = witness["depth"], witness["morton"]
    path = []
    for level in range(depth):
        parent = morton >> (3 * (depth - level))
        children = call(session, "geometry-observe-cells", **part, depth=level, morton=parent, levels=1)
        child = morton >> (3 * (depth - level - 1))
        assert children["complete"] and children["asset_ref"] == body["asset_ref"]
        cell = next(c for c in children["cells"] if c["depth"] == level + 1 and c["morton"] == child)
        path.append({k: cell[k] for k in ("depth", "morton", "size_m", "state")})
    patches = []
    offset = 0
    while offset is not None:
        page = call(session, "geometry-read-cell-surface", **part, depth=depth, morton=morton, offset=offset)
        assert page["asset_ref"] == body["asset_ref"] and page["evidence"]["patch_coverage"] == "complete_for_source_mesh"
        patches.extend(page["patches"])
        offset = page["next_offset"]
    patch = next(p for p in patches if p["face_id"] == witness["source_face_id"] and p["dimension"] == 2)
    return {"path": path, "patch": patch, "patch_count": len(patches), "translation_m": page["translation_m"]}


def measure(session, move_chair):
    return check_layout(session, prepare_layout(session, move_chair))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--projects", nargs=2, metavar=("ORIGINAL_ID", "MOVED_ID"),
                        help="run on two empty projects created in the workbench, over stdio MCP")
    parser.add_argument("--url", default="http://127.0.0.1:5173", help="running workbench")
    args = parser.parse_args()
    reports = []
    for i, moved in enumerate((False, True)):
        if args.projects:
            from experiments.workbench.workbench_mcp_client import open_project
            layout_name = "moved" if moved else "original"
            project = open_project(args.url, args.projects[i], f"q08-workbench-{layout_name}",
                                   source_message="测量门轴和椅位，检查门扇与把手从 0° 到 90° 的连续碰撞",
                                   tool_profile="full")
        else:
            project = closing(Session(read_json(EMPTY_WORLD)))
        with project as session:
            if session.head != 0 or session.world["version"] != 0:
                raise ValueError("Choose a new empty project for each layout.")
            reports.append(measure(session, moved))
    print(json.dumps(reports, indent=2))
