"""Measure the non-local material effect of opening a shell in the production importer."""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import sys

import numpy as np
import trimesh

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))

from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP
from angrid.geometry.assets.voxel_assets import _decode_morton
from angrid.geometry.io.glb_voxelization import voxelize_glb


def material_reader(tree):
    nodes = {(n["depth"], n["morton"]): n for n in tree["nodes"]}

    @lru_cache(maxsize=None)
    def read(depth, code):
        if depth:
            parent = read(depth - 1, code >> 3)
            if parent != "branch":
                return parent
        node = nodes.get((depth, code))
        return node.get("state", "branch") if node else tree["default_leaf_state"]

    return read


def closed_translation():
    # Two small fixed shells keep the root unchanged. A larger closed shell moves
    # between disjoint positions. All three shells belong to one mesh part.
    def snapshot(center):
        shells = []
        for x, size in ((-4, .5), (4, .5), (center, 2)):
            shell = trimesh.creation.box(extents=(size, size, size))
            shell.apply_translation((x, 0, 0))
            shells.append(shell)
        scene = trimesh.Scene(trimesh.util.concatenate(shells))
        return voxelize_glb(scene.export(file_type="glb"), .25, preserve_origin=True)["parts"][0]

    parts = [snapshot(x) for x in (-1.5, 1.5)]
    a, b = [p["octree"] for p in parts]
    assert all(p["occupancy_semantics"] == "solid_volume" for p in parts)
    assert all(a[k] == b[k] for k in ("origin_m", "root_size_m", "max_depth", "default_leaf_state"))
    readers = [material_reader(t) for t in (a, b)]
    depth, width = a["max_depth"], a["root_size_m"] / 2**a["max_depth"]
    probes = {}
    for x in (-1.5, 1.5):
        xyz = np.floor((np.array([x, 0, 0]) - a["origin_m"]) / width).astype(int)
        code = sum(((int(xyz[k]) >> bit) & 1) << (3*bit + k)
                   for bit in range(depth) for k in range(3))
        lo = np.array(a["origin_m"]) + xyz*width
        hi = lo + width
        # The cube containing its old/new centre is the nearest moved surface.
        # The other box is strictly separated by 1 m from the first box.
        center = np.array([x, 0, 0])
        clearance = float(min(np.min(lo - (center-1)), np.min((center+1) - hi)))
        states = [r(depth, code) for r in readers]
        assert states == (["solid", "empty"] if x < 0 else ["empty", "solid"])
        assert clearance > .5
        probes[str(x)] = dict(before_after=states, cell_to_nearest_old_or_new_surface_m=clearance)
    return dict(fixture="two fixed anchors and one closed 2 m shell translated 3 m; one part",
                semantics=[p["occupancy_semantics"] for p in parts], sampled_center_cells=probes)


def main():
    source = (ROOT / "result/task07/模型/A-cube.glb").read_bytes()
    scene = trimesh.load_scene(BytesIO(source), file_type="glb", process=False)
    node, = scene.graph.nodes_geometry
    pose, key = scene.graph[node]
    mesh = scene.geometry[key]
    triangle = trimesh.transform_points(mesh.triangles[0], np.asarray(GLTF_Y_UP_TO_Z_UP) @ pose)
    mesh.update_faces(np.arange(len(mesh.faces)) != 0)
    opened = scene.export(file_type="glb")
    pitch = 0.1
    before, after = [voxelize_glb(raw, pitch, preserve_origin=True)["parts"][0] for raw in (source, opened)]
    a, b = before["octree"], after["octree"]
    assert all(a[k] == b[k] for k in ("origin_m", "root_size_m", "max_depth"))
    read_a, read_b = material_reader(a), material_reader(b)
    transitions, far_transitions = Counter(), Counter()
    depth = a["max_depth"]
    width = a["root_size_m"] / (1 << depth)
    for code in range(8 ** depth):
        states = read_a(depth, code), read_b(depth, code)
        if states[0] == states[1]:
            continue
        name = " -> ".join(states)
        transitions[name] += 1
        low = np.array(a["origin_m"]) + width * np.array(_decode_morton(code, depth))
        gap = np.maximum(0, np.maximum(triangle.min(axis=0) - (low + width),
                                       low - triangle.max(axis=0)))
        if np.linalg.norm(gap) > 0.5:
            far_transitions[name] += 1
    assert before["closed_mesh"] and not after["closed_mesh"]
    assert far_transitions["solid -> unknown"] > 0
    result = dict(source_sha256=sha256(source).hexdigest(), edit="remove glTF triangle index 0",
                  pitch_m=pitch, faces=[before["triangle_count"], after["triangle_count"]],
                  semantics=[before["occupancy_semantics"], after["occupancy_semantics"]],
                  defaults=[a["default_leaf_state"], b["default_leaf_state"]], depth=depth,
                  checked=8 ** depth, transitions=dict(transitions),
                  farther_than_half_metre_from_removed_triangle_aabb=dict(far_transitions),
                  closed_translation_control=closed_translation())
    print(json.dumps(result, indent=2))
    (HERE/"topology_results.json").write_text(json.dumps(result, indent=2)+"\n", encoding="utf8")


if __name__ == "__main__":
    main()
