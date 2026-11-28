from pathlib import Path
from tempfile import TemporaryDirectory
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest
from unittest.mock import patch

import trimesh

from angrid.geometry.queries.geometry_area import measure_source_surface_area
from angrid.application.session import Session
from angrid.importers.gltf import MODEL_ROOT
from angrid.core.world import read_json


ROOT = Path(__file__).resolve().parents[1]
EMPTY = ROOT / "examples" / "m1" / "empty.json"


class GeometrySurfaceAreaToolTests(unittest.TestCase):
    def setUp(self):
        self.session = Session(read_json(EMPTY))
        self.addCleanup(self.session.close)

    def import_and_place(self, mesh):
        with TemporaryDirectory(dir=MODEL_ROOT) as directory:
            source_path = Path(directory) / "surface-area-test.glb"
            source_path.write_bytes(trimesh.Scene(mesh).export(file_type="glb"))
            imported = self.session.invoke("import_model", {
                "source_path": str(source_path), "voxel_size_m": 0.5,
            }, expected_revision=self.session.revision)
        self.assertEqual(imported["status"], "ok", imported)
        part_id = imported["result"]["parts"][0]["part_id"]
        placed = self.session.invoke("instantiate_geometry_asset", {
            "base_version": self.session.world["version"],
            "asset_ref": imported["result"]["asset_ref"],
            "entity_id": "measured", "translation_m": [3, -2, 5],
        }, expected_revision=self.session.revision)
        self.assertEqual(placed["status"], "ok", placed)
        return part_id

    def measure(self, part_id, *, step=1):
        return self.session.invoke("geometry-measure-surface-area", {
            "branch": "main", "step": step, "entity_id": "measured", "part_id": part_id,
        })

    def test_measures_complete_source_triangle_area_independent_of_voxel_size_and_translation(self):
        mesh = trimesh.creation.box(extents=[2, 2, 2])
        part_id = self.import_and_place(mesh)

        response = self.measure(part_id)

        self.assertEqual(response["status"], "ok", response)
        result = response["result"]
        self.assertAlmostEqual(result["surface_area_m2"], 24)
        self.assertEqual(result["unit"], "m^2")
        self.assertEqual(result["geometry_basis"], "hash_verified_source_triangles")
        self.assertEqual(result["source_triangle_count"], 12)
        self.assertEqual(result["degenerate_triangle_count"], 0)
        self.assertTrue(result["source_complete"])
        self.assertEqual(result["translation_m"], [3, -2, 5])
        self.assertEqual(response["state"]["head"], 1)

    def test_area_is_snapshot_bound_after_entity_translation(self):
        part_id = self.import_and_place(trimesh.creation.box(extents=[2, 2, 2]))
        initial = self.measure(part_id)
        moved = self.session.invoke("translate", {
            "base_version": self.session.world["version"], "ids": ["measured"],
            "unit": "m", "delta": [10, 0, 0],
        }, expected_revision=self.session.revision)
        self.assertEqual(moved["status"], "ok", moved)

        historic = self.measure(part_id, step=1)
        current = self.measure(part_id, step=2)

        self.assertEqual(historic["result"]["surface_area_m2"], initial["result"]["surface_area_m2"])
        self.assertEqual(historic["result"]["world_version"], 1)
        self.assertEqual(current["result"]["world_version"], 2)
        self.assertEqual(current["result"]["translation_m"], [13, -2, 5])

    def test_cache_reuses_concurrent_reads_and_rotations_with_independent_receipts(self):
        part_id = self.import_and_place(trimesh.creation.box(extents=[2, 2, 2]))
        barrier = Barrier(4)

        def concurrent_read():
            barrier.wait(timeout=10)
            return self.measure(part_id)["result"]

        with patch("angrid.application.session.measure_source_surface_area", wraps=measure_source_surface_area) as work:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(concurrent_read) for _ in range(4)]
                results = [f.result(timeout=10) for f in futures]
            self.assertEqual(work.call_count, 1)
            observations = [result.pop("geometry_reads") for result in results]
            self.assertEqual(sum(item["surface_area_cache_hit"] for item in observations), 3)
            self.assertEqual(sum(result.pop("source_triangle_reads") for result in results), 12)
            self.assertTrue(all(result == results[0] for result in results))
            results[0]["surface_area_m2"] = -1
            results[0]["translation_m"][0] = -100
            rotated = self.session.invoke("geometry-rotate", {
                "base_version": 1, "ids": ["measured"], "axis": "z",
                "angle_deg": 90, "pivot_m": [0, 0, 0],
            }, expected_revision=self.session.revision)
            self.assertEqual(rotated["status"], "ok", rotated)
            with patch.object(self.session._store, "surface_bytes", side_effect=AssertionError):
                repeated = self.measure(part_id)["result"]
                self.assertTrue(repeated.pop("geometry_reads")["surface_area_cache_hit"])
                self.assertEqual(repeated.pop("source_triangle_reads"), 0)
                self.assertEqual(repeated, results[1])
                rotated_area = self.measure(part_id, step=2)["result"]
            self.assertEqual(rotated_area["surface_area_m2"], 24)
            self.assertEqual(rotated_area["translation_m"], [2, 3, 5])
            self.assertEqual(work.call_count, 1)

    def test_cache_remeasures_after_an_edit_and_retains_the_old_step(self):
        def write(name, args):
            reply = self.session.invoke(name, args, expected_revision=self.session.revision)
            self.assertEqual(reply["status"], "ok", reply)
            return reply["result"]

        plate = write("geometry-create-plate", {"width_m": .125, "depth_m": .125, "thickness_m": .015625})
        write("instantiate_geometry_asset", {"base_version": 0, "asset_ref": plate["asset_ref"],
                                            "entity_id": "measured", "translation_m": [0, 0, 0]})
        with patch("angrid.application.session.measure_source_surface_area", wraps=measure_source_surface_area) as work:
            before = self.measure("plate")["result"]
            write("geometry-edit-plate-hole", {"base_version": 1, "entity_id": "measured", "width_m": .0625})
            after = self.measure("plate", step=2)["result"]
            self.assertNotEqual(before["asset_ref"], after["asset_ref"])
            self.assertAlmostEqual(after["surface_area_m2"],
                                   before["surface_area_m2"] - 2 * .0625 ** 2 + 4 * .0625 * .015625)
            cached = self.measure("plate")["result"]
            self.assertTrue(cached.pop("geometry_reads")["surface_area_cache_hit"])
            self.assertFalse(before.pop("geometry_reads")["surface_area_cache_hit"])
            self.assertEqual(cached, before)
            self.assertEqual(work.call_count, 2)

    def test_open_source_surface_area_is_measurable(self):
        mesh = trimesh.Trimesh(
            vertices=[[0, 0, 0], [1, 0, 0], [0, 1, 0]],
            faces=[[0, 1, 2]], process=False,
        )
        part_id = self.import_and_place(mesh)

        response = self.measure(part_id)

        self.assertEqual(response["status"], "ok", response)
        result = response["result"]
        self.assertAlmostEqual(result["surface_area_m2"], 0.5)
        self.assertFalse(self.session._store.get_asset(result["asset_ref"])["parts"][0]["closed_mesh"])

    def test_rejects_unknown_part_and_geometry_without_an_imported_surface(self):
        part_id = self.import_and_place(trimesh.creation.box(extents=[2, 2, 2]))
        unknown = self.measure("missing-part")
        self.assertEqual(unknown["status"], "failed")
        self.assertIn("unknown part_id", unknown["error"])

        cube_session = Session(read_json(EMPTY))
        self.addCleanup(cube_session.close)
        cube = cube_session.invoke("generate_stack", {"base_version": cube_session.world["version"], "size": 1},
                                   expected_revision=cube_session.revision)
        self.assertEqual(cube["status"], "ok", cube)
        unsupported = cube_session.invoke("geometry-measure-surface-area", {
            "branch": "main", "step": 1, "entity_id": "cube-0-0-0", "part_id": part_id,
        })
        self.assertEqual(unsupported["status"], "failed")
        self.assertIn("requires imported source geometry", unsupported["error"])


if __name__ == "__main__":
    unittest.main()
