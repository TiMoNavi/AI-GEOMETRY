"""Official contest solids and local-only references for the blinded Jev trial."""

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import random

import numpy as np
import trimesh

from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb"
EVIDENCE = ROOT / "outputs/task10-recursive-refinement"
PARTS = EVIDENCE / "rocket-parts/rocket-seven-parts-report.json"
SECTIONS = EVIDENCE / "paired-report.json"
SOURCE_NODES = {
    "sphere": "A001", "cube": "A002", "rocket": "B001",
    "platform": "B002", "door": "C011", "chair": "C040",
}


@dataclass
class Fixture:
    # The observation stage receives only these neutral IDs and vertex coordinates.
    objects: dict[str, np.ndarray]
    # Local scoring and provenance.
    role_ids: dict[str, str]
    features: dict[str, dict[str, set[int]]]
    centers: dict[str, dict[str, np.ndarray]]
    source_sha256: str


def _references(source_hash, meshes):
    parts = json.loads(PARTS.read_text(encoding="utf-8"))
    sections = json.loads(SECTIONS.read_text(encoding="utf-8"))
    if any(report["source_sha256"] != source_hash for report in (parts, sections)):
        raise ValueError("Reference labels do not describe this source GLB")
    if (parts["verdict"] != "pass" or sections["coarse"]["verdict"] != "pass"
            or parts["decomposition"]["missing_or_duplicate_source_faces"] != 0
            or parts["source_triangles"] != len(meshes["rocket"])):
        raise ValueError("Incomplete interface reference")

    faces = {"rocket": {}, "platform": {}}
    centers = {"rocket": {}, "platform": {}}
    contours = sections["coarse"]["sections"][0]["contours"]
    for part in parts["decomposition"]["components"]:
        if not part["label"].startswith("insertion_pin_"):
            continue
        name = part["label"].removeprefix("insertion_")
        ids = set(part["face_ids"])
        contour, = [row for row in contours if set(row["side_face_ids"]) <= ids]
        pin = meshes["rocket"][sorted(ids)]
        lo, hi = pin[:, :, 2].min(), pin[:, :, 2].max()
        faces["rocket"][name] = ids
        centers["rocket"][name] = np.array([*contour["centroid_world_xy_m"], (lo + hi) / 2])

    for index, pocket in enumerate(sections["coarse"]["pairs"], start=1):
        name = f"pocket_{index}"
        ids = set(pocket["wall_face_ids"]) | set(pocket["floor_face_ids"])
        center = np.array(pocket["rim_world_xyz_m"])
        floor_z = center[2] - pocket["rim_depth_m"]
        floors = meshes["platform"][pocket["floor_face_ids"]]
        if not np.allclose(floors[:, :, 2], floor_z, atol=1e-6, rtol=0):
            raise ValueError("Pocket floor disagrees with the measured rim and depth")
        center[2] = (center[2] + floor_z) / 2
        faces["platform"][name] = ids
        centers["platform"][name] = center

    for role, groups in faces.items():
        flat = set().union(*groups.values())
        if len(groups) != 3 or len(flat) != sum(map(len, groups.values())):
            raise ValueError(f"Expected three disjoint sets for {role}")
        for name, ids in groups.items():
            points = meshes[role][sorted(ids)].reshape(-1, 3)
            center = centers[role][name]
            if np.any(center < points.min(axis=0)) or np.any(center > points.max(axis=0)):
                raise ValueError("Feature center and source faces disagree")
    return faces, centers


def build_fixture(seed=17):
    """Center each existing source solid independently, then anonymize IDs and triangle order."""
    source = SOURCE.read_bytes()
    digest = sha256(source).hexdigest()
    scene = trimesh.load_scene(BytesIO(source), file_type="glb", process=False,
                               resolver={}, merge_primitives=True, skip_materials=True)
    meshes = {}
    for role, node in SOURCE_NODES.items():
        transform, mesh_name = scene.graph[node]
        mesh = scene.geometry[mesh_name].copy()
        mesh.apply_transform(GLTF_Y_UP_TO_Z_UP @ transform)
        meshes[role] = np.asarray(mesh.triangles, dtype=np.float64)
    groups, centers = _references(digest, meshes)

    roles = list(meshes)
    ids = [f"O{i:02d}" for i in range(1, len(roles) + 1)]
    rng = random.Random(seed)
    rng.shuffle(ids)
    role_ids = dict(zip(roles, ids))
    rng.shuffle(roles)
    objects = {}
    for role in roles:
        triangles = meshes[role]
        points = triangles.reshape(-1, 3)
        offset = (points.min(axis=0) + points.max(axis=0)) / 2
        # Keep geometry and source-face permutation fixed when only public IDs are relabelled.
        order = np.random.default_rng(412).permutation(len(triangles))
        objects[role_ids[role]] = triangles[order] - offset
        if role in groups:
            inverse = np.argsort(order)
            groups[role] = {name: set(map(int, inverse[sorted(ids)]))
                            for name, ids in groups[role].items()}
            centers[role] = {name: center - offset for name, center in centers[role].items()}
    return Fixture(objects, role_ids, groups, centers, digest)
