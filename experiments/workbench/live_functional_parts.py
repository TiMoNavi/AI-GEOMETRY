"""Run the assembly-region experiment on a disposable step-6 copy of the live docking project."""

import argparse
from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import trimesh

from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP
from angrid.geometry.editing.mesh_partition import _cap
from angrid.core.rotation import IDENTITY, rotation_matrix
from angrid.core.errors import WorldError
from experiments.assembly.contest_appendage_regions import replay
from experiments.workbench.workbench_client import ProjectTools


def row(id, label, entity, faces, *, part=None):
    return {"id": id, "label": label, "entity_id": entity, "part_id": part or entity, "face_ids": list(faces)}


def relation(a, label, b, evidence):
    return {"source": a, "label": label, "target": b, "evidence": evidence}


def transformed(points, entity):
    axes = rotation_matrix(entity.get("rotation_axes", IDENTITY))
    return np.asarray(points) @ np.asarray(axes).T + entity["translation_m"]


def interface(loop):
    ring = np.asarray(loop["vertices_m"])
    ids = np.asarray(loop["vertex_ids"])
    _, _, axes = np.linalg.svd(ring - ring.mean(axis=0))
    seam = {(i, (i+1) % len(ring)) for i in range(len(ring))}
    for normal in (axes[-1], -axes[-1]):
        try:
            cap, _, _ = _cap(ring, normal, seam)
            return ids[cap].tolist()
        except WorldError as exc:
            if "oriented seam" not in str(exc):
                raise
    raise ValueError("could not construct an oriented disk across the selected loop")


def export(project, step, entities):
    result = project.call("model-export-geometry", {"entity_ids": entities, "surface": "source", "mode": "parts",
                                                    "verify_mesh": True, "step": step})
    raw = b64decode(result["content_base64"], validate=True)
    scene = trimesh.load_scene(BytesIO(raw), file_type="glb", process=False)
    meshes = {}
    for entry in result["meshes"]:
        span, = entry["triangle_sources"]
        matrix, name = scene.graph[entry["name"]]
        mesh = scene.geometry[name].copy()
        mesh.apply_transform(GLTF_Y_UP_TO_Z_UP @ matrix)
        mesh.merge_vertices()
        if not mesh.is_volume:
            raise ValueError(f"exported piece {span['entity_id']} is not an outward solid")
        meshes[span["entity_id"]] = mesh
    return raw, meshes


