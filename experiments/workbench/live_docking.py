"""Solve the docking demonstration in a named workbench document through its public HTTP tools."""

import argparse
from base64 import b64decode
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
from shapely import Polygon
from angrid.geometry.spatial.triangle_contact import triangle_contact

from experiments.assembly.contest_docking import FIXTURE, MOVER, measure_body_axis, section_polygons, scene_meshes
from experiments.observation.platform_recursive_document import SOURCE
from experiments.workbench.workbench_client import ProjectTools


def advance(project, name, args, prior, message):
    """Resume the same trace after an interrupted read. Check any recorded write before skipping it."""
    if project.state["head"] > prior:
        step = project.call("history_read", {"step": prior + 1, "limit": 0})["step"]
        if step["tool"] != name or any(step["args"].get(k) != v for k, v in args.items()):
            raise RuntimeError(f"Step {prior + 1} belongs to a different edit")
        return
    if project.state["head"] != prior or project.state["world_version"] != prior:
        raise RuntimeError(f"Expected world version {prior} before {name}")
    project.call(name, {**args, "base_version": prior}, message=message)


def read_leaf(project, entity, witness, step):
    address = {k: witness[k] for k in ("depth", "morton")}
    args = {"entity_id": entity, "part_id": entity, "step": step}
    cells = project.call("geometry-observe-cells", {**args, **address, "levels": 0})
    leaf, = cells["cells"]
    if leaf["state"] != "boundary" or not cells["complete"]:
        raise RuntimeError("Witness address is not a resolved boundary leaf")
    offset = 0
    while offset is not None:
        page = project.call("geometry-read-cell-surface", {**args, **address, "offset": offset})
        if page["evidence"]["patch_coverage"] != "complete_for_source_mesh":
            raise RuntimeError("Leaf lacks complete source evidence")
        for patch in page["patches"]:
            if patch["face_id"] == witness["face_id"]:
                return {**address, "size_m": leaf["size_m"], **patch}
        offset = page["next_offset"]
    raise RuntimeError("Source face missing from witness leaf")


def section_at(project, step, z):
    args = {"entity_id": MOVER, "part_id": MOVER, "step": step, "coordinate_space": "world",
            "plane_point_m": [0, 0, z], "plane_normal": [0, 0, 1]}
    return section_polygons(project.call("geometry-measure-section", args), z)


