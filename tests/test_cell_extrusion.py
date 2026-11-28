from contextlib import closing
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.errors import WorldError
from angrid.core.world import read_json
from angrid.geometry.assets.adaptive import octree_parts
from angrid.geometry.assets.voxel_assets import _morton_path
from angrid.geometry.editing.cell_extrusion import build_cell_extrusion
from angrid.geometry.queries.cell_measurements import measure_selection
from angrid.geometry.queries.cell_selection import walk_selection


TREE = {"origin_m": [-1, 2, 5], "max_depth": 2, "root_size_m": 4}
SOURCE = "sha256:" + "a" * 64


def extrusion(cells, tree=TREE, axis="z", start_m=5, end_m=9, **kwargs):
    walk = {"complete": True, "frontier": [], "regions": [{"depth": 0, "morton": 0}],
            "cells": cells}
    return build_cell_extrusion(tree, walk, axis=axis, start_m=start_m, end_m=end_m,
                                source_asset_ref=SOURCE, source_part_id="input", **kwargs)


def leaf(depth, key, state="solid"):
    return {"depth": depth, "morton": key, "state": state}


def measure(asset, *, regions=None, axis="z", slice_m=None):
    _, tree, read = next(octree_parts(asset, "extrusion"))
    walk = walk_selection(tree, read, regions, max_nodes=10000)
    return measure_selection(tree, walk, axis=axis, slice_m=slice_m)


class CellExtrusionTests(unittest.TestCase):
    def test_ring_remains_open_after_reverse_sweep_on_each_axis(self):
        for normal, axis in enumerate("xyz"):
            with self.subTest(axis=axis):
                cells = []
                u, v = [i for i in range(3) if i != normal]
                hole = [0, 0, 0]
                hole[u] = hole[v] = 1
                for a, b in product(range(4), repeat=2):
                    if a in (0, 3) or b in (0, 3):
                        coord = [0, 0, 0]
                        coord[u], coord[v] = a, b
                        cells.append(leaf(2, _morton_path(coord, 2)))
                start = TREE["origin_m"][normal]
                asset = extrusion(cells, axis=axis, start_m=start + 4, end_m=start)
                value = measure(asset, axis=axis, slice_m=start + 1)
                self.assertEqual(value["volume_interval_m3"], [48, 48])
                self.assertEqual(value["section"]["area_interval_m2"], [12, 12])
                for depth in range(4):
                    hole[normal] = depth
                    region = [{"depth": 2, "morton": _morton_path(hole, 2)}]
                    self.assertEqual(measure(asset, regions=region)["volume_interval_m3"], [0, 0])

    def test_fractional_end_layers_and_unknown_profile(self):
        # One proven square beside one unknown square. The sweep has one full
        # layer and two partial ones; the latter must not contribute inner volume.
        cells = [leaf(2, 0), leaf(2, 1, "unknown")]
        asset = extrusion(cells, start_m=5.25, end_m=7.5)
        self.assertEqual(measure(asset)["volume_interval_m3"], [1, 6])
        tree = asset["parts"][0]["octree"]
        self.assertEqual(tree["solid_cells"], 1)
        self.assertEqual(tree["boundary_cells"], 2)
        self.assertEqual(tree["unknown_cells"], 3)
        self.assertTrue(all("surface_refs" not in node for node in tree["nodes"]))

    def test_compressed_full_box_and_budgets(self):
        cells = [leaf(0, 0)]
        box = extrusion(cells, max_output_nodes=1)
        self.assertEqual(box["parts"][0]["octree"]["nodes"], [leaf(0, 0)])
        with self.assertRaisesRegex(WorldError, "max_output_nodes"):
            extrusion(cells, max_output_nodes=1, start_m=5.5)
        with self.assertRaisesRegex(WorldError, "voxel budget"):
            extrusion(cells, tree={**TREE, "max_depth": 12})
        with self.assertRaisesRegex(WorldError, "empty"):
            extrusion([])
        with self.assertRaisesRegex(WorldError, "distinct"):
            extrusion(cells, start_m=6, end_m=6)
        with self.assertRaisesRegex(WorldError, "complete selection"):
            build_cell_extrusion(TREE, {"complete": False, "frontier": [{"depth": 0, "morton": 0}]},
                                 axis="z", start_m=5, end_m=8, source_asset_ref=SOURCE, source_part_id="input")

    def test_extends_past_source_root_without_changing_uv_origin_or_finest_pitch(self):
        # Off-center input tile with world x in [0,1], y in [3,4].
        cells = [leaf(2, _morton_path((1, 1, 0), 2))]
        for start, end in ((15.5, 21.5), (4, -2)):
            with self.subTest(start=start, end=end):
                asset = extrusion(cells, start_m=start, end_m=end)
                self.assertEqual(asset["voxel_bounds_m"], {"min": [0, 3, min(start, end)],
                                                           "max": [1, 4, max(start, end)]})
                self.assertEqual(asset["voxel_size_m"], 1)
                self.assertEqual(measure(asset)["volume_interval_m3"], [6, 6])

    def test_asset_is_instantiable_and_reopens_with_no_mesh(self):
        asset = extrusion([leaf(2, 0)], start_m=6, end_m=8)
        with TemporaryDirectory() as folder:
            db = Path(folder, "extrusion.sqlite")
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as session:
                session._store.put_asset(asset["asset_ref"], asset)
                call = session.invoke("instantiate_geometry_asset",
                                      {"entity_id": "result", "asset_ref": asset["asset_ref"],
                                       "base_version": session.world["version"], "translation_m": [1, 0, 3]},
                                      expected_revision=session.revision)
                self.assertEqual(call["status"], "ok", call)
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as reopened:
                entity = reopened.world["entities"][0]
                self.assertEqual(entity["geometry_ref"], asset["asset_ref"])
                indexed = reopened._store.indexed_asset(entity["geometry_ref"], reopened._lock)
                self.assertEqual(measure(indexed)["volume_interval_m3"], [2, 2])
                self.assertNotIn("source_blob_ref", indexed)
                self.assertEqual(indexed["parts"][0]["triangle_count"], 0)

    def test_asset_creation_reports_snapshot_arguments_for_misplaced_world_version(self):
        with closing(Session(read_json(EMPTY_WORLD))) as session:
            result = session.invoke("geometry-extrude-cells", {
                "selection": {"entity_id": "target", "part_id": "part"}, "axis": "z",
                "start_m": 0, "end_m": .1, "base_version": 0}, expected_revision=session.revision)
            self.assertEqual(result["status"], "failed")
            self.assertIn("branch and step", result["error"])
            self.assertEqual(session.world["version"], 0)
