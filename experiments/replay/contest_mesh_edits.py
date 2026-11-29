"""Replay contest 07 on two fresh copies. Run python -m experiments.replay.contest_mesh_edits."""

import argparse
import base64
from contextlib import closing
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[2]
SOURCE = "GLTF/AI_Geometry_Input.glb"
UP = [0, 0, 1]
RAISE_M = 0.5
CUT_HEIGHT_M = 0.5


def call(session, name, *, note="", **args):
    reply = session.invoke(name, args, expected_revision=session.revision, source_message=note)
    if reply["status"] != "ok":
        raise RuntimeError(f"{name}: {reply['error']}")
    return reply["result"]


def export_part(session, entity_id, part_id, path=None):
    result = call(session, "model-export-geometry", entity_ids=[entity_id], part_ids=[part_id],
                  step=session.head, surface="source", mode="parts", verify_mesh=True)
    data = base64.b64decode(result["content_base64"], validate=True)
    if path:
        path.write_bytes(data)
        data = path.read_bytes()
    checks = result["mesh_verification"]
    assert sha256(data).hexdigest() == checks["sha256"]
    item, = checks["meshes"]
    assert item["watertight"] and item["winding_consistent"], item
    assert all(item[key] == 0 for key in (
        "duplicate_face_count", "degenerate_face_count", "boundary_edge_count", "nonmanifold_edge_count")), item
    scene = trimesh.load_scene(BytesIO(data), file_type="glb", process=False)
    transform, key = scene.graph[part_id]
    mesh = scene.geometry[key].copy()
    mesh.apply_transform(transform)
    mesh.vertices = mesh.vertices[:, [0, 2, 1]] * [1, -1, 1]  # glTF Y-up to AnGrid Z-up
    print(f"  {entity_id}/{part_id} {result['branch']}/{session.head}: {len(mesh.faces)} triangles, "
          f"bounds {mesh.bounds.tolist()}, volume {mesh.volume:.9f}, sha256 {checks['sha256']}")
    return mesh


def top_seed(session, part, bounds):
    top = bounds["max"][2]
    midpoint = (np.array(bounds["min"][:2]) + bounds["max"][:2]) / 2
    observation = call(session, "geometry-observe-cells", **part, axis="z", slice_m=top,
                       levels=17, max_nodes=4096)
    leaves = [c for c in observation["cells"] if c["state"] == "boundary"]
    leaves.sort(key=lambda c: np.linalg.norm(np.array(c["origin_m"][:2]) + c["size_m"] / 2 - midpoint))
    for leaf in leaves:
        offset = 0
        while offset is not None:
            page = call(session, "geometry-read-cell-surface", **part, depth=leaf["depth"],
                        morton=leaf["morton"], offset=offset)
            if page["evidence"]["patch_coverage"] != "complete_for_source_mesh":
                raise ValueError("Incomplete leaf surface evidence")
            for patch in page["patches"]:
                if (patch["dimension"] == 2 and np.allclose(patch["normal"], UP)
                        and np.allclose(np.array(patch["vertices_m"])[:, 2], top, rtol=0, atol=1e-9)):
                    print(f"  top slice: {len(leaves)} boundary leaves, chosen "
                          f"{leaf['depth']}/{leaf['morton']} at {leaf['size_m']} m, seed {patch['face_id']}")
                    return patch["face_id"]
            offset = page["next_offset"]
    raise ValueError(f"No top surface found on the searched leaves: {observation['stop_reason']}")


