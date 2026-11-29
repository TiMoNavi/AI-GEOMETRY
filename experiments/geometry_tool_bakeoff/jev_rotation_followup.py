"""Compare local and optional live Jev observation choices on frozen Q08 poses."""

import argparse
from contextlib import closing
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from time import perf_counter

from shapely.affinity import rotate
from shapely.geometry import Polygon, box

from angrid.application.session import Session


ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "competition/angrid-run-20261129/题08-连续开门碰撞检查/结果"
PROJECT = RESULTS / "题08-连续开门碰撞检查-运行结果.angrid"
TRACE = RESULTS / "工具调用.json"


def dispatch(session, name, args):
    start = perf_counter()
    reply = session.invoke(name, args, expected_revision=session.revision)
    elapsed = round(1000 * (perf_counter() - start), 2)
    if reply["status"] != "ok":
        raise RuntimeError((name, reply.get("error", reply["status"])))
    return reply["result"], elapsed


def pose(session, case, archived_args):
    args = dict(archived_args)
    if case == "original":
        args.update(branch="main", step=2)
    elif case == "moved":
        args.update(branch="branch-1", step=3)
    else:
        dispatch(session, "history_undo", {})
        assert (session.branch, session.head) == ("branch-1", 3)
        asset, _ = dispatch(session, "geometry-create-plate", {
            "width_m": .32, "depth_m": .42, "thickness_m": .08, "voxel_size_m": .02})
        dispatch(session, "instantiate_geometry_asset", {
            "base_version": session.world["version"], "asset_ref": asset["asset_ref"],
            "entity_id": "test-block", "translation_m": [4.95, -1.32, .38]})
        args.update(branch=session.branch, step=session.head,
                    obstacles=[{"entity_id": "test-block", "part_id": "plate"}])
    return args


def next_section(survey, target):
    # Both fixed objects in this experiment are upright. Convert local height to world z.
    assert survey["axis"] == "z" and survey["coordinate_space"] == "asset_local"
    for low, high in zip(survey["levels"], survey["levels"][1:]):
        if low["negative_face_ids"] and high["positive_face_ids"]:
            middle = (low["level_m"] + high["level_m"]) / 2
            return {**target, "coordinate_space": "world", "plane_normal": [0, 0, 1],
                    "plane_point_m": [0, 0, survey["translation_m"][2] + middle]}
    return None


def material_polygon(section):
    if (section["complete_for_section"] and section["area_status"] == "determined"
            and section["closed_mesh"] and section["contours"]
            and all(loop["closed"] for loop in section["contours"])):
        material = Polygon()
        for loop in section["contours"]:
            material = material.symmetric_difference(Polygon([p[:2] for p in loop["points_m"]]))
        return material
    return None


def slice_transitions(moving, fixed, hinge):
    # This is evidence on one plane only. Finite-angle sampling can miss thin angular intervals.
    def overlaps(angle):
        return rotate(moving, -angle, origin=hinge).intersection(fixed).area > 0

    events = []
    previous = overlaps(0)
    for upper in range(1, 91):
        state = overlaps(upper)
        if state != previous:
            lo, hi = upper - 1, upper
            while hi - lo > .00001:
                middle = (hi + lo) / 2
                if overlaps(middle) == previous:
                    lo = middle
                else:
                    hi = middle
            events.append({"inside_after": state, "bracket_deg": [lo, hi]})
        previous = state
    return events


def score_section(session, section, target, args, moving):
    # Offline evaluation only. No bounds or certified reference angles enter either decision.
    bounds, _ = dispatch(session, "query_entity_bounds", target)
    fixed = bounds["source_geometry_bounds_world_m"]
    rectangle = box(*fixed["min"][:2], *fixed["max"][:2])
    summary = {"height_world_m": section["plane_point_m"][2],
               "complete": section["complete_for_section"], "area_status": section["area_status"],
               "area_m2": section["section_area_m2"], "contour_count": len(section["contours"]),
               "whole_xy_box_area_m2": rectangle.area, "covers_whole_xy_box": False}
    material = material_polygon(section)
    if material is not None:
        difference = material.symmetric_difference(rectangle).area
        summary.update(box_difference_area_m2=difference, covers_whole_xy_box=difference <= 1e-9)
        door, _ = dispatch(session, "geometry-measure-section", {
            "branch": target["branch"], "step": target["step"], "entity_id": moving["entity_id"],
            "part_id": moving["part_id"], "surface_policy": "indexed_only", "coordinate_space": "world",
            "plane_point_m": section["plane_point_m"], "plane_normal": section["plane_normal"]})
        door_polygon = material_polygon(door)
        if door_polygon is not None:
            assert args["axis"] == [0, 0, -1] and args["angle_range_deg"] == [0, 90]
            summary["sampled_slice_transitions"] = slice_transitions(door_polygon, material, args["pivot_m"][:2])
    return summary


