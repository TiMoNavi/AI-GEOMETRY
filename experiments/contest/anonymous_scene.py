"""Prepare a flat geometry-only GLB and observe its complete surface partition.

Only the preparer uses source node identifiers. Run observe in a process that
receives the anonymous GLB alone. The private face correspondence is for review
after predictions have been frozen.
"""

import argparse
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.assets.source_mesh import validate_glb_header
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[2]
PART = "surface"


def prepare(source, node_prefix, seed, *, yaw_quarters=0, translation=(0., 0., 0.)):
    """Bake geometry before discarding source partitions, face order and vertex order."""
    raw = source.read_bytes()
    validate_glb_header(raw)
    scene = trimesh.load_scene(BytesIO(raw), file_type="glb", process=False,
                               merge_primitives=True, skip_materials=True, resolver={})
    # A rigid change of global frame for a placement-invariance trial, in glTF Y-up.
    quarter_turn = np.array([[0, 0, 1], [0, 1, 0], [-1, 0, 0]])
    pose = np.eye(4)
    pose[:3, :3] = np.linalg.matrix_power(quarter_turn, yaw_quarters % 4)
    pose[:3, 3] = translation
    triangles, owners = [], []
    for node in sorted(scene.graph.nodes_geometry):
        if not node.startswith(node_prefix):
            continue
        transform, geometry = scene.graph[node]
        mesh = scene.geometry[geometry].copy()
        mesh.apply_transform(pose @ transform)
        triangles.extend(mesh.triangles)
        owners.extend((node, face) for face in range(len(mesh.faces)))
    if not triangles:
        raise ValueError("no triangles match the preparation scope")
    order = np.random.default_rng(seed).permutation(len(triangles))
    triangles = np.asarray(triangles)[order]
    # Coordinates alone define sharing. Identical positions from distinct
    # source nodes intentionally weld, removing the original partition.
    vertices, indices = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
    mesh = trimesh.Trimesh(vertices=vertices, faces=indices.reshape(-1, 3), process=False)
    anonymous = trimesh.Scene()
    anonymous.add_geometry(mesh, node_name=PART, geom_name=PART)
    body = anonymous.export(file_type="glb")
    restored = trimesh.load_scene(BytesIO(body), file_type="glb", process=False).geometry[PART]
    if not np.array_equal(restored.triangles, triangles.astype(np.float32)):
        raise ValueError("GLB export changed face order or coordinates")
    error = float(np.max(np.abs(restored.triangles - triangles)))
    return body, {"source_sha256": sha256(raw).hexdigest(), "anonymous_sha256": sha256(body).hexdigest(),
                  "max_coordinate_quantization_m": error, "source_to_anonymous_gltf": pose.tolist(),
                  "face_owner": [owners[i] for i in order]}


@contextmanager
def anonymous_session(raw, pitch):
    """Make the anonymized bytes accessible to public tools without loading original assets."""
    asset = voxelize_glb(raw, pitch)
    reference = asset["asset_ref"]
    session = Session(read_json(ROOT / "examples/m1/empty.json"))
    try:
        with session.locked_store() as store, store.atomic():
            store.put_geometry_blob(asset["source_blob_ref"], raw)
            store.put_asset(reference, asset)

        def call(name, **kwargs):
            reply = session.invoke(name, kwargs, expected_revision=session.revision)
            if reply["status"] != "ok":
                raise RuntimeError(reply["error"])
            return reply["result"]

        call("instantiate_geometry_asset", entity_id="scene", asset_ref=reference,
             translation_m=[0, 0, 0], base_version=0)
        yield asset, call
    finally:
        session.close()


def observe(raw, pitch):
    """Use the public session tools on a temporary, anonymous-only asset store."""
    with anonymous_session(raw, pitch) as (asset, call):
        return observe_tool_session(call, asset["asset_ref"], sha256(raw).hexdigest(),
                                    asset["source"]["source_to_asset"], pitch)


def observe_tool_session(call, reference, anonymous_sha256, source_to_asset, pitch, *, include_triangles=False):
    """Enumerate all indexed surface components through a document's tools."""
    root = call("geometry-observe-cells", entity_id="scene", part_id=PART, levels=1)
    selection = {"asset_ref": reference, "part_id": PART}
    components = []
    offset = 0
    while offset is not None:
        page = call("analyze_geometry_components", **selection, component_offset=offset)
        if not page["complete_for_source_surface"]:
            raise ValueError("octree candidates do not cover every source face")
        for region in page["components"]:
            face_ids, triangles, face_offset = [], [], 0
            while face_offset is not None:
                detail = call("analyze_geometry_components", **selection, component_id=region["component_id"],
                              face_offset=face_offset, face_limit=256, include_triangles=include_triangles)
                entry = detail["selected_component"]
                face_ids.extend(entry["face_ids"])
                if include_triangles:
                    triangles.extend(entry["triangles_m"])
                face_offset = entry["next_face_offset"]
            component = {**region, "face_ids": face_ids}
            if include_triangles:
                component["triangles_m"] = triangles
            components.append(component)
        offset = page["next_component_offset"]
    face_count = page["source_triangle_count"]
    if sorted(face for region in components for face in region["face_ids"]) != list(range(face_count)):
        raise ValueError("surface partition is incomplete or overlapping")
    return {"anonymous_sha256": anonymous_sha256, "asset_ref": reference,
            "unit": "m", "coordinate_space": "asset_local_z_up",
            "source_to_asset": source_to_asset,
            "voxel_size_m": pitch, "root_observation": root["level_summary"],
            "root_frontier": root["frontier"], "face_count": face_count, "components": components}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    preparation = commands.add_parser("prepare")
    preparation.add_argument("source", type=Path)
    preparation.add_argument("anonymous", type=Path)
    preparation.add_argument("private_key", type=Path)
    preparation.add_argument("--node-prefix", default="")
    preparation.add_argument("--seed", type=int, default=9)
    preparation.add_argument("--yaw-quarters", type=int, default=0,
                             help="apply this many 90 degree turns about glTF +Y to the entire scene")
    preparation.add_argument("--translation", type=float, nargs=3, default=(0., 0., 0.),
                             help="translation applied after rotation, in glTF Y-up XYZ metres")
    observation = commands.add_parser("observe")
    observation.add_argument("anonymous", type=Path)
    observation.add_argument("receipt", type=Path)
    observation.add_argument("--pitch", type=float, default=0.25)
    args = parser.parse_args()
    if args.command == "prepare":
        paths = [args.source, args.anonymous, args.private_key]
        if len({p.resolve() for p in paths}) != len(paths):
            parser.error("source, anonymous GLB and private key need distinct paths")
        raw, private = prepare(args.source, args.node_prefix, args.seed,
                               yaw_quarters=args.yaw_quarters, translation=args.translation)
        args.anonymous.write_bytes(raw)
        args.private_key.write_text(json.dumps(private), encoding="utf8")
    else:
        if args.anonymous.resolve() == args.receipt.resolve():
            parser.error("receipt needs a distinct output path")
        result = observe(args.anonymous.read_bytes(), args.pitch)
        args.receipt.write_text(json.dumps(result), encoding="utf8")
        print(f"{result['face_count']} faces in {len(result['components'])} regions")


if __name__ == "__main__":
    main()
