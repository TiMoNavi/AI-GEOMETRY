"""Check every published triangle against the two input meshes in world metres."""
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import trimesh
from scipy.spatial import cKDTree


DEST = Path(__file__).parent / "task10"


def world_triangles(scene, node):
    transform, mesh_id = scene.graph[node]
    mesh = scene.geometry[mesh_id]
    points = trimesh.transform_points(mesh.vertices, transform)[:, [0, 2, 1]]
    points[:, 1] *= -1
    return points[mesh.faces]


def triangle_distance(reference, actual):
    # Match unordered faces by centroid, then compare their actual corners in either order.
    def directed(a, b):
        _, nearest = cKDTree(b.mean(axis=1)).query(a.mean(axis=1))
        distances = np.linalg.norm(a[:, :, None, :] - b[nearest, None, :, :], axis=-1)
        return float(distances.min(axis=2).max())
    return max(directed(reference, actual), directed(actual, reference))


def main():
    artifact = DEST / "docked.glb"
    output = trimesh.load_scene(artifact, process=False)
    judge = json.loads((DEST / "judge.json").read_text(encoding="utf-8"))
    ref = judge["independent_reference"]
    angle = np.deg2rad(ref["rigid_angle_deg"])
    co, si = np.cos(angle), np.sin(angle)
    rotation = np.array([[co, -si, 0], [si, co, 0], [0, 0, 1]])
    pivot = np.array(ref["rigid_pivot_m"])
    delta = np.sum(ref["translation_stages_m"], axis=0)
    packet = json.loads((DEST / "input.json").read_text(encoding="utf-8"))
    result = {}
    for meta in packet["attachments"]:
        path = Path(meta["path"])
        assert sha256(path.read_bytes()).hexdigest() == meta["sha256"]
        src = trimesh.load_scene(path, process=False)
        for node in src.graph.nodes_geometry:
            expected = world_triangles(src, node)
            if path.name == "B-rocket.glb":
                expected = (expected - pivot) @ rotation.T + pivot + delta
            actual = world_triangles(output, node)
            error = triangle_distance(expected, actual)
            result[node] = {"input": path.name, "triangles": len(actual),
                            "max_matched_face_corner_distance_m": error}
            assert len(actual) == len(expected) and error < 0.001
    assert set(result) == set(output.graph.nodes_geometry)
    published = json.loads((DEST / "agent.json").read_text(encoding="utf-8"))["verification"]["rounds"][-1]["artifacts"]
    digest = sha256(artifact.read_bytes()).hexdigest()
    assert len(published) == 1 and published[0]["sha256"] == digest
    (DEST / "check10.json").write_text(json.dumps({"published": published[0]["download_url"],
        "sha256": digest, "tolerance_m": 0.001, "meshes": result}, indent=2), encoding="utf-8")
    print(result)


if __name__ == "__main__":
    main()