def raise_cube(session, original, directory, locate_seed=top_seed):
    part = dict(entity_id="cube", part_id="A002")
    call(session, "geometry-extract-part", base_version=session.world["version"], entity_id="model-A",
         part_id=part["part_id"], new_entity_id=part["entity_id"], note="独立取出原方体，保留原始世界姿态。")
    bounds = call(session, "query_entity_bounds", **part)["source_geometry_bounds_local_m"]
    seed = locate_seed(session, part, bounds)
    selection = call(session, "geometry-inspect-planar-patch", **part, seed_face_id=seed)
    np.testing.assert_allclose(selection["normal"], UP)
    np.testing.assert_allclose(selection["patch_area_m2"], 2.5 ** 2)
    print(f"  selected: {selection['selected_face_ids']}, {selection['patch_area_m2']} m2, "
          f"{selection['affected_adjacent_face_count']} incident side triangles")
    result = call(session, "geometry-offset-planar-patch", base_version=session.world["version"], **part,
                  asset_ref=selection["asset_ref"], seed_face_id=seed, offset_m=RAISE_M,
                  note="沿叶内源面法向抬升整块连通顶面 0.500 m，侧壁共用顶点随之伸长。")
    edit = result["step"]["geometry_edit"]
    print(f"  {selection['search_method']}: {selection['candidate_triangle_count']}/{selection['source_triangle_count']} "
          f"candidate faces; moved {edit['selected_vertex_count']}, fixed {edit['fixed_vertex_count']}, "
          f"errors {edit['max_offset_error_m']}/{edit['max_fixed_vertex_displacement_m']} m; after {edit['after_ref']}")
    mesh = export_part(session, **part, path=directory / "raised-cube.glb" if directory else None)
    expected = original.triangles.copy()
    top = expected[:, :, 2] == original.bounds[1, 2]
    expected[:, :, 2] += top * RAISE_M
    np.testing.assert_allclose(mesh.triangles, expected, rtol=0, atol=1e-7)
    np.testing.assert_allclose(mesh.extents, [2.5, 2.5, 3.0])
    np.testing.assert_allclose(mesh.volume, 18.75)