def run(project, output):
    imported = project.call("import_model", {"source_path": SOURCE, "part_ids": [MOVER, FIXTURE],
                                             "voxel_size_m": .2}, message="载入官方模型 B 的两件几何，共享同一组局部米制坐标。")
    shift = [-imported["source"]["source_to_asset"][i] for i in (3, 7, 11)]
    advance(project, "instantiate_geometry_asset", {"asset_ref": imported["asset_ref"],
            "entity_id": MOVER, "translation_m": shift}, 0, "恢复官方场景的米制位置。")
    advance(project, "geometry-extract-part", {"entity_id": MOVER, "part_id": FIXTURE,
            "new_entity_id": FIXTURE}, 1, "分离固定件，保留两件源几何和原始位置。")
    start = project.call("state_read", {"step": 2})
    entities = {e["id"]: e for e in start["world"]["entities"]}
    for entity in (MOVER, FIXTURE):
        project.call("geometry-observe-cells", {"entity_id": entity, "part_id": entity, "step": 2, "levels": 1},
                     message="从根格查看第一级子格，随后沿边界格下探。")
    survey = project.call("geometry-survey-surface-levels", {"entity_id": MOVER, "part_id": MOVER, "step": 2},
                          message="递归到底层边界格，只从带叶见证的原始顶点找高度事件和朝下的承托面。")
    if not survey["complete"] or len(survey["levels"]) < 2:
        raise RuntimeError(f"Source event levels remain undetermined: {survey['stop_reason']}")
    levels = survey["levels"]
    foot, bearing = levels[:2]
    if not bearing["negative_face_ids"]:
        raise RuntimeError("Lowest event band needs a different bearing hypothesis")
    foot_leaf = read_leaf(project, MOVER, foot["negative_witness"], 2)
    bearing_leaf = read_leaf(project, MOVER, bearing["negative_witness"], 2)
    if bearing_leaf["normal"][2] >= 0:
        raise RuntimeError("Bearing face must point down")
    lower, upper = (r["level_m"] + shift[2] for r in (foot, bearing))
    openings = project.call("geometry-analyze-recesses", {"asset_ref": entities[FIXTURE]["geometry_ref"],
                            "part_id": FIXTURE}, message="追踪槽口、侧壁、底面，并逐个回查引用的底层格。")
    pockets = openings["recesses"]
    if not openings["complete"] or not pockets:
        raise RuntimeError("Target openings lack covered source topology")
    top = openings["top_z_m"] + shift[2]
    if lower <= top:
        raise RuntimeError("High horizontal positioning lacks a vertical separation certificate")
    platform = project.call("geometry-survey-surface-levels", {"entity_id": FIXTURE, "part_id": FIXTURE,
                             "step": 2, "range_m": [openings["top_z_m"]] * 2})
    if not platform["complete"]:
        raise RuntimeError("Top plane coverage incomplete")
    plane, = platform["levels"]
    top_leaf = read_leaf(project, FIXTURE, plane["positive_witness"], 2)
    normal = np.asarray(top_leaf["normal"])
    if normal[2] < 1 - 1e-12 or set(plane["positive_face_ids"]) != set(openings["top_faces"]):
        raise RuntimeError("Platform top is not the measured upward plane")

    def axis_at(step, dz):
        heights = np.asarray([r["level_m"] + shift[2] + dz for r in levels])
        axis = measure_body_axis(heights, lambda z: section_at(project, step, z), normal)
        if axis["status"] != "measured" or axis["axis_to_normal_deg"] > 1e-5:
            raise RuntimeError("Body axis is unresolved or tilted")
        return axis

    initial_axis = axis_at(2, 0)
    sections = [section_at(project, 2, lower + t * (upper - lower)) for t in (.25, .75)]
    contours, evidence = sections[0]
    match = project.call("geometry-match-planar-landmarks", {
        "source_xy_m": [list(p.centroid.coords[0]) for p in contours],
        "target_xy_m": [[p["entrance_center_m"][i] + shift[i] for i in (0, 1)] for p in pockets],
        "rms_tolerance_m": 1e-5})
    if not match["candidates_complete"] or match["accepted_count"] != 1:
        raise RuntimeError("Pose is ambiguous or search coverage is incomplete")
    fit, = match["candidates"]
    if not fit["rotation_determined"]:
        raise RuntimeError("Yaw not determined")
    dz = float(top - upper)
    pivot = [*fit["pivot_xy_m"], upper]
    delta = fit["pivot_delta_xy_m"]
    angle = np.deg2rad(fit["rotation_deg"])
    rotation = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    pairs, regions = [], []
    for index, target in enumerate(fit["target_indices"]):
        pocket = pockets[target]
        wall_leaf = read_leaf(project, FIXTURE, pocket["boundary_leaves"]["opening_wall"], 2)
        floor_leaf = read_leaf(project, FIXTURE, pocket["boundary_leaves"]["floor"], 2)
        rim = Polygon(np.array(pocket["opening_loop_m"])[:, :2] + shift[:2])
        sides = evidence["contours"][index]["side_face_ids"]
        clearances = []
        for polygons, row in sections:
            contour, = [poly for poly, meta in zip(polygons, row["contours"]) if meta["side_face_ids"] == sides]
            moved = (np.asarray(contour.exterior.coords) - fit["pivot_xy_m"]) @ rotation.T + fit["pivot_xy_m"] + np.array(delta)
            polygon = Polygon(moved)
            if not rim.contains(polygon):
                raise RuntimeError("A selected foot section crosses its rim")
            clearances.append(rim.boundary.distance(polygon.boundary))
        bottom_gap = float(lower + dz - (pocket["floor_z_m"] + shift[2]))
        insertion = top - (lower + dz)
        if bottom_gap < 0 or insertion <= 0:
            raise RuntimeError("Paired foot fails depth or insertion check")
        pairs.append({"foot_index": index, "rim": pocket["id"], "depth_m": pocket["depth_m"],
                      "wall": wall_leaf, "floor": floor_leaf, "insertion_m": insertion,
                      "section_clearance_m": clearances, "floor_gap_m": bottom_gap})
        regions.extend([
            {"id": f"foot-{index}", "label": f"插脚 {index+1} 的侧面", "part_id": MOVER, "entity_id": MOVER,
             "face_ids": sides},
            {"id": f"rim-{index}", "label": f"插脚 {index+1} 对应槽的壁和底", "part_id": FIXTURE, "entity_id": FIXTURE,
             "face_ids": sorted(pocket["wall_face_ids"] + pocket["floor_face_ids"])},
        ])
    advance(project, "geometry-rotate", {"ids": [MOVER], "pivot_m": pivot, "axis": "z", "angle_deg": fit["rotation_deg"]},
            2, "在高位绕竖直轴旋转整件，固定件保持原始位置。")
    advance(project, "translate", {"ids": [MOVER], "unit": "m", "delta": [*delta, 0]}, 3, "在高位水平对齐三个接口。")
    sweep_args = {"moving_entity_id": MOVER, "fixed_entity_id": FIXTURE, "displacement_m": [0, 0, dz], "step": 4}
    sweep = project.call("motion-check-translation", sweep_args, message="在工程的真实高位姿态检查整段下降。")
    support = sweep.get("support_witness") or {}
    if (not sweep["complete"] or sweep["penetration"] is not False or sweep["end_support_contact"] is not True
            or sweep["first_boundary_contact_t_exact"] != "1" or support.get("moving_face_id") not in bearing["negative_face_ids"]
            or support.get("fixed_face_id") not in openings["top_faces"]):
        raise RuntimeError(f"Continuous path unresolved: {sweep}")
    # Probe the sensitivity of the fit without modifying the saved high pose.
    offset = 2 * max(max(pair["section_clearance_m"]) for pair in pairs)
    control = project.call("motion-check-translation", {**sweep_args, "start_offset_m": [offset, 0, 0]},
                           message="横向错开两个实测侧隙，在同一高位快照上复算下降。")
    advance(project, "translate", {"ids": [MOVER], "unit": "m", "delta": [0, 0, dz]}, 4,
            "沿已验证的路径下降到承托面接触。")
    final_axis = axis_at(5, dz)
    final = project.call("state_read", {"step": 5})
    current = {e["id"]: e for e in final["world"]["entities"]}
    if (current[FIXTURE] != entities[FIXTURE] or current[MOVER]["geometry_ref"] != entities[MOVER]["geometry_ref"]):
        raise RuntimeError("Source geometry or platform changed")
    # Export the actual persisted world and independently decode its two meshes.
    def export_at(step):
        result = project.call("model-export-geometry", {"entity_ids": [MOVER, FIXTURE], "surface": "source",
                              "mode": "parts", "verify_mesh": True, "step": step})
        raw = b64decode(result["content_base64"], validate=True)
        return raw, scene_meshes(raw)

    _, original = export_at(2)
    raw, posed = export_at(5)
    export_step = project.state["head"]
    if export_step != 5:
        head = project.call("state_read", {"step": export_step})
        for entity in head["world"]["entities"]:
            prior = current[entity["id"]]
            if any(entity.get(field) != prior.get(field) for field in ("translation_m", "rotation_axes", "parent_id")):
                raise RuntimeError("Current poses differ from the verified docking step")
        head_bytes, head_meshes = export_at(export_step)
        if any(not np.array_equal(posed[name].triangles, head_meshes[name].triangles) for name in posed):
            raise RuntimeError("Current project geometry differs from the verified docking step")
        raw, posed = head_bytes, head_meshes
    before = original[MOVER].triangles.copy()
    before[:, :, :2] = (before[:, :, :2] - pivot[:2]) @ rotation.T + pivot[:2] + np.array(delta)
    before[:, :, 2] += dz
    deviation = float(np.max(np.linalg.norm(posed[MOVER].triangles - before, axis=2)))
    if deviation > .001 or not np.array_equal(posed[FIXTURE].triangles, original[FIXTURE].triangles):
        raise RuntimeError("Exported model differs from the intended rigid motion")
    triangles = [posed[entity].triangles[support[field]] for entity, field in
                 ((MOVER, "moving_face_id"), (FIXTURE, "fixed_face_id"))]
    exact = [tuple(tuple(map(Fraction, point)) for point in triangle) for triangle in triangles]
    dimension, contact, _ = triangle_contact(*exact)
    if dimension != 2:
        raise RuntimeError("Exported GLB lost positive-area support contact")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(raw)
    regions.append({"id": "support", "label": "底部承托面", "part_id": MOVER, "entity_id": MOVER,
                    "face_ids": bearing["negative_face_ids"]})
    stats = {k:survey[k] for k in ("visited_cells", "boundary_leaves", "distinct_candidate_faces",
                                    "witnessed_source_vertices")}
    report = {"verdict": "pass", "step": export_step, "docking_step": 5, "surface_regions": regions,
              "surface_event_search": stats, "event_level_count": len(levels),
              "support_leaf": bearing_leaf, "tip_leaf": foot_leaf, "top_leaf": top_leaf,
              "sections": [x[1] for x in sections], "initial_axis": initial_axis, "final_axis": final_axis,
              "candidate_fit": fit, "searched_permutations": match["permutations_tested"], "pairs": pairs,
              "horizontal_distance_m": float(np.linalg.norm(delta)), "dz_m": dz, "path": sweep,
              "export_contact": {"dimension": dimension, "polygon_m": [list(map(float, p)) for p in contact]},
              "offset_control": {"offset_x_m": offset, "penetration": control["penetration"],
                                 "first_contact_t": control["first_boundary_contact_t"],
                                 "witness": control["penetration_witness"]},
              "export_sha256": sha256(raw).hexdigest(), "export_vertex_deviation_m": deviation}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document_id")
    parser.add_argument("--url", default="http://127.0.0.1:5173")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    out = args.output or Path(".angrid/previews") / f"{args.document_id}-docked.glb"
    project = ProjectTools(args.url, args.document_id, f"docking-{args.document_id[:12]}")
    result = run(project, out)
    stored = project.call("project-list-findings")
    call_ids = [key for row in stored["findings"] if row["id"] == "docking" for key in row["evidence_call_ids"]]
    call_ids.extend(key for name, key in project.executions if name in (
        "geometry-survey-surface-levels", "geometry-analyze-recesses", "geometry-match-planar-landmarks",
        "motion-check-translation", "model-export-geometry"))
    call_ids = list(dict.fromkeys(call_ids))[-256:]
    fit = result["candidate_fit"]
    summary = (f"3 个插脚全部入槽。绕竖轴转 {fit['rotation_deg']:.6f}°，高位水平移动 "
               f"{result['horizontal_distance_m']:.6f} m，再下降 {-result['dz_m']:.6f} m。"
               "整段无穿入，首次边界接触在终点，承托面有正面积接触。")
    out.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")
    project.call("project-save-finding", {"id": "docking", "title": "三脚与三槽对接通过",
                 "summary": summary, "details": result, "evidence_call_ids": call_ids})
    print(summary)
    print(out.resolve(), result["surface_event_search"], result["export_vertex_deviation_m"])


if __name__ == "__main__":
    main()
