from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from angrid.geometry.queries.geometry_inspection import query_entity_bounds
from angrid.application.session import Session
from angrid.persistence.records import replay
from angrid.geometry.editing.operations import create_assembly, reparent_entity, select_top, translate
from angrid.geometry.queries.queries import query_cube_clearance
from angrid.visualization.render import render_views
from angrid.geometry.queries.scene_distance import query_scene_distance
from angrid.core.errors import WorldError
from angrid.core.world import (assembly_members, cell_corner_m, geometry_entity_ids, geometry_world,
                               load_world, validate_world, world_translations)


EXAMPLES = Path(__file__).resolve().parents[1] / "examples" / "m1"


class AssemblyTests(unittest.TestCase):
    def setUp(self):
        self.world = load_world(EXAMPLES / "offset.json")
        self.cube = self.world["entities"][0]["id"]

    def test_nested_moves_cover_each_geometry_once_and_query_same_world_point(self):
        w = create_assembly(self.world, 0, "cabinet", [10, 0, 0])
        w = create_assembly(w, 1, "door", [0, -3, 0], "cabinet")
        w = reparent_entity(w, 2, self.cube, "door")
        self.assertEqual(assembly_members(w)["children"][0]["id"], "cabinet")
        self.assertEqual(assembly_members(w, "cabinet")["children"][0]["world_translation_m"], [10, -3, 0])
        self.assertEqual(geometry_entity_ids(w, ["cabinet", "door", self.cube]), [self.cube])
        self.assertEqual(cell_corner_m(w, w["entities"][0]), (.625, -.75, 1.75))
        original = deepcopy(w)
        moved = translate(w, 3, ["cabinet", self.cube], [0, 1, .5], "m")
        self.assertEqual(w, original)
        self.assertEqual(moved["entities"][0], w["entities"][0])
        flat = geometry_world(moved)
        self.assertEqual([entity["id"] for entity in flat["entities"]], [self.cube])
        self.assertEqual(query_entity_bounds(moved, self.cube)["source_geometry_bounds_world_m"],
                         {"min": [.625, .25, 2.25], "max": [.875, .5, 2.5]})
        self.assertEqual(query_cube_clearance(moved, self.cube, [.75, .375, 2.375])["exact_distance_m"], -.125)
        self.assertEqual(query_scene_distance(moved, [10, 1, .5])["verdict"], "outside")
        self.assertEqual(select_top(moved), [self.cube])
        self.assertEqual(render_views(moved, ["cabinet"], ["front"], 64, 64),
                         render_views(flat, [self.cube], ["front"], 64, 64))
        moved = reparent_entity(moved, 4, "door", None)
        self.assertEqual(moved["entities"][2]["translation_m"], [10, -2, .5])
        self.assertEqual(geometry_world(moved)["entities"], flat["entities"])

    def test_keep_local_and_invalid_graphs(self):
        w = create_assembly(self.world, 0, "parent", [1, 2, 3])
        local = w["entities"][0]["translation_m"]
        w = reparent_entity(w, 1, self.cube, "parent", keep_world=False)
        self.assertEqual(w["entities"][0]["translation_m"], local)
        self.assertEqual(world_translations(w)[self.cube], tuple(t + d for t, d in zip(local, [1, 2, 3])))
        for target, parent in (("parent", self.cube), (self.cube, self.cube), (self.cube, "missing")):
            with self.subTest(target=target, parent=parent), self.assertRaises(WorldError):
                reparent_entity(w, 2, target, parent)
        with self.assertRaises(WorldError):
            create_assembly(w, 2, "parent")
        with self.assertRaises(WorldError):
            validate_world({**w, "format_version": 2})
        empty = create_assembly(load_world(EXAMPLES / "empty.json"), 0, "empty")
        self.assertEqual(query_scene_distance(empty, [0, 0, 0])["verdict"], "empty")
        self.assertEqual(geometry_entity_ids(empty, ["empty"]), [])
        very_distant = create_assembly(self.world, 0, "far", [1e30, 0, 0])
        with self.assertRaisesRegex(WorldError, "precision"):
            reparent_entity(very_distant, 1, self.cube, "far")

    def test_registered_operations_reopen_and_query_historical_nested_pose(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "assembly.angrid"
            session = Session(self.world, db_path=path)
            try:
                def write(name, **args):
                    reply = session.invoke(name, {"base_version": session.world["version"], **args},
                                           expected_revision=session.revision)
                    self.assertEqual(reply["status"], "ok", reply)

                write("geometry-create-assembly", entity_id="cabinet", translation_m=[1, 0, 0])
                write("geometry-reparent-entity", entity_id=self.cube, parent_id="cabinet")
                write("translate", ids=["cabinet", self.cube], delta=[2, 0, 0], unit="m")
                record = session.record
                self.assertEqual(replay(record)[0], session.world)
            finally:
                session.close()
            reopened = Session(self.world, db_path=path)
            try:
                for step, x in ((2, .625), (3, 2.625)):
                    reply = reopened.invoke("resolve_region", {"entity_id": self.cube, "branch": "main", "step": step})
                    self.assertEqual(reply["result"]["world_bounds_m"]["min"][0], x)
                result = reopened.invoke("geometry-list-children", {"entity_id": "cabinet"})
                self.assertEqual(result["result"]["children"][0]["id"], self.cube)
            finally:
                reopened.close()

    def test_registered_assembly_bounds_keep_distinct_extents_and_local_precision(self):
        session = Session(self.world)
        self.addCleanup(session.close)

        def call(name, **args):
            reply = session.invoke(name, args, expected_revision=session.revision)
            self.assertEqual(reply["status"], "ok", reply.get("error"))
            return reply["result"]

        call("geometry-create-assembly", entity_id="cabinet", translation_m=[1e16, -10, 3], base_version=0)
        call("geometry-create-assembly", entity_id="drawer", parent_id="cabinet",
             translation_m=[1, 2, 0], base_version=1)
        call("geometry-reparent-entity", entity_id=self.cube, parent_id="drawer", keep_world=False,
             base_version=2)
        cube_bounds = call("query_entity_bounds", entity_id="cabinet")
        self.assertEqual(cube_bounds["source_geometry_bounds_local_m"],
                         {"min": [1.625, 1.25, 1.75], "max": [1.875, 1.5, 2]})
        self.assertEqual(cube_bounds["occupied_representation_dimensions_m"], [.25] * 3)
        self.assertEqual(call("query_entity_bounds", entity_id="drawer")["source_geometry_bounds_local_m"],
                         {"min": [.625, -.75, 1.75], "max": [.875, -.5, 2]})

        # The non-cell-aligned plate separates the source surface and occupied voxel extents.
        ref = call("geometry-create-plate", width_m=.1, depth_m=.1, thickness_m=.01,
                   voxel_size_m=.015625)["asset_ref"]
        call("instantiate_geometry_asset", asset_ref=ref, entity_id="plate", translation_m=[4, 2, 3],
             base_version=3)
        call("geometry-reparent-entity", entity_id="plate", parent_id="cabinet", keep_world=False,
             base_version=4)
        group = call("query_entity_bounds", entity_id="cabinet")
        self.assertEqual(group["geometry_entity_count"], 2)
        self.assertFalse(group["empty"])
        self.assertEqual(group["source_geometry_bounds_local_m"],
                         {"min": [1.625, 1.25, 1.75], "max": [4.1, 2.1, 3.01]})
        self.assertEqual(group["occupied_representation_bounds_local_m"],
                         {"min": [1.625, 1.25, 1.75], "max": [4.109375, 2.109375, 3.015625]})
        self.assertEqual(group["source_geometry_bounds_world_m"],
                         {"min": [1e16 + 2, -8.75, 4.75], "max": [1e16 + 4, -7.9, 6.01]})
        self.assertEqual(group["occupied_representation_bounds_world_m"],
                         {"min": [1e16 + 2, -8.75, 4.75], "max": [1e16 + 4, -7.890625, 6.015625]})

        call("geometry-reparent-entity", entity_id="plate", parent_id=self.cube, keep_world=False,
             base_version=5)
        mixed = call("query_entity_bounds", entity_id="cabinet")
        self.assertEqual(mixed["geometry_entity_count"], 2)
        self.assertEqual(mixed["source_geometry_bounds_local_m"],
                         {"min": [1.625, 1.25, 1.75], "max": [5.225, 3.6, 4.01]})

        empty = call("query_entity_bounds", entity_id="cabinet", branch="main", step=2)
        self.assertTrue(empty["empty"])
        self.assertEqual(empty["geometry_entity_count"], 0)
        for kind in ("source_geometry", "occupied_representation"):
            self.assertIsNone(empty[f"{kind}_dimensions_m"])
            for frame in ("local", "world"):
                self.assertIsNone(empty[f"{kind}_bounds_{frame}_m"])
        error = session.invoke("query_entity_bounds", {"entity_id": "cabinet", "part_id": "plate"})
        self.assertEqual(error["status"], "failed")
        self.assertIn("member entity", error["error"])