def run(project, output):
    step = 6
    before = project.call("state_read", {"step": step})["world"]["entities"]
    moving = next(e for e in before if e["id"] == "B001")
    fixed = next(e for e in before if e["id"] == "B002")
    survey = replay(project, step)
    wings = survey["regions"]
    if len(wings) != 3:
        raise ValueError("unexpected number of appendages in this competition copy")
    recesses = project.call("geometry-analyze-recesses", {"asset_ref": fixed["geometry_ref"], "part_id": fixed["id"]})
    docking = next(f for f in project.call("project-list-findings")["findings"] if f["id"] == "docking" and f["step"] == step)["details"]
    inherited = {r["id"]: r for r in docking["surface_regions"]}
    surfaces = [row(w["id"], f"尾翼 {i+1}", "B001", w["face_ids"]) for i, w in enumerate(wings)]
    relations = [relation(r["label"], "连接", "主体", "两侧源面沿十二条共享边闭合；根部叶同时含两侧面片") for r in surfaces]
    selected = wings[0]
    geometry = {"asset_ref": moving["geometry_ref"], "part_id": moving["id"], "face_ids": selected["face_ids"]}
    proof = project.call("geometry-inspect-surface-region", geometry)
    component, = proof["components"]
    loop, = component["boundary_loops"]
    if not proof["complete"] or len(loop["edges"]) != len(selected["root_edges"]):
        raise ValueError("root loop differs from observed boundary")
    surfaces.extend([row("support", "底部承托面", "B001", inherited["support"]["face_ids"]),
                     row("platform-top", "平台上表面", "B002", recesses["top_faces"])])
    relations.append(relation("底部承托面", "到位时面接触", "平台上表面", "已保存的连续扫掠和末端接触多边形"))
    pocket_by_key = {p["id"]: p for p in recesses["recesses"]}
    foot_groups = []
    for pair in docking["pairs"]:
        index = pair["foot_index"]
        foot_id = f"foot-{index}"
        label = f"插脚 {index+1}"
        pocket = pocket_by_key[pair["rim"]]
        faces = inherited[foot_id]["face_ids"]
        surfaces.extend([row(foot_id, label+"侧壁", "B001", faces),
                         row(f"rim-{index}", f"槽 {index+1} 口沿邻接顶面", "B002", pocket["opening_face_ids"]),
                         row(f"wall-{index}", f"槽 {index+1} 壁", "B002", pocket["wall_face_ids"]),
                         row(f"bottom-{index}", f"槽 {index+1} 底", "B002", pocket["floor_face_ids"])])
        relations.append(relation(label, "进入", f"槽 {index+1}", "完整轮廓包含，终点距槽底约 0.030 m"))
        foot_groups.append({"pair_number": index+1, "rim_center_world_m": transformed(pocket["entrance_center_m"],fixed).tolist(),
                            "opening_loop_world_m": transformed(pocket["opening_loop_m"],fixed).tolist(),
                            "insertion_m": pair["insertion_m"], "floor_gap_m": pair["floor_gap_m"]})
    protected = set(inherited["support"]["face_ids"])
    for r in inherited.values():
        if r["part_id"] == moving["id"]:
            protected.update(r["face_ids"])
    if any(protected.intersection(w["face_ids"]) for w in wings):
        raise ValueError("appendage face set intersects the docking witnesses")
    details = {"surface_regions": surfaces, "part_relations": relations, "appendage_observation": survey,
               "interfaces": foot_groups, "shared_root": loop, "reference_step": step,
               "source_assets": {e["id"]: e["geometry_ref"] for e in before}}
    if project.state["head"] == step:
        project.call("project-save-finding", {"id":"functional-parts", "title":"三片尾翼与两端对接部位",
                     "summary":"三片侧面突出部各有 18 张源三角。原壳上的根环各有 12 条共享边。三个插脚分别对应三个槽口，底部承托面在到位时接触平台上表面。",
                     "details":details,"evidence_call_ids":[i for n,i in project.executions if n in
                        ("geometry-inspect-surface-region","geometry-read-cell-surface","geometry-analyze-recesses","geometry-measure-section")]})
    new_entity = "appendage-1"
    cut = {**geometry,"entity_id":moving["id"],"new_entity_id":new_entity,"interface_triangles":interface(loop)}
    if project.state["head"] == step:
        project.call("geometry-detach-surface-region", cut, message="在副本沿闭合根环拆出第一片尾翼，显式补入双侧共用的推定封口")
    history = project.call("history_read", {"step":step+1})["step"]
    if history["tool"]!="geometry-detach-surface-region" or history["args"]["face_ids"]!=cut["face_ids"] or history["status"]!="ok":
        raise ValueError("step after the reference is not the requested detachment")
    edit = history["geometry_edit"]
    mid = np.asarray(loop["vertices_m"]).mean(axis=0)
    vector = mid[:2] - np.mean([s["center_xy_m"] for s in survey["samples"]], axis=0)
    direction = np.asarray(rotation_matrix(moving.get("rotation_axes", IDENTITY))) @ np.r_[vector / np.linalg.norm(vector),0.]
    delta = np.round(direction * .90, 12).tolist()
    if project.state["head"] == step+1:
        project.call("translate", {"ids":[new_entity],"unit":"m","delta":delta}, message="仅将独立尾翼沿径向移开 0.90 m，展示两个推定封口")
    motion = project.call("history_read", {"step":step+2})["step"]
    if motion["tool"] != "translate" or motion["args"]["ids"] != [new_entity] or motion["args"]["delta"] != delta:
        raise ValueError("expected the display displacement after detachment")
    _, original = export(project,step,["B001","B002"])
    raw, detached = export(project,step+2,["B001","B002",new_entity])
    if not np.array_equal(original["B002"].triangles,detached["B002"].triangles):
        raise ValueError("platform triangles changed on export")
    selected_triangles = detached[new_entity].triangles - delta
    remaining_triangles = detached["B001"].triangles
    errors = []
    for name, triangles in (("detached", selected_triangles),("retained", remaining_triangles)):
        owners = [face for face in edit[name]["source_face_ids"] if face is not None]
        errors.append(float(abs(triangles[:len(owners)]-original["B001"].triangles[owners]).max()))
    a = selected_triangles[edit["detached"]["cap_face_ids"]]
    b = remaining_triangles[edit["retained"]["cap_face_ids"]]
    cap_error = float(abs(a-b[:,::-1]).max())
    if max(*errors,cap_error)>.001:
        raise ValueError("exported pieces exceed the 1 mm correspondence tolerance")
    output.parent.mkdir(parents=True,exist_ok=True)
    output.write_bytes(raw)
    regions = [row("new-exterior","尾翼 · 原始外表面",new_entity,range(len(selected["face_ids"])),part="B001"),
               row("new-cap","尾翼 · 推定封口",new_entity,edit["detached"]["cap_face_ids"],part="B001"),
               row("body-cap","主体 · 推定封口","B001",edit["retained"]["cap_face_ids"])]
    owner_to_face = {source:i for i,source in enumerate(edit["retained"]["source_face_ids"]) if source is not None}
    for w in wings[1:]:
        regions.append(row(w["id"], "保留尾翼 " + w["id"].split("-")[-1], "B001",[owner_to_face[f] for f in w["face_ids"]]))
    details = {"surface_regions":regions, "part_relations":[relation("尾翼推定封口","复位后重合","主体推定封口","逆向三角面逐面对应")],
               "interface_basis":edit["interface_basis"],"volume_m3":{s:edit[s]["stored_volume_m3"] for s in ("retained","detached")},
               "original_volume_m3":edit["source_volume_m3"],"volume_residual_m3":edit["volume_residual_m3"],
               "display_translation_m":delta,"original_face_count":len(selected["face_ids"]),"new_interface_triangles_per_side":len(a),
               "decoded_max_exterior_coordinate_error_m":max(errors),"decoded_max_interface_coordinate_error_m":cap_error,
               "decoded_outward_closed_solids":list(detached),"export_sha256":sha256(raw).hexdigest()}
    project.call("project-save-finding",{"id":"detached-part","title":"已拆出一片尾翼","summary":"独立尾翼保留 18 张原始外表面。根环用 10 张推定三角面封口，主体和尾翼导出回读均为闭合实体。径向移开 0.90 m 便于观察。",
                 "details":details,"evidence_call_ids":[i for n,i in project.executions if n in
                    ("geometry-detach-surface-region","translate","model-export-geometry","geometry-inspect-surface-region")]})
    found = project.call("project-list-findings")["findings"]
    if not {(f["id"], f["step"]) for f in found}.issuperset({("functional-parts",step),("detached-part",step+2)}):
        raise ValueError("project conclusions did not survive readback")
    return details


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("document")
    parser.add_argument("--url",default="http://127.0.0.1:5173")
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    project=ProjectTools(args.url,args.document,"functional-parts-"+args.document[:12])
    destination=args.output or Path(".angrid/previews")/(args.document+"-detached.glb")
    print(json.dumps(run(project,destination),ensure_ascii=True))
