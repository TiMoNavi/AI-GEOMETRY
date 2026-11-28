"""Compare two instances of a solid plate with an independently authored square-hole plate.

Run from the repository root with python -m experiments.geometry.voxedit_plate_reference.
All three instances are queried against their source surfaces at the same historical step.
The perforated plate supplies expected results for a future edit of A.
"""

from contextlib import closing
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

import trimesh

from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[2]
WIDTH = 0.125
THICKNESS = 0.015625
HOLE_WIDTH = 0.03125
PITCH = 0.0078125
INSTANCE_X = {"A": 0.0, "B": 0.25, "reference": 0.5}
# (x offset from the plate centre, signed distance to the perforated plate), in mm.
# All probes lie on the midplane. Positive distance is air inside the square hole.
PROBES_MM = ((0.0, 15.625), (14.6484375, 0.9765625),
             (16.6015625, -0.9765625), (46.875, -7.8125))


def perforated_plate():
    """Triangulate four rectangular strips on each cap and wind the inner walls inward."""
    corners = [(-1, -1), (1, -1), (1, 1), (-1, 1)]
    vertices = [(x * width / 2, y * width / 2, z)
                for z in (-THICKNESS / 2, THICKNESS / 2)
                for width in (WIDTH, HOLE_WIDTH)
                for x, y in corners]
    faces = []
    for i in range(4):
        j = (i + 1) % 4
        # Bottom outer, bottom inner, top outer and top inner loops begin at 0, 4, 8, 12.
        for a, b, c, d in [(i, j, 8 + j, 8 + i), (4 + j, 4 + i, 12 + i, 12 + j),
                           (8 + i, 8 + j, 12 + j, 12 + i), (j, i, 4 + i, 4 + j)]:
            faces.extend([(a, b, c), (a, c, d)])
    return trimesh.Trimesh(vertices=vertices, faces=faces, process=False)


def export_glb(mesh, path, expected_volume):
    assert mesh.is_watertight and mesh.is_winding_consistent, path
    assert isclose(mesh.volume, expected_volume, rel_tol=1e-12, abs_tol=0), (path, mesh.volume)
    # Author in AnGrid's Z-up convention, then express the same geometry in glTF's Y-up frame.
    mesh.apply_transform([[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]])
    scene = trimesh.Scene()
    scene.add_geometry(mesh, node_name="plate", geom_name="plate")
    path.write_bytes(scene.export(file_type="glb"))


def call(session, name, **args):
    reply = session.invoke(name, args, expected_revision=session.revision)
    if reply["status"] != "ok":
        raise RuntimeError(f"{name}: {reply['error']}")
    return reply["result"]


def populate(session, directory):
    solid_path = directory / "solid.glb"
    hole_path = directory / "square-hole.glb"
    solid = trimesh.creation.box(extents=[WIDTH, WIDTH, THICKNESS])
    export_glb(solid, solid_path, WIDTH**2 * THICKNESS)
    export_glb(perforated_plate(), hole_path, (WIDTH**2 - HOLE_WIDTH**2) * THICKNESS)
    solid_asset = call(session, "import_model", source_path=str(solid_path), voxel_size_m=PITCH)
    hole_asset = call(session, "import_model", source_path=str(hole_path), voxel_size_m=PITCH)
    for asset in (solid_asset, hole_asset):
        assert asset["parts"][0]["closed_mesh"]
        assert asset["bounds_m"] == {"min": [0, 0, 0], "max": [WIDTH, WIDTH, THICKNESS]}
    solid_ref, hole_ref = solid_asset["asset_ref"], hole_asset["asset_ref"]
    assert solid_ref != hole_ref
    references = {"A": solid_ref, "B": solid_ref, "reference": hole_ref}
    for entity_id, ref in references.items():
        call(session, "instantiate_geometry_asset", base_version=session.world["version"],
             asset_ref=ref, entity_id=entity_id, translation_m=[INSTANCE_X[entity_id], 0, 0])
    return references


def verify_snapshot(session, step, references):
    snapshot = call(session, "state_read", branch="main", step=step)
    entities = snapshot["world"]["entities"]
    assert {e["id"]: e["geometry_ref"] for e in entities} == references
    assert {e["id"]: e["translation_m"] for e in entities} == {
        entity_id: [x, 0, 0] for entity_id, x in INSTANCE_X.items()}
    assets = snapshot["geometry_assets"]
    assert set(assets) == set(references.values())
    assert all(asset["voxel_size_m"] == PITCH for asset in assets.values())
    rows = []
    for offset_mm, hole_distance_mm in PROBES_MM:
        row = []
        for entity_id, x in INSTANCE_X.items():
            result = call(session, "query_point_to_part", branch="main", step=step,
                          entity_id=entity_id, part_id="plate",
                          point_m=[x + WIDTH / 2 + offset_mm / 1000, WIDTH / 2, THICKNESS / 2])
            expected_mm = hole_distance_mm if entity_id == "reference" else -(THICKNESS / 2) * 1000
            expected_class = "inside" if expected_mm < 0 else "outside"
            assert (result["branch"], result["step"], result["world_version"]) == (
                "main", step, snapshot["world_version"])
            observed = result["point_classification"]
            assert observed == expected_class, (entity_id, offset_mm, observed, expected_class)
            for key, expected in (("signed_distance_m", expected_mm), ("unsigned_distance_m", abs(expected_mm))):
                measured_mm = result[key] * 1000
                assert isclose(measured_mm, expected, rel_tol=0, abs_tol=1e-8), (
                    entity_id, offset_mm, key, measured_mm, expected)
            row.append((observed, result["signed_distance_m"] * 1000))
        rows.append(row)
    return rows


def main():
    empty_world = read_json(ROOT / "examples/m1/empty.json")
    with TemporaryDirectory() as directory:
        database = Path(directory) / "plates.sqlite3"
        with closing(Session(empty_world, db_path=database)) as session:
            with TemporaryDirectory(dir=MODEL_ROOT) as model_dir:
                refs = populate(session, Path(model_dir))
            step = session.head
            rows = verify_snapshot(session, step, refs)
        with closing(Session(empty_world, db_path=database)) as reopened:
            assert reopened.head == step
            reopened_rows = verify_snapshot(reopened, step, refs)
            assert reopened_rows == rows
    print(f"main step {step}: solid A and B share one asset; the square-hole reference uses a second asset.")
    print("dx (mm)   A (class, signed mm)   B (class, signed mm)   reference (class, signed mm)")
    for (offset_mm, _), row in zip(PROBES_MM, rows):
        cells = [f"{classification} {distance:+.7f}" for classification, distance in row]
        print(f"{offset_mm:9.7f}  " + "  ".join(cells))
    print("SQLite reopen reproduced all 12 source-surface queries after the GLB files were removed.")


if __name__ == "__main__":
    main()
