"""Compare every supplied mesh and scene-space triangle to the official combined GLB."""

from pathlib import Path

import numpy as np
import trimesh


HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "AI-Geometry-Models" / "GLTF" / "AI_Geometry_Input.glb"
ROOM = {
    "Floor": "C001", "LeftWall": "C002", "BackWall": "C003", "RightWall": "C004",
    "DoorFramePost1": "C005", "DoorFramePost2": "C006", "DoorFrameHeader": "C007",
    "DoorLeaf": "C011", "DoorHandle": "C012", "WindowFrame": "C020", "WindowPane": "C021",
    "PictureFrame": "C030", "PicturePanel": "C031", "Chair": "C040",
}
ROOM_DIMENSIONS = ("Floor", "LeftWall", "BackWall", "RightWall", "Chair")
FILES = {
    "Q01-room.glb": ROOM,
    "Q02-room.glb": {part: ROOM[part] for part in (*ROOM_DIMENSIONS, "DoorLeaf")},
    "Q03-room.glb": {part: ROOM[part] for part in ROOM_DIMENSIONS},
    "A-cube.glb": {"A002": "A002"},
    "A-sphere.glb": {"A001": "A001"},
}


def world_triangles(scene, name):
    pose, mesh_name = scene.graph[name]
    mesh = scene.geometry[mesh_name]
    vertices = trimesh.transform_points(mesh.vertices, pose)
    return vertices[mesh.faces]


def main():
    official = trimesh.load_scene(SOURCE, process=False)
    for filename, expected in FILES.items():
        scene = trimesh.load_scene(HERE / "模型" / filename, process=False)
        if set(scene.graph.nodes_geometry) != set(expected):
            raise ValueError(f"{filename} 部件清单不一致")
        faces = 0
        for name, original in expected.items():
            triangles = world_triangles(scene, name)
            if not np.array_equal(triangles, world_triangles(official, original)):
                raise ValueError(f"{filename} / {name} 与官方部件 {original} 的场景坐标三角面不一致")
            faces += len(triangles)
        print(f"{filename}  {len(expected)} parts  {faces} source triangles verified")


if __name__ == "__main__":
    main()
