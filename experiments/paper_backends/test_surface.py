import numpy as np
import pytest
import trimesh

from experiments.paper_backends.surface import build_distance_field


@pytest.fixture(scope="module")
def box_field():
    return build_distance_field(trimesh.creation.box().triangles, resolution=5)


def box_distance(points):
    q = np.abs(points) - .5
    return np.linalg.norm(np.maximum(q, 0), axis=1) + np.minimum(q.max(axis=1), 0)


def test_signed_thresholds_and_bounds_match_a_closed_box(box_field):
    points = np.vstack((np.random.default_rng(35).uniform(-.8, .8, (100, 3)),
                        [[0, 0, 0], [.5, 0, 0], [.625, 0, 0], [.375, 0, 0], [3, 0, 0]]))
    distances = box_distance(points)
    for threshold in (0, .125, -.125, float(np.nextafter(.125, 1))):
        reply = box_field.query(points, threshold)
        assert reply["corner_decisions"] > 0 and reply["exact_fallbacks"] > 0
        assert [r["meets_threshold"] for r in reply["results"]] == list(distances >= threshold)
        for row, distance in zip(reply["results"], distances):
            lo, hi = row["interval_m"]
            assert lo - 1e-15 <= distance <= hi + 1e-15


def test_dual_contour_tracks_rotated_source_and_face_witnesses():
    box = trimesh.creation.box()
    box.apply_transform(trimesh.transformations.rotation_matrix(np.radians(22), [0, 0, 1]))
    field = build_distance_field(box.triangles, resolution=6)
    output = field.dual_contour()
    mesh = trimesh.Trimesh(output["vertices_m"], output["faces"], process=False)
    assert mesh.is_watertight and mesh.is_winding_consistent and mesh.volume > 0
    corner_errors = [np.min(np.linalg.norm(mesh.vertices - corner, axis=1)) for corner in box.vertices]
    assert min(corner_errors) < 1e-10 and max(corner_errors) < float(field.pitch)
    for hit in output["source_edge_hits"]:
        faces = box.triangles[hit["face_ids"]]
        points = np.repeat([hit["point_m"]], len(faces), axis=0)
        assert np.max(np.linalg.norm(trimesh.triangles.closest_point(faces, points) - points, axis=1)) < 1e-10


def test_open_geometry_and_grid_work_limit():
    source = trimesh.creation.box().triangles
    with pytest.raises(ValueError, match="certified closed solid"):
        build_distance_field(source[:-1])
    with pytest.raises(ValueError, match="work budget"):
        build_distance_field(source, resolution=32)


def test_thin_slot_remains_void_when_the_coarse_field_has_no_slot_vertex():
    bodies = []
    for center in (-.252, .252):
        box = trimesh.creation.box(extents=(.496, 1, 1))
        box.apply_translation([center, 0, 0])
        bodies.append(box.triangles)
    field = build_distance_field(np.concatenate(bodies), resolution=4)
    row, = field.query([[0, 0, 0]], .001)["results"]
    assert row["meets_threshold"] and row["method"] == "source_triangles"
    assert np.isclose(row["interval_m"][0], .004)
    output = field.dual_contour()
    mesh = trimesh.Trimesh(output["vertices_m"], output["faces"], process=False)
    assert len(mesh.split(only_watertight=False)) == 1 and not output["topology_certified"]
