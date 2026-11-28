"""Rebuild the two official task 07 deliverables and audit the written files."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

import numpy as np
import trimesh

from angrid.application.session import Session
from angrid.core.world import read_json
from experiments.replay.contest_mesh_edits import ROOT, SOURCE, call, cut_sphere, export_part, raise_cube


OFFICIAL = ROOT / "competition/AI-Geometry-Models" / SOURCE
OUTPUT = ROOT / "outputs/task07-acceptance"
FILES = {"A002": "raised-cube.glb", "A001": "capped-sphere.glb"}
LENGTH_M = 0.001
EXPORT_M = 2e-7
AREA_M2 = 1e-6
VOLUME_M3 = 1e-6


def load_mesh(path, node):
    scene = trimesh.load_scene(path, process=False)
    transform, key = scene.graph[node]
    mesh = scene.geometry[key].copy()
    mesh.apply_transform(transform)
    mesh.vertices = mesh.vertices[:, [0, 2, 1]] * [1, -1, 1]
    return mesh


def edit_copy(node, directory):
    with closing(Session(read_json(ROOT / "examples/m1/empty.json"))) as session:
        call(session, "history_read")
        asset = call(session, "import_model", source_path=SOURCE, part_ids=["A001", "A002"], voxel_size_m=.25)
        origin = asset["source"]["source_to_asset"]
        call(session, "instantiate_geometry_asset", base_version=0, entity_id="model-A", asset_ref=asset["asset_ref"],
             translation_m=[-origin[i] for i in (3, 7, 11)])
        original = export_part(session, "model-A", node)
        np.testing.assert_allclose(original.triangles, load_mesh(OFFICIAL, node).triangles, atol=EXPORT_M, rtol=0)
        if node == "A002":
            raise_cube(session, original, directory)
            unchanged = export_part(session, "model-A", "A001")
            other_node = "A001"
            labels = None
        else:
            edit = cut_sphere(session, original, directory)
            labels = edit["positive"]["source_face_ids"]
            unchanged = export_part(session, edit["remaining_entity_id"], "A002")
            other_node = "A002"
        np.testing.assert_allclose(unchanged.triangles, load_mesh(OFFICIAL, other_node).triangles,
                                   atol=EXPORT_M, rtol=0)
        return {"source_asset": asset["asset_ref"], "source_sha256": asset["source"]["sha256"],
                "snapshot_after_original_placement": 1, "final_snapshot": session.head,
                "unedited_companion_verified_against_official": other_node}, labels


def topology(mesh, cap_mask):
    _, vertex = np.unique(mesh.triangles.reshape(-1, 3), axis=0, return_inverse=True)
    face = vertex.reshape(-1, 3)
    directed = face[:, [0, 1, 1, 2, 2, 0]].reshape(-1, 2)
    _, edge, incidences = np.unique(np.sort(directed, axis=1), axis=0, return_inverse=True, return_counts=True)
    signed = np.where(directed[:, 0] < directed[:, 1], 1, -1)
    winding = np.bincount(edge, weights=signed)
    cap_incidence = np.bincount(edge, weights=np.repeat(cap_mask, 3), minlength=len(incidences))
    seam = cap_incidence == 1
    result = {"triangle_count": len(face), "boundary_edges": int((incidences == 1).sum()),
              "nonmanifold_edges": int((incidences > 2).sum()), "winding_errors": int(np.count_nonzero(winding)),
              "duplicate_faces": len(face) - len(np.unique(np.sort(face, axis=1), axis=0)),
              "degenerate_faces": int(np.count_nonzero(mesh.area_faces <= 0)),
              "seam_edges": int(seam.sum()), "seam_winding_errors": int(np.count_nonzero(winding[seam]))}
    assert all(result[k] == 0 for k in ("boundary_edges", "nonmanifold_edges", "winding_errors",
                                         "duplicate_faces", "degenerate_faces", "seam_winding_errors")), result
    assert mesh.volume > 0
    return result


def clipped_reference(triangles, cut_z):
    # Clip each original face independently of the edit's seam, face map and cap triangulation.
    pieces, owners = [], []
    for index, tri in enumerate(triangles):
        vertices = []
        for a, b in zip(tri, tri[[1, 2, 0]]):
            if a[2] >= cut_z:
                vertices.append(a)
            if (a[2] < cut_z < b[2]) or (b[2] < cut_z < a[2]):
                vertices.append(a + (b - a) * ((cut_z - a[2]) / (b[2] - a[2])))
        for j in range(1, len(vertices) - 1):
            pieces.append([vertices[0], vertices[j], vertices[j + 1]])
            owners.append(index)
    pieces = np.array(pieces)
    area_vectors = np.cross(pieces[:, 1] - pieces[:, 0], pieces[:, 2] - pieces[:, 0]) / 2
    areas = np.bincount(owners, weights=np.linalg.norm(area_vectors, axis=1), minlength=len(triangles))
    # Integrate the vector field (0,0,z-cut_z) over the clipped source faces.
    volume = np.dot(area_vectors[:, 2], pieces[:, :, 2].mean(axis=1) - cut_z)
    return areas, float(area_vectors[:, 2].sum()), float(volume)


def sphere_audit(source, mesh, labels):
    z = source.bounds[0, 2] + .5
    cap = np.all(np.abs(mesh.triangles[:, :, 2] - z) < EXPORT_M, axis=1)
    mapping = np.array([-1 if label is None else label for label in labels])
    np.testing.assert_array_equal(cap, mapping == -1)
    assert cap.any() and np.all(mesh.face_normals[cap, 2] < -1 + 1e-12)
    curved = ~cap
    owner = mapping[curved]
    assert np.all((0 <= owner) & (owner < len(source.faces)))
    parent, child = source.triangles[owner], mesh.triangles[curved]
    intact = parent[:, :, 2].min(axis=1) >= z
    assert np.all(np.einsum("ij,ij->i", source.face_normals[owner], mesh.face_normals[curved]) > 0)
    np.testing.assert_allclose(child[intact], parent[intact], rtol=0, atol=EXPORT_M)
    error = max(np.linalg.norm(trimesh.triangles.closest_point(parent, child[:, k]) - child[:, k], axis=1).max()
                for k in range(3))
    expected, section, volume = clipped_reference(source.triangles, z)
    recovered = np.bincount(owner, weights=mesh.area_faces[curved], minlength=len(source.faces))
    parent_area_error = np.abs(recovered - expected).max()
    area = float(mesh.area_faces[cap].sum())
    np.testing.assert_allclose(mesh.bounds[:, 2], [z, source.bounds[1, 2]], rtol=0, atol=EXPORT_M)
    assert error <= EXPORT_M and parent_area_error <= 1e-8 and abs(area - section) <= AREA_M2
    assert abs(mesh.volume - volume) <= VOLUME_M3
    stats = topology(mesh, cap)
    assert stats["seam_edges"] > 0
    return {"topology": stats, "cut_z_m": float(z), "cap_area_m2": area, "reference_cap_area_m2": section,
            "reference_volume_m3": volume, "cap_faces": int(cap.sum()), "cap_normal": [0, 0, -1],
            "max_cap_plane_error_m": float(np.abs(mesh.triangles[cap, :, 2] - z).max()),
            "intact_faces": int(intact.sum()), "clipped_faces": int((~intact).sum()),
            "max_vertex_to_parent_m": float(error), "max_per_parent_area_error_m2": float(parent_area_error)}


def audit(directory, inputs, labels):
    report = {"task": "07", "passed": True, "frame": "world Z up, metres",
              "source": str(OFFICIAL.relative_to(ROOT).as_posix()), "official_sha256": sha256(OFFICIAL.read_bytes()).hexdigest(),
              "basis": "Source mesh edits and independent decoded GLB checks; 0.25 m octree indexes candidate surfaces.",
              "tolerances": {"official_length_m": LENGTH_M, "export_coordinates_m": EXPORT_M,
                             "cap_area_m2": AREA_M2, "volume_m3": VOLUME_M3, "per_parent_area_m2": 1e-8},
              "independent_session_inputs": inputs, "files": {}}
    for node, name in FILES.items():
        filename = directory / name
        source, mesh = load_mesh(OFFICIAL, node), load_mesh(filename, node)
        record = {"sha256": sha256(filename.read_bytes()).hexdigest(), "node": node,
                  "bounds_m": mesh.bounds.tolist(), "dimensions_m": mesh.extents.tolist(),
                  "volume_m3": float(mesh.volume)}
        if node == "A002":
            expected = source.triangles.copy()
            top = expected[:, :, 2] == source.bounds[1, 2]
            expected[:, :, 2] += .5 * top
            np.testing.assert_allclose(mesh.triangles, expected, atol=EXPORT_M, rtol=0)
            np.testing.assert_allclose(mesh.extents, [2.5, 2.5, 3.0], atol=LENGTH_M, rtol=0)
            assert abs(mesh.volume - 18.75) <= VOLUME_M3
            record.update(topology=topology(mesh, np.zeros(len(mesh.faces), dtype=bool)),
                          max_fixed_bottom_displacement_m=float(np.linalg.norm(
                              mesh.triangles[~top] - source.triangles[~top], axis=1).max()))
        else:
            # New files carry the face map in the delivered mesh itself. The saved
            # edit receipt remains an independent cross-check and supports older GLBs.
            span, = mesh.metadata["angrid"]["triangle_sources"]
            if "cut_provenance" in span:
                lineage = span["cut_provenance"]
                parent = lineage["parent"]
                assert parent["asset_ref"] == inputs["sphere"]["source_asset"] and parent["part_id"] == node
                assert parent["source_face_ids"] == labels
                assert lineage["side"] == "positive" and lineage["null_parent_face"] == "generated_planar_cap"
                evidence = lineage["localization"]
                assert evidence["cut_method"] == "octree" and evidence["candidate_cell_ranges"]
                assert 0 < evidence["candidate_face_count"] < len(source.faces)
                labels = parent["source_face_ids"]
            record.update(sphere_audit(source, mesh, labels))
        report["files"][name] = record
    report["sphere_source_face_ids_by_output_face"] = labels
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT)
    parser.add_argument("--verify-only", action="store_true", help="recheck GLBs against the official file and saved face map")
    args = parser.parse_args()
    directory = args.output_dir
    directory.mkdir(parents=True, exist_ok=True)
    report_path = directory / "readback.json"
    if args.verify_only:
        saved = json.loads(report_path.read_text(encoding="utf-8"))
        assert audit(directory, saved["independent_session_inputs"], saved["sphere_source_face_ids_by_output_face"]) == saved
    else:
        cube, _ = edit_copy("A002", directory)
        sphere, labels = edit_copy("A001", directory)
        report = audit(directory, {"cube": cube, "sphere": sphere}, labels)
        report_path.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {report_path}")


if __name__ == "__main__":
    main()
