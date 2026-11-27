"""Measure competition room C at its original pose and after the official pivot rotation."""

import argparse
from base64 import b64decode
from io import BytesIO
import json

import numpy as np
import trimesh
from shapely import Polygon, box
from shapely.ops import unary_union

from .live_docking import advance
from .workbench_client import ProjectTools


PARTS = ["C001", "C002", "C003", "C004", "C005", "C006", "C007", "C011",
         "C012", "C020", "C021", "C030", "C031", "C040"]
TARGETS = [("门扇", "C011"), ("窗框", "C020"), ("画框", "C030")]


def measure(project, step, angle_tool):
    snap = {"step": step, "branch": "main"}

    def call(name, args, reason):
        return project.call(name, {**snap, **args}, message=reason)

    def projection(part, origin, normal, reason):
        result = call("geometry-measure-projection", {"entity_id": "room", "part_ids": [part],
                      "plane_point_m": list(origin), "plane_normal": list(normal)}, reason)
        if not result["source_complete"]:
            raise ValueError("投影缺少源面覆盖")
        polygon = unary_union([Polygon(item["exterior_uv_m"], item["holes_uv_m"])
                               for item in result["covered_regions"]])
        basis = np.array([result["axis_u"], result["axis_v"]])
        return polygon, basis

    entity = call("geometry-list-children", {}, "读取当前房间的世界位姿，将叶格的局部见证转换到文件场景。")["children"][0]
    axes = entity.get("world_rotation_axes", [1, 2, 3])
    rotation = (np.array([np.sign(i) * np.eye(3)[abs(i)-1] for i in axes])
                if isinstance(axes[0], int) else np.array(axes))
    shift = np.array(entity["world_translation_m"])
    source = call("model-export-geometry", {"entity_ids": ["room"], "mode": "parts", "surface": "source"},
                  "导出本步所有部件的源三角面，以宽面中心为种子，再沿八叉树寻找实际裁剪面片。")
    scene = trimesh.load_scene(BytesIO(b64decode(source["content_base64"])), file_type="glb", process=False)
    meshes = {}
    for part in PARTS:
        transform, key = scene.graph[part]
        mesh = scene.geometry[key].copy()
        mesh.apply_transform(transform)
        mesh.vertices = mesh.vertices[:, [0, 2, 1]] * [1, -1, 1]
        meshes[part] = mesh
    floor_center = meshes["C001"].bounds.mean(axis=0)
    leaves = {}

    def plane(part, towards):
        mesh = meshes[part]
        areas = mesh.area_faces.copy()
        if towards is not None:
            areas[mesh.face_normals @ towards <= 0] = 0
        face = int(areas.argmax())
        local = rotation.T @ (mesh.triangles_center[face] - shift)
        common = {"entity_id": "room", "part_id": part}
        addr = {"depth": 0, "morton": 0}
        path = []
        while True:
            r = call("geometry-observe-cells", {**common, **addr, "levels": 1, "max_nodes": 9},
                     f"沿 {part} 的宽面中心逐层展开，寻找能回读源面的最细存储格。")
            if not r["complete"]:
                raise ValueError("叶格路径未完整读取")
            node = next(item for item in reversed(r["cells"]) if
                        np.all(local >= item["bounds_m"]["min"]) and np.all(local < item["bounds_m"]["max"]))
            addr = {key: node[key] for key in ("depth", "morton")}
            path.append({**addr, "cell_size_m": node["size_m"]})
            if node["state"] != "mixed":
                break
        if node["state"] != "boundary":
            raise ValueError(f"{part} 宽面种子不在边界叶")
        offset, patch = 0, None
        while offset is not None and patch is None:
            page = call("geometry-read-cell-surface", {**common, **addr, "offset": offset},
                        f"读取 {part} 最细叶的裁剪多边形，第 {face} 张源面用作平面见证。")
            if page["evidence"]["patch_coverage"] != "complete_for_source_mesh":
                raise ValueError("裁剪源面覆盖不完整")
            patch = next((p for p in page["patches"] if p["face_id"] == face and p["dimension"] == 2), None)
            offset = page["next_offset"]
        if patch is None:
            raise ValueError("无法在叶格内核对指定的宽面")
        normal = rotation @ patch["normal"]
        leaves[part] = {"ref": {**common, **addr, "face_id": face}, "path": path,
                        "normal_world": normal.tolist(), "vertices_local_m": patch["vertices_m"]}
        return normal, rotation @ patch["vertices_m"][0] + shift

    up, floor_point = plane("C001", np.array([0, 0, 1]))
    right, inner_wall_point = plane("C002", floor_center - meshes["C002"].bounds.mean(axis=0))
    inward_back, _ = plane("C003", floor_center - meshes["C003"].bounds.mean(axis=0))
    back = -inward_back
    door_normal, _ = plane("C011", None)
    if not np.allclose(np.cross(right, back), up):
        raise ValueError("从地板和墙体重建的参考系不满足右手关系")
    floor_xy, floor_basis = projection("C001", floor_point, up, "投影整个地板，从左右、前后轴的最小边界定位前左角。")
    floor_xyz = np.asarray(floor_xy.exterior.coords) @ floor_basis + floor_point
    room_basis = np.array([right, back, up])
    pivot = (floor_xyz @ room_basis.T).min(axis=0) @ room_basis
    wall_center = meshes["C002"].bounds.mean(axis=0)
    wall_poly, wall_basis = projection("C002", wall_center, right,
        "沿左墙厚度方向投影整墙，用墙体外矩形扣除材料投影，定位通到底的门洞。")
    opening = box(*wall_poly.bounds).difference(wall_poly)
    if opening.geom_type != "Polygon" or opening.area <= 0:
        raise ValueError("无法唯一确定墙体开口")
    jamb_center = wall_center + np.asarray(opening.centroid.coords[0]) @ wall_basis
    door = jamb_center - up * ((jamb_center - floor_point) @ up)
    inner_door = door + right * ((inner_wall_point - door) @ right)
    chair_poly, chair_basis = projection("C040", floor_point, up,
        "将整椅投影到地板，在随房间旋转的坐标系中取占地外接矩形中心。")
    chair_xyz = np.asarray(chair_poly.exterior.coords) @ chair_basis + floor_point
    chair_room = chair_xyz @ room_basis.T
    chair = (chair_room.min(axis=0) + chair_room.max(axis=0)) / 2 @ room_basis
    distances = []
    for name, part in TARGETS:
        result = call("query_entity_relation", {"entity_a_id": "room", "entity_b_id": "room", "part_a_id": "C040",
                      "part_b_id": part, "query_options": {"source_policy": "source_surface", "epsilon_m": 1e-6,
                      "max_cells": 100000, "triangle_budget": 100000}},
                      f"以递归格对的距离下界筛选候选，测整椅到{name}的源面距离，保留两处最近点。")
        if result["distance_interval_m"][1] - result["distance_interval_m"][0] > 1e-6:
            raise ValueError("距离区间宽度超过一微米")
        distances.append({"target": name, "part_id": part, **{k: result[k] for k in (
            "distance_interval_m", "distance_exact", "visited_pairs", "triangle_pairs_tested", "evidence")}})
    args = {"surface_a": leaves["C011"]["ref"], "surface_b": leaves["C002"]["ref"]}
    angle = float(np.degrees(np.arccos(np.clip(abs(door_normal @ right), 0, 1))))
    measured = None
    if angle_tool:
        measured = call("geometry-measure-plane-angle", args, "复核门扇宽面和左墙宽面的叶内裁剪面，测两平面的较小夹角。")
        if not np.isclose(angle, measured["angle_deg"], atol=1e-8):
            raise ValueError("两种角度测法不一致")
    return {"step": step, "frame": {"pivot_m": pivot.tolist(), "right_back_up": room_basis.tolist()},
            "leaf_witnesses": leaves, "door_opening_area_m2": opening.area,
            "opening_center_floor_m": door.tolist(), "chair_footprint_center_m": chair.tolist(),
            "opening_center_definition": "墙体贯通开口的墙厚中面中心投影到地板；另列室内墙面的洞口底边中点。",
            "opening_center_room_side_m": inner_door.tolist(),
            "offset_from_room_side_in_room_m": ((chair-inner_door) @ room_basis.T).tolist(),
            "chair_footprint_area_m2": chair_poly.area, "offset_in_room_m": ((chair-door) @ room_basis.T).tolist(),
            "bounds_centers_world_m": {part: mesh.bounds.mean(axis=0).tolist() for part, mesh in meshes.items()},
            "surface_distances": distances, "door_wall_angle_deg": angle,
            "plane_angle_receipt": measured}