def run(session, args, strategy):
    routing = "local" if strategy == "fixed_midpoint" else strategy
    sweep, sweep_time = dispatch(session, "motion-check-rotation", {**args, "followup_strategy": routing})
    followup = sweep["followup"]
    calls = [{"name": "motion-check-rotation", "elapsed_ms": sweep_time}]
    row = {"complete": sweep["complete"], "first_contact_deg": sweep["first_contact_deg"],
           "unresolved_intervals_deg": sweep["unresolved_intervals_deg"],
           "pair_reasons": [p.get("stop_reason") for p in sweep["pairs"]],
           "indexed_faces_read": sweep["indexed_faces_read"], "branch": sweep["branch"], "step": sweep["step"],
           "followup": followup, "calls": calls, "total_ms": sweep_time}
    if followup["status"] != "proposed":
        return row

    if strategy == "fixed_midpoint":
        assert "measure_axial_section" in followup["available_actions"]
        fixed = followup["pair"]["obstacle"]
        low, high = followup["shared_axial_range_m"]
        midpoint = low / 2 + high / 2
        position = [p + midpoint * n for p, n in zip(sweep["pivot_m"], sweep["axis"])]
        action = {"name": "geometry-measure-section", "arguments": {
            "branch": sweep["branch"], "step": sweep["step"], "entity_id": fixed["entity_id"],
            "part_id": fixed["part_id"], "surface_policy": "indexed_only", "coordinate_space": "world",
            "plane_normal": sweep["axis"], "plane_point_m": position}}
        row["followup"] = {"status": "proposed", "strategy_used": strategy,
                           "selected_action": "measure_axial_section", "next_call": action}
    else:
        action = followup["next_call"]
    result, elapsed = dispatch(session, action["name"], action["arguments"])
    calls.append({"name": action["name"], "elapsed_ms": elapsed})
    target = {key: action["arguments"][key] for key in ("branch", "step", "entity_id", "part_id")}
    section = None
    if action["name"] == "geometry-measure-section":
        section = result
    elif action["name"] == "geometry-survey-surface-levels":
        row["surface_survey"] = {"complete": result["complete"], "level_count": len(result["levels"]),
                                 "levels_local_m": [level["level_m"] for level in result["levels"]]}
        section_args = next_section(result, {**target, "surface_policy": "indexed_only"}) if result["complete"] else None
        if section_args:
            section, elapsed = dispatch(session, "geometry-measure-section", section_args)
            calls.append({"name": "geometry-measure-section", "elapsed_ms": elapsed})
    else:
        raise AssertionError(action["name"])
    if section is not None:
        row["section"] = score_section(session, section, target, args, followup["pair"]["moving"])
    row["total_ms"] = round(sum(c["elapsed_ms"] for c in calls), 2)
    return row


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", help="Also exercise production Jev on each unresolved case")
    cli.add_argument("--out", type=Path, required=True)
    options = cli.parse_args()
    archive = json.loads(TRACE.read_text(encoding="utf-8"))
    args = next(call["args"] for call in archive if call["id"] == 162)
    strategies = ["local", "jev"] if options.live else ["local"]
    rows = {}
    with TemporaryDirectory(prefix="angrid-q08-followup-") as temporary:
        for case in ("original", "moved", "replacement_plate"):
            rows[case] = {}
            arms = strategies if case == "original" else [*strategies, "fixed_midpoint"]
            for strategy in arms:
                project = Path(temporary) / f"{case}-{strategy}.angrid"
                copyfile(PROJECT, project)
                with closing(Session.from_record(None, db_path=project)) as session:
                    row = run(session, pose(session, case, args), strategy)
                rows[case][strategy] = row
                print(case, strategy, row["followup"]["strategy_used"], row["followup"].get("selected_action"),
                      row.get("section", {}).get("covers_whole_xy_box"), row["total_ms"], flush=True)
            for strategy in arms[1:]:
                for key in ("complete", "first_contact_deg", "unresolved_intervals_deg", "pair_reasons",
                            "indexed_faces_read", "step", "branch"):
                    assert rows[case]["local"][key] == rows[case][strategy][key], (case, strategy, key)
            if options.live:
                offered = rows[case]["local"]["followup"].get("available_actions")
                assert offered == rows[case]["jev"]["followup"].get("available_actions")

    acceptance = json.loads((ROOT / "outputs/task08-acceptance/report.json").read_text(encoding="utf-8"))
    reference = {key: {"event_angles_deg": [event["source_event_deg"] for event in layout["event_brackets"]],
                       "display_deg": [event["display_deg"] for event in layout["event_brackets"]]}
                 for key, layout in acceptance["source_layouts"].items()}
    report = {
        "input_project": str(PROJECT.relative_to(ROOT).as_posix()), "sweep_args_from_call": 162,
        "reference_source": "outputs/task08-acceptance/report.json", "archived_verification": reference,
        "method": "One fresh copy per arm and case. Same indexed sweep, candidate actions and next-query budget. "
                  "A survey may use a second observation to section the first adjacent downward/upward face levels. "
                  "Section success is a complete closed cut covering the whole obstacle XY box within 1e-9 m2. "
                  "Offline scoring also slices the moving member at the chosen height, samples both polygons at "
                  "one-degree increments and bisects detected area transitions to .00001 degrees. This tests "
                  "the chosen plane; sub-grid intervals may be missed. These floating-point brackets refer to "
                  "the returned 2D contours only, and are not conservative enclosures of full 3D contact events. "
                  "Latency includes public sweep/routing/observations, excludes setup and offline scoring "
                  "(bounds, the moving member's check section, and polygon calculations). "
                  "Indexed sweep and routing execute together. The fixed_midpoint control always takes the "
                  "offered central plane without the level survey or a remote request. One timing per arm "
                  "with fresh project copies; interpreter and OS caches may be warm. Replacement plate has "
                  "no archived motion answer. "
                  "A single section cannot certify all contact angles or the whole motion.",
        "plate": {"dimensions_m": [.32, .42, .08], "translation_m": [4.95, -1.32, .38]},
        "cases": rows}
    options.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