def cut_sphere(session, original, directory, *, keep_upper=False):
    part = dict(entity_id="model-A", part_id="A001")
    extent = call(session, "query_entity_bounds", **part)
    bottom = extent["source_geometry_bounds_local_m"]["min"][2]
    cut_z = original.bounds[0, 2] + CUT_HEIGHT_M
    plane = dict(plane_normal=UP, plane_point_m=[0, 0, bottom + CUT_HEIGHT_M])
    section = call(session, "geometry-measure-section", **part, coordinate_space="asset_local", **plane)
    assert section["complete_for_section"] and section["area_status"] == "determined"
    assert len(section["contours"]) == 1 and section["contours"][0]["closed"]
    print(f"  bottom {bottom}, occupied lower {extent['occupied_representation_bounds_local_m']['min'][2]}, "
          f"section {section['section_area_m2']:.9f} m2")
    side = {"keep_side": "positive"} if keep_upper else {"positive_entity_id": "upper"}
    result = call(session, "geometry-split-part", base_version=session.world["version"], **part, **side, **plane,
                  note="按源球底以上 0.500 m 的水平面切割，封闭切口。")
    edit = result["step"]["geometry_edit"]
    print(f"  {edit['search_method']}: {edit['candidate_triangle_count']}/{edit['source_triangle_count']} "
          f"candidate faces, {edit['seam_edge_count']} seam edges, "
          f"{edit['retained_ref'] if keep_upper else edit['separated_ref']}")
    upper = export_part(session, part["entity_id"] if keep_upper else "upper", "A001",
                        directory / "capped-sphere.glb" if directory else None)
    cap = edit["positive"]["cap_face_ids"]
    cap_area = upper.area_faces[cap].sum()
    np.testing.assert_allclose(upper.triangles[cap, :, 2], cut_z, rtol=0, atol=1e-7)
    np.testing.assert_allclose(upper.face_normals[cap, 2], -1)
    np.testing.assert_allclose(cap_area, section["section_area_m2"], rtol=0, atol=1e-6)
    np.testing.assert_allclose(upper.bounds[:, 2], [cut_z, original.bounds[1, 2]], rtol=0, atol=1e-7)
    np.testing.assert_allclose(upper.volume, edit["positive_volume_m3"], rtol=0, atol=1e-6)
    # Compare every curved output face with its actual pre-edit parent triangle.
    labels = np.array([-1 if i is None else i for i in edit["positive"]["source_face_ids"]])
    curved = labels >= 0
    parents = original.triangles[labels[curved]]
    children = upper.triangles[curved]
    kept = original.triangles[:, :, 2].min(axis=1) >= cut_z
    assert set(labels[curved][kept[labels[curved]]]) == set(np.flatnonzero(kept))
    uncut = kept[labels[curved]]
    np.testing.assert_allclose(children[uncut], parents[uncut], rtol=0, atol=2e-7)
    distances = [np.linalg.norm(trimesh.triangles.closest_point(parents, children[:, k]) - children[:, k], axis=1)
                 for k in range(3)]
    error = np.max(distances)
    assert error < 2e-7, error
    # A line cutting two edges at fractional lengths u and v cuts off u*v of
    # that triangle's area. Check coverage independently for every parent face.
    z0, z1, z2 = np.sort(original.triangles[:, :, 2], axis=1).T
    fraction = (z0 >= cut_z).astype(float)
    top_only = (z1 < cut_z) & (cut_z < z2)
    fraction[top_only] = ((z2[top_only] - cut_z) ** 2 /
                          ((z2[top_only] - z0[top_only]) * (z2[top_only] - z1[top_only])))
    top_pair = (z0 < cut_z) & (cut_z <= z1)
    fraction[top_pair] = 1 - ((cut_z - z0[top_pair]) ** 2 /
                              ((z2[top_pair] - z0[top_pair]) * (z1[top_pair] - z0[top_pair])))
    recovered = np.bincount(labels[curved], weights=upper.area_faces[curved], minlength=len(original.faces))
    max_area_error = np.max(np.abs(recovered - fraction * original.area_faces))
    assert max_area_error < 1e-8, max_area_error
    print(f"  cap {len(cap)} triangles, {cap_area:.9f} m2; {sum(uncut)} intact source triangles, "
          f"{sum(~uncut)} clipped triangles; max vertex distance to its parent {error:.3g} m, "
          f"max per-parent area difference {max_area_error:.3g} m2")
    return edit


def run(task, pitch, directory):
    with closing(Session(read_json(ROOT / "examples/m1/empty.json"))) as session:
        asset = call(session, "import_model", source_path=SOURCE, part_ids=["A001", "A002"], voxel_size_m=pitch)
        matrix = asset["source"]["source_to_asset"]
        placement = [-matrix[k] for k in (3, 7, 11)]
        call(session, "instantiate_geometry_asset", base_version=0, entity_id="model-A",
             asset_ref=asset["asset_ref"], translation_m=placement)
        print(f"{task}: {asset['source']['sha256']} at {asset['asset_ref']}, pitch {pitch} m")
        part_id = "A002" if task == "cube" else "A001"
        original = export_part(session, "model-A", part_id)
        official = trimesh.load_scene(ROOT / "competition/AI-Geometry-Models" / SOURCE, process=False)
        transform, key = official.graph[part_id]
        reference = official.geometry[key].copy()
        reference.apply_transform(transform)
        np.testing.assert_allclose(original.triangles, reference.triangles[:, :, [0, 2, 1]] * [1, -1, 1],
                                   rtol=0, atol=1e-7)
        if task == "cube":
            raise_cube(session, original, directory)
        else:
            cut_sphere(session, original, directory)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--task", choices=["cube", "sphere", "both"], default="both")
    parser.add_argument("--pitch", type=float, default=.25)
    parser.add_argument("--output-dir", type=Path, help="save both validated GLB meshes")
    args = parser.parse_args()
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    for task in (("cube", "sphere") if args.task == "both" else (args.task,)):
        run(task, args.pitch, args.output_dir)