def run(project):
    imported = project.call("import_model", {"part_ids": PARTS, "source_path": "GLTF/AI_Geometry_Input.glb",
                            "voxel_size_m": .25}, message="导入模型 C 的 14 个部件，保存 0.25 米体素八叉树与源面。")
    shift = [-imported["source"]["source_to_asset"][i] for i in (3, 7, 11)]
    advance(project, "instantiate_geometry_asset", {"entity_id": "room", "asset_ref": imported["asset_ref"],
            "translation_m": shift}, 0, "恢复房间在原文件场景的位置，并将坐标统一为米制 Z 向上。")
    project.call("list_geometry_parts", {"asset_ref": imported["asset_ref"]}, message="核对地板、墙、门扇、窗框、画框和椅子的部件及其八叉树。")
    angle_tool = "geometry-measure-plane-angle" in project.catalog
    before = measure(project, 1, angle_tool)
    pivot = before["frame"]["pivot_m"]
    advance(project, "geometry-rotate", {"ids": ["room"], "pivot_m": pivot, "axis": "z", "angle_deg": 90},
            1, "绕地板前左角竖直轴按右手约定将整屋 14 个部件同时转 90°。")
    after = measure(project, 2, angle_tool)
    for key in ("offset_in_room_m", "door_wall_angle_deg"):
        np.testing.assert_allclose(before[key], after[key], atol=1e-6, rtol=0)
    for first, last in zip(before["surface_distances"], after["surface_distances"]):
        np.testing.assert_allclose(first["distance_interval_m"], last["distance_interval_m"], atol=1e-6, rtol=0)
    evidence = [i for name, i in project.executions if name not in ("history_read", "state_read")]
    details = {"asset_ref": imported["asset_ref"], "original": before, "rotated": after}
    dx, dy = before["offset_in_room_m"][:2]
    start, end = [tuple(round(x, 3) for x in v["chair_footprint_center_m"]) for v in (before, after)]
    summary = (
        f"按墙厚中面，椅子占地中心位于门洞中心{'右' if dx >= 0 else '左'}侧 {abs(dx):.3f} m、"
        f"{'后' if dy >= 0 else '前'}方 {abs(dy):.3f} m。到门扇、窗框、画框的最近距离为 "
        + "、".join(f"{d['distance_interval_m'][1]:.6f} m" for d in before["surface_distances"])
        + f"。门扇与左墙夹角 {before['door_wall_angle_deg']:.3f}°。绕地板前左角转 90°，"
        + f"椅子占地中心的文件坐标从 {start} m 变为 {end} m，三项距离、夹角和房间内偏移均保持一致。"
        + f"若取室内墙面洞口底边中点，椅子在右侧 {abs(before['offset_from_room_side_in_room_m'][0]):.3f} m。")
    project.call("project-save-finding", {"id": "q01-room-rotation", "title": "第 01 题 · 房间原位与旋转 90° 后的复测",
                 "summary": summary, "details": details, "evidence_call_ids": evidence},
                 message="保存两个历史快照的房间坐标轴、独立测量、最近点、源面编号与递归叶格路径。")
    return details


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document")
    parser.add_argument("--url", default="http://127.0.0.1:5173")
    args = parser.parse_args()
    print(json.dumps(run(ProjectTools(args.url, args.document, "q01-room")), ensure_ascii=False, indent=2))
