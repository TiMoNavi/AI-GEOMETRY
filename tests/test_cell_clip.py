"""Conservative plane clipping of selected voxel material and its saved asset."""

from contextlib import closing
from fractions import Fraction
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
from angrid.geometry.editing.cell_clip import build_cell_clip
from angrid.geometry.queries.cell_measurements import measure_selection
from angrid.geometry.queries.cell_selection import walk_selection


SOURCE = "sha256:" + "f" * 64
TREE = {"origin_m": [0, 0, 0], "root_size_m": 1, "max_depth": 0}


def leaf(depth=0, morton=0, state="solid"):
    return {"depth": depth, "morton": morton, "state": state}


def clip(point, normal, tree=TREE, cells=None, **options):
    walk = {"complete": True, "frontier": [], "regions": [{"depth": 0, "morton": 0}],
            "cells": [leaf()] if cells is None else cells}
    return build_cell_clip(tree, walk, plane_point_m=point, plane_normal=normal,
                           source_asset_ref=SOURCE, source_part_id="input", **options)


def measure(asset, regions=None):
    _, tree, reader = next(octree_parts(asset, "clip"))
    return measure_selection(tree, walk_selection(tree, reader, regions))["volume_interval_m3"]


class CellClipTests(unittest.TestCase):
    def test_mesh_free_half_clip_both_sides_and_plane_coincidence(self):
        for keep, base in (("positive", .5), ("negative", 0)):
            with self.subTest(keep=keep):
                asset = clip([0, 0, .5], [0, 0, 2], keep_side=keep, extra_levels=1)
                self.assertEqual(measure(asset), [.5, .5])
                self.assertEqual(asset["voxel_bounds_m"], {"min": [0, 0, base], "max": [1, 1, base + .5]})
                self.assertEqual(asset["parts"][0]["octree"]["boundary_cells"], 0)
                self.assertEqual(asset["source"]["keep_side"], keep)
        self.assertEqual(measure(clip([0, 0, 0], [0, 0, 7])), [1, 1])
        with self.assertRaisesRegex(WorldError, "empty"):
            clip([1, 0, 0], [1, 0, 0])
        with self.assertRaisesRegex(WorldError, "empty"):
            clip([1, 1, 1], [1, 1, 1])

    def test_oblique_plane_regularized_and_monotonically_tighter(self):
        # In the unit box, x+y+z <= 1 is a tetrahedron of volume 1/6.
        old = [0., 1.]
        for levels in range(5):
            asset = clip([1, 0, 0], [1, 1, 1], keep_side="negative", extra_levels=levels)
            interval = measure(asset)
            self.assertLessEqual(interval[0], Fraction(1, 6))
            self.assertGreaterEqual(interval[1], Fraction(1, 6))
            self.assertTrue(old[0] <= interval[0] <= interval[1] <= old[1])
            old = interval
        self.assertLess(old[1]-old[0], .1)
        sub = {"depth": 4, "morton": _morton_path((15, 0, 0), 4)}
        self.assertEqual(measure(asset, [sub]), [0, 1 / 4096])

    def test_uncertain_input_never_becomes_solid_when_refined(self):
        nodes = [leaf(1, 0, "unknown"), leaf(1, 1, "boundary"), leaf(1, 7)]
        tree = {**TREE, "max_depth": 1}
        asset = clip([0, 0, .25], [0, 0, 1], tree=tree, cells=nodes, extra_levels=1)
        self.assertEqual(measure(asset), [.125, .25])
        self.assertEqual(measure(asset, [{"depth": 1, "morton": 1}]), [0, .0625])
        self.assertIn(leaf(1, 7), asset["parts"][0]["octree"]["nodes"])
        self.assertEqual(asset["parts"][0]["octree"]["boundary_cells"], 0)
        full = clip([0, 0, -1], [0, 0, 1], tree=tree, cells=nodes)
        self.assertIn(leaf(1, 1, "boundary"), full["parts"][0]["octree"]["nodes"])

    def test_mixed_depth_matches_dense_cell_corner_oracle_at_large_origin(self):
        origin = [2.**38, -.375, 1.25]
        tree = {"origin_m": origin, "root_size_m": 1, "max_depth": 3}
        cells = [leaf(1, 0), leaf(1, 2, "unknown"), leaf(3, 358), leaf(3, 359, "boundary")]
        point = [origin[0] + .25, origin[1] + .375, origin[2] + .25]
        normal = [-1.25, .75, 1.]
        asset = clip(point, normal, tree=tree, cells=cells)
        lower = upper = 0
        for coord in product(range(8), repeat=3):
            address = _morton_path(coord, 3)
            src = next((cell["state"] for cell in cells
                        if address >> (3 * (3 - cell["depth"])) == cell["morton"]), "empty")
            corners = [sum(n * (o + (v + d) / 8 - p) for v, d, n, p, o in zip(coord, delta, normal, point, origin))
                       for delta in product((0, 1), repeat=3)]
            lower += min(corners) >= 0 and src == "solid"
            upper += max(corners) > 0 and src != "empty"
        self.assertEqual(measure(asset), [lower / 512, upper / 512])

    def test_explicit_failures_and_reopen(self):
        with self.assertRaisesRegex(WorldError, "max_output_nodes"):
            clip([0, 0, .5], [0, 0, 1], extra_levels=1, max_output_nodes=4)
        with self.assertRaisesRegex(WorldError, "nonzero"):
            clip([0, 0, 0], [0, 0, 0])
        with self.assertRaisesRegex(WorldError, "finite"):
            clip([0, 0, float("nan")], [0, 0, 1])
        with self.assertRaisesRegex(WorldError, "depth"):
            clip([0, 0, 0], [0, 0, 1], extra_levels=18)
        with self.assertRaisesRegex(WorldError, "complete selection"):
            build_cell_clip(TREE, {"complete": False, "frontier": [{"depth": 0, "morton": 0}]},
                            plane_point_m=[0, 0, .5], plane_normal=[0, 0, 1],
                            source_asset_ref=SOURCE, source_part_id="input")
        asset = clip([0, 0, .5], [0, 0, -1], extra_levels=1)
        with TemporaryDirectory() as folder:
            db = Path(folder, "half.sqlite")
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as session:
                session._store.put_asset(asset["asset_ref"], asset)
                reply = session.invoke("instantiate_geometry_asset", {"entity_id": "kept", "asset_ref": asset["asset_ref"],
                                       "base_version": 0, "translation_m": [0, 0, 0]}, expected_revision=session.revision)
                self.assertEqual(reply["status"], "ok", reply.get("error"))
            with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as reopened:
                selection = {"entity_id": "kept", "part_id": "clip", "asset_ref": asset["asset_ref"]}
                reply = reopened.invoke("geometry-measure-cells", {"selection": selection})
                self.assertEqual(reply["result"]["volume_interval_m3"], [.5, .5])
                self.assertEqual(reply["result"]["source_triangle_reads"], 0)
