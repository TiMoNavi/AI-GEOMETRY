"""Reproduce the anonymous view and check seven landmarks in the competition chair.

From the repository root:
    python -m experiments.geometry.chair_probe --image chair.png
    python -m experiments.geometry.chair_probe --verify
"""

import argparse
import base64
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import trimesh
from scipy import ndimage

from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import iter_asset_voxels
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "competition/AI-Geometry-Models/GLTF/AI_Geometry_Input.glb"
PART = "C040"
ANONYMOUS_PART = "part-0"
PITCH_M = 0.025
# Anonymized positions supplied to the reviewer before disclosing the reference.
PROBES = {
    "A": (.23, .44, .80), "B": (.05, .44, .15), "C": (.23, .25, .20),
    "D": (.41, .44, .15), "E": (.23, .25, .425), "F": (.41, .06, .15),
    "G": (.05, .06, .15),
}


def call(session, name, args):
    reply = session.invoke(name, args, expected_revision=session.revision)
    if reply["status"] != "ok":
        raise RuntimeError(reply["error"])
    return reply["result"]


def anonymize_asset(asset):
    """Keep the measured octree and remove file and source-part identifiers."""
    result = deepcopy(asset)
    result["parts"][0]["part_id"] = ANONYMOUS_PART
    result["parts"][0].pop("source_node", None)
    result["parts"][0].pop("source_mesh", None)
    result["source"].pop("path", None)
    result["source"].pop("sha256", None)
    result.pop("source_blob_ref", None)
    content = {key: value for key, value in result.items() if key != "asset_ref"}
    encoded = json.dumps(content, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    result["asset_ref"] = "sha256:" + sha256(encoded).hexdigest()
    return result


def render_sheet(session, path):
    from PIL import Image, ImageDraw

    width, height = 320, 340
    images = call(session, "capture_view", {
        "views": ["isometric", "right", "front"], "width": width, "height": height,
    })["images"]
    sheet = Image.new("RGB", (width * len(images), height + 22), "white")
    draw = ImageDraw.Draw(sheet)
    for index, view in enumerate(images):
        x = index * width
        sheet.paste(Image.open(BytesIO(base64.b64decode(view["data"]))), (x, 22))
        draw.text((x + 8, 5), view["view"].upper(), fill="#234238")
    sheet.save(path)


def source_mesh():
    """Match the baked Z-up asset frame while retaining exact source triangles."""
    scene = trimesh.load_scene(SOURCE)
    transform, geometry = scene.graph[PART]
    mesh = scene.geometry[geometry].copy()
    mesh.apply_transform(transform)
    vertices = mesh.vertices[:, [0, 2, 1]] * [1, -1, 1]
    mesh.vertices = vertices - vertices.min(axis=0)
    mesh.merge_vertices(merge_tex=True, merge_norm=True)
    return mesh


def section_contains(mesh, point):
    """Parity of +X crossings of the source section at z, away from boundaries."""
    x, y, z = point
    segments = trimesh.intersections.mesh_plane(mesh, [0, 0, 1], [0, 0, z])
    a, b = segments[:, 0], segments[:, 1]
    crossing = (a[:, 1] > y) != (b[:, 1] > y)
    a, b = a[crossing], b[crossing]
    at_x = a[:, 0] + (y - a[:, 1]) * (b[:, 0] - a[:, 0]) / (b[:, 1] - a[:, 1])
    return bool(np.count_nonzero(at_x > x) % 2)


def region_for_point(session, point, entity_id, part_id):
    # The test instance has zero translation: the children's asset coordinates
    # coincide with world coordinates. Retain the real covering leaf, even if coarse.
    address = {"entity_id": entity_id, "part_id": part_id, "depth": 0, "morton": 0}
    while True:
        region = call(session, "resolve_region", address)
        if not region["children"]:
            return region
        child = next(child for child in region["children"] if all(
            lo <= value < lo + child["size_m"] for lo, value in zip(child["origin_m"], point)
        ))
        address.update(depth=child["depth"], morton=child["morton"])


def slices(asset):
    """Four-connected components of the actual occupied cells in each XY slice."""
    tree = asset["parts"][0]["octree"]
    origin = np.array(tree["origin_m"])
    pitch = tree["cell_size_m"]
    leaves = [(np.rint((np.array(corner) - origin) / pitch).astype(int), round(width / pitch))
              for _, _, corner, width in iter_asset_voxels(asset)]
    for z in (.15, .375, .40, .425, .45, .475, .55, .60, .625, .65, .725, .80, .875):
        grid = np.zeros(tree["dimensions_cells"][:2], dtype=bool)
        layer = int(np.floor((z - origin[2]) / pitch))
        for (ix, iy, iz), span in leaves:
            if iz <= layer < iz + span:
                grid[ix:ix + span, iy:iy + span] = True
        labels, count = ndimage.label(grid)
        groups = []
        for index, extent in enumerate(ndimage.find_objects(labels), start=1):
            bounds = [(round(float(origin[axis] + cut.start * pitch), 4),
                       round(float(origin[axis] + cut.stop * pitch), 4)) for axis, cut in enumerate(extent)]
            groups.append((bounds, int(np.count_nonzero(labels[extent] == index))))
        print(f"z={z:.3f} components={count} XY bounds and counts: {groups}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, help="write an anonymous three-view PNG (requires Pillow)")
    parser.add_argument("--anonymous", action="store_true",
                        help="drop source and part labels before querying the actual octree")
    parser.add_argument("--verify", action="store_true", help="reveal the source and inspect each occupied/empty leaf")
    args = parser.parse_args()
    session = Session(read_json(ROOT / "examples/m1/empty.json"))
    try:
        imported = call(session, "import_model", {
            "source_path": str(SOURCE), "part_ids": [PART], "voxel_size_m": PITCH_M,
        })
        asset = call(session, "read_geometry_asset", {"asset_ref": imported["asset_ref"]})
        if args.anonymous:
            asset = anonymize_asset(asset)
            with session.locked_store() as store, store.atomic():
                store.put_asset(asset["asset_ref"], asset)
        entity_id = "anonymous-object" if args.anonymous else "object"
        part_id = ANONYMOUS_PART if args.anonymous else PART
        call(session, "instantiate_geometry_asset", {
            "base_version": 0, "entity_id": entity_id, "asset_ref": asset["asset_ref"],
            "translation_m": [0, 0, 0],
        })
        print("Local coordinates, metres, Z up. Bounds:", asset["bounds_m"])
        for code, point in PROBES.items():
            leaf = region_for_point(session, point, entity_id, part_id)
            print(code, point, leaf["node"]["state"])
        slices(call(session, "read_geometry_asset", {"asset_ref": asset["asset_ref"]}))
        if args.image:
            render_sheet(session, args.image)
        if args.verify:
            mesh = source_mesh()
            print(f"{PART}: {len(mesh.faces)} source triangles, watertight={mesh.is_watertight}, "
                  f"{len(mesh.split(only_watertight=False))} connected component(s)")
            print(f"{PITCH_M} m; {asset['import_report']['voxel_count']} occupied voxels")
            for code, point in PROBES.items():
                region = region_for_point(session, point, entity_id, part_id)
                occupied = section_contains(mesh, point)
                state = region["node"]["state"]
                if state != ("solid" if occupied else "empty"):
                    raise ValueError(f"{code}: source occupancy {occupied} disagrees with {state}")
                print(f"{code}: source_inside={occupied}, {state}, depth={region['depth']}, "
                      f"morton={region['morton']}, bounds={region['world_bounds_m']}")
    finally:
        session.close()


if __name__ == "__main__":
    main()
