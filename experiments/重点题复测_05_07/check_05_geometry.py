"""Audit the saved Q05 room/whole-chair poses against the two original GLBs."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np
from shapely import get_parts
from shapely.geometry import LineString
import trimesh

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from angrid.core.rotation import rotation_matrix
from angrid.persistence.records import apply_step
from experiments.contest.task05_acceptance import CHAIR, FLOOR, TARGETS, WALLS, outline, reference_case


def load_glbs(task_path):
    metadata = json.loads((task_path / "inputs.json").read_text(encoding="utf-8"))
    parts = {}
    for attachment in metadata["source"]["attachments"]:
        path = ROOT / attachment["path"]
        digest = sha256(path.read_bytes()).hexdigest()
        assert digest == attachment["sha256"]
        scene = trimesh.load_scene(path, process=False, merge_primitives=True, skip_materials=True)
        triangles = {}
        for node in scene.graph.nodes_geometry:
            transform, mesh_id = scene.graph[node]
            mesh = scene.geometry[mesh_id].copy()
            mesh.apply_transform(transform)
            triangles[node] = mesh.triangles.copy()
        parts[digest] = triangles
    return parts


def load_snapshot(path, at_step=None):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        doc_id, name = db.execute("select id,name from document").fetchone()
        branch, head = db.execute("select branch,head from session join branches on name=branch").fetchone()
        if at_step is not None:
            assert 0 <= at_step <= head
            head = at_step
        index, raw, selection = db.execute(
            "select n,world,selection from checkpoints where branch=? and n<=? order by n desc limit 1",
            (branch, head)).fetchone()
        world, selected = json.loads(raw), json.loads(selection)
        for n, body in db.execute("select n,body from steps where branch=? and n>? and n<=? order by n",
                                  (branch, index, head)):
            world, selected = apply_step(world, selected, json.loads(body), n)
        assets = {k: json.loads(v) for k, v in db.execute("select id,manifest from assets")}
    return {"project": doc_id, "name": name, "branch": branch, "step": head}, world["entities"], assets


def measure(path, source_glbs, original_entities):
    meta, entities, assets = load_snapshot(path)
    meta["project_file_sha256"] = sha256(path.read_bytes()).hexdigest()
    by_id = {e["id"]: e for e in entities}
    if set(by_id) != set(original_entities) or any(e["geometry_ref"] != original_entities[e["id"]]["geometry_ref"]
                                                     for e in entities):
        return {**meta, "source_assets_and_entity_ids_unchanged": False}
    triangles = {}
    chair_entity = None
    for e in entities:
        source = assets[e["geometry_ref"]]["source"]
        pose = np.eye(4)
        pose[:3, :3] = rotation_matrix(e.get("rotation_axes", [1, 2, 3]))
        pose[:3, 3] = e["translation_m"]
        transform = pose @ np.reshape(source["source_to_asset"], (4, 4))
        geometry = source_glbs[source["sha256"]]
        for node, raw in geometry.items():
            triangles[node] = raw @ transform[:3, :3].T + transform[:3, 3]
        if CHAIR in geometry:
            chair_entity = e
    source_chair = original_entities[chair_entity["id"]]
    orientation_unchanged = np.allclose(rotation_matrix(chair_entity.get("rotation_axes", [1, 2, 3])),
                                        rotation_matrix(source_chair.get("rotation_axes", [1, 2, 3])), atol=1e-12, rtol=0)
    fixed_room = all(e == original_entities[e["id"]] for e in entities if e is not chair_entity)
    delta = np.asarray(chair_entity["translation_m"]) - source_chair["translation_m"]
    z = float(triangles[FLOOR][:, :, 2].max())
    floor = outline(triangles[FLOOR][(triangles[FLOOR][:, :, 2] == z).all(axis=1)], [0, 1])
    gates = {}
    for wall, axis in zip(WALLS, (1, 0, 1)):
        silhouette = outline(triangles[wall], [axis, 2])
        lo, _, hi, _ = silhouette.bounds
        line = LineString([(lo, z), (hi, z)])
        gates[wall] = [g.bounds[::2] for g in get_parts(line.difference(silhouette)) if g.length > 0]
    assert [len(gates[w]) for w in WALLS] == [1, 0, 0]
    left = float(triangles[WALLS[0]][:, :, 0].max())
    gate = [[left, y] for y in gates[WALLS[0]][0]]
    measures = reference_case((triangles, floor, z, gate, gates), np.zeros(3))
    offsets = np.asarray(measures["center_world_xy_m"]) - [left, floor.bounds[1]]
    supports = measures["foot_contact_patch_areas_m2"]
    success = (fixed_room and orientation_unchanged and measures["outside_area_m2"] <= 1e-12
               and len(supports) == 4 and min(supports) > 0 and abs(measures["floor_to_feet_height_m"]) <= .001
               and measures["door_distance_m"] >= 1
               and all(v["separating_gap_m"] > 0 for v in measures["separation_from_wall_material"].values()))
    target = [i+1 for i, p in enumerate(TARGETS) if np.max(np.abs(offsets - p)) <= .001]
    return {**meta, "source_assets_and_entity_ids_unchanged": True, "room_unchanged": fixed_room,
            "chair_rotation_unchanged": bool(orientation_unchanged), "furniture_count": int(CHAIR in triangles),
            "move_right_back_up_m": delta.tolist(), "move_length_m": float(np.linalg.norm(delta)),
            "center_from_left_front_m": offsets.tolist(), "target_within_1mm": target,
            "door_world_xy": gate, **measures, "meets_room_checks": bool(success)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    folder = args.directory
    glbs = load_glbs(folder)
    root = folder / "project.angrid"
    planning_record = json.loads((folder / "brief.json").read_text(encoding="utf-8"))
    planning_step = planning_record["planning_scene"]["step"]
    source_meta, entities, _ = load_snapshot(root, at_step=planning_step)
    original = {e["id"]: e for e in entities}
    projects = sorted((folder / "children").glob("*/project.angrid"))
    checked = [measure(path, glbs, original) for path in projects]
    document = {"method": "Raw GLB node transforms, stored source_to_asset, immutable source digests, replay of saved project poses. Independently union all projected triangles and measure finite gate and each foot. No recorded geometry tool results or reviewer outputs used.",
                "source_glb_sha256": sorted(glbs),
                "original_planning_snapshot": source_meta, "root": measure(root, glbs, original), "children": checked}
    output = json.dumps(document, ensure_ascii=False, indent=2)
    if args.output:
        args.output.write_text(output + "\n", encoding="utf-8")
    else:
        print(output)


if __name__ == "__main__":
    main()
