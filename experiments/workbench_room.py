"""Run geometry-only observation and score a separately frozen submission inside a live project."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
from shapely import get_parts, polygonize
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from .anonymous_scene import PART, observe_tool_session
from .contest_room_witnesses import boundary_witness


LABEL = {"floor": "地板", "wall": "墙体", "chair": "椅子", "door_leaf": "门扇", "door_jamb": "门框立柱",
         "door_header": "门框横梁", "door_handle": "门把手", "window_frame": "窗框", "window_pane": "窗片",
         "picture_frame": "画框", "picture_panel": "画芯", "unknown": "未知"}
ENTITY = "scene"


def collect(project, source_path):
    imported = project.call("import_model", {"source_path": source_path, "voxel_size_m": .25},
                            message="导入只含匿名源三角的房间副本，以 0.25 m 建初始树")
    asset = imported["asset_ref"]
    snapshot = project.call("state_read")
    existing = next((e for e in snapshot["world"]["entities"] if e["id"] == ENTITY), None)
    if existing is None:
        project.call("instantiate_geometry_asset", {"entity_id": ENTITY, "asset_ref": asset,
                     "base_version": project.state["world_version"], "translation_m": [0, 0, 0]},
                     message="将匿名几何放入同一工作台工程，资产局部与工程坐标重合")
    elif existing["geometry_ref"] != asset or existing["translation_m"] != [0, 0, 0] or existing.get("rotation_axes"):
        raise ValueError("the existing entity is not the same untransformed anonymous input")

    def call(name, **args):
        return project.call(name, args, message="从持久八叉树读取几何候选，分页记录匿名面号及坐标")

    return observe_tool_session(call, asset, imported["source"]["sha256"], imported["source"]["source_to_asset"],
                                imported["voxel_size_m"], include_triangles=True)


def face_table(observation):
    faces = np.empty((observation["face_count"], 3, 3))
    for component in observation["components"]:
        faces[component["face_ids"]] = component["triangles_m"]
    return faces


def geometric_checks(project, prediction, observation):
    faces = face_table(observation)
    regions = {r["id"]: r for r in prediction["regions"]}
    groups = {g["category"]: g for g in prediction["groups"]}
    arguments = {"entity_id": ENTITY, "part_ids": [PART]}

    def role(category):
        return next(r for r in regions.values() if r["category"] == category)

    def project_region(region, normal, message, clip=None):
        options = {"clip_polygon_uv_m": clip} if clip is not None else {}
        return project.call("geometry-measure-projection", {**arguments, "face_ids": region["face_ids"],
                            "plane_normal": normal, **options}, message=message)

    def confirm_leaf(region, seed):
        target = faces[seed].mean(axis=0)
        def read(name, **args):
            return project.call(name, args, message=f"从根递归到 {region['id']} 的边界叶，读取裁剪源面")
        leaf = boundary_witness(read, target)
        if seed not in leaf["face_ids"] or leaf.get("patch_coverage") != "complete_for_source_mesh":
            raise ValueError(f"boundary leaf lacks complete corroboration of source face {seed}")
        return {**leaf, "seed_face_id": seed, "point_m": target.tolist()}

    witnesses = {}
    for category, panel in (("window", "window_pane"), ("picture", "picture_panel"), ("door", "door_leaf")):
        group = groups[category]
        wall = regions[group["host"]]
        vertices = faces[wall["face_ids"]].reshape(-1, 3)
        # The fitted anonymous walls in this trial are aligned with a world axis.
        normal = np.eye(3)[np.argmin(np.ptp(vertices, axis=0))].tolist()
        if category == "door":
            jambs = [r for r in regions.values() if r["host"] == group["id"] and r["category"] == "door_jamb"]
            rails = [project_region(j, normal, "沿候选墙法向读取门框两立柱的投影")
                     for j in jambs]
            if len(rails) != 2:
                raise ValueError("need both jambs to define the candidate doorway")
            bounds = [r["covered_regions"][0]["bounds_uv_m"] for r in rails]
            intervals = [(np.array(b["min"]), np.array(b["max"])) for b in bounds]
            lo = np.maximum(intervals[0][0], intervals[1][0])
            hi = np.minimum(intervals[0][1], intervals[1][1])
            if np.sum(lo > hi) != 1:
                raise ValueError("could not bracket a doorway between jamb projections")
            lo, hi = np.minimum(lo, hi), np.maximum(lo, hi)
        else:
            target = project_region(role(panel), normal, "由框中面板的实际投影确定框内检查域")
            bounds = target["covered_regions"][0]["bounds_uv_m"]
            lo, hi = np.array(bounds["min"]), np.array(bounds["max"])
        inset = (hi - lo) * .06
        a, b = lo + inset, hi - inset
        clip = [[a[0], a[1]], [b[0], a[1]], [b[0], b[1]], [a[0], b[1]]]
        proof = project_region(wall, normal, "限定宿主墙的匿名面，检查整个墙厚内有无覆盖", clip)
        witnesses[category] = {k: proof[k] for k in ("source_complete", "domain_area_m2", "projected_area_m2",
                                                     "uncovered_area_m2", "axis_u", "axis_v", "traversal")}
        witnesses[category]["host"] = wall["id"]
        wall_face_ids = set(wall["face_ids"])
        chosen = next(f for f in wall_face_ids if np.linalg.norm(np.cross(
            faces[f][1] - faces[f][0], faces[f][2] - faces[f][0])) > 1e-8)
        witnesses[category]["leaf"] = confirm_leaf(wall, chosen)

    chair, floor = role("chair"), role("floor")
    chair_ids = set(chair["face_ids"])
    sections = []
    levels = np.unique(np.round(faces[chair["face_ids"], :, 2].ravel(), 5))
    for lower, upper in zip(levels, levels[1:]):
        if upper - lower < .02:
            continue
        z = float((lower + upper) / 2)
        section = project.call("geometry-measure-section", {"entity_id": ENTITY, "part_id": PART,
                               "plane_point_m": [0, 0, z], "plane_normal": [0, 0, 1]},
                               message="按匿名候选自身的顶点事件高度检验腿、座面与靠背截面")
        lines = [LineString([p[:2] for p in edge["points_m"]]) for edge in section["segments"]
                 if chair_ids.intersection(edge["face_ids"])]
        sections.append({"height_m": z, "loops": len(get_parts(polygonize(lines))),
                         "visited_nodes": section["visited_nodes"], "triangles_tested": section["triangles_tested"]})
    def footprint(region):
        result = project_region(region, [0, 0, 1], "将全部区域投影至地板平面，以并集检验房间归属")
        return unary_union([Polygon(r["exterior_uv_m"], r["holes_uv_m"]) for r in result["covered_regions"]])
    floor_projection, chair_projection = footprint(floor), footprint(chair)
    chair_surfaces = faces[chair["face_ids"]]
    horizontal = np.ptp(chair_surfaces[:, :, 2], axis=1) < 1e-6
    horizontal_ids = np.asarray(chair["face_ids"])[horizontal]
    heights = chair_surfaces[horizontal, 0, 2]
    areas = np.linalg.norm(np.cross(chair_surfaces[horizontal, 1] - chair_surfaces[horizontal, 0],
                                    chair_surfaces[horizontal, 2] - chair_surfaces[horizontal, 0]), axis=1)
    seeds = [int(horizontal_ids[i]) for i in (heights.argmin(), areas.argmax(), heights.argmax())]
    return {"wall_probes": witnesses, "chair_sections": sections,
            "chair_leaf_samples": [confirm_leaf(chair, seed) for seed in dict.fromkeys(seeds)],
            "floor_covers_chair": floor_projection.covers(chair_projection),
            "floor_margin_m": floor_projection.boundary.distance(chair_projection)}


def submit(project, observation, prediction_path, frozen_sha, private_path):
    from .verify_room_predictions import MODELS, verify

    data = prediction_path.read_bytes()
    if sha256(data).hexdigest() != frozen_sha:
        raise ValueError("submission hash differs from its prior frozen digest")
    prediction = json.loads(data)
    if prediction["anonymous_sha256"] != observation["anonymous_sha256"]:
        raise ValueError("submission and live observation refer to different inputs")
    snapshot = project.call("state_read")
    entity = next(e for e in snapshot["world"]["entities"] if e["id"] == ENTITY)
    if entity["geometry_ref"] != observation["asset_ref"] or entity["translation_m"] != [0, 0, 0] or entity.get("rotation_axes"):
        raise ValueError("project geometry changed after observing")
    checks = geometric_checks(project, prediction, observation)
    # Only the verifier opens the private face map, after the prediction digest
    # and the observer's geometric evidence have both been bound to this input.
    key = json.loads(private_path.read_bytes())
    original = MODELS / "GLTF/AI_Geometry_Input.glb"
    if key["source_sha256"] != sha256(original.read_bytes()).hexdigest():
        raise ValueError("private map belongs to a different source model")
    score = verify(prediction, key, (MODELS / "IFC/AI_Geometry_Input.ifc").read_text(encoding="utf8"))
    scores = score["scores"]
    hits, total = scores["exact_labeled_regions"]
    hosts, expected = scores["required_hosts_with_evidence"]
    surface_regions = [{"id": r["id"], "label": f"{LABEL.get(r['category'], r['category'])} {r['id']} → {r['host']}",
                        "host": r["host"], "category": r["category"], "entity_id": ENTITY, "part_id": PART,
                        "face_ids": r["face_ids"]} for r in prediction["regions"]]
    details = {"surface_regions": surface_regions, "groups": prediction["groups"], "geometry_checks": checks,
               "prediction_sha256": frozen_sha, "asset_ref": observation["asset_ref"],
               "anonymous_sha256": observation["anonymous_sha256"], "scores": scores,
               "unclaimed_faces": score["unclaimed_faces"], "multiply_claimed_faces": score["multiply_claimed_faces"]}
    evidence_ids = [i for name, i in project.executions if name in ("geometry-read-cell-surface",
                    "geometry-measure-section", "geometry-measure-projection") and i]
    summary = (f"匿名房间共 {score['faces']} 张源面。区域及类别 {hits}/{total} 与独立参考吻合，"
               f"题目要求的宿主关系 {hosts}/{expected}。椅子占地的边缘余量 {checks['floor_margin_m']:.3f} m。")
    project.call("project-save-finding", {"id": "room-geometry", "title": "匿名房间识别与归属",
                 "summary": summary, "details": details, "evidence_call_ids": evidence_ids},
                 message="保存冻结分区、宿主、叶内见证、投影检查和独立评分")
    return {"summary": summary, "details": details, "score": score}


def main():
    from .workbench_client import ProjectTools
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document")
    parser.add_argument("--url", default="http://127.0.0.1:5173")
    commands = parser.add_subparsers(dest="operation", required=True)
    observe = commands.add_parser("observe")
    observe.add_argument("source_path")
    observe.add_argument("output", type=Path)
    check = commands.add_parser("verify")
    for name in ("observation", "prediction", "private", "output"):
        check.add_argument(name, type=Path)
    check.add_argument("--frozen-sha", required=True)
    args = parser.parse_args()
    project = ProjectTools(args.url, args.document, "q09-geometry-live")
    if args.operation == "observe":
        result = collect(project, args.source_path)
    else:
        result = submit(project, json.loads(args.observation.read_bytes()), args.prediction,
                        args.frozen_sha, args.private)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
