from copy import deepcopy
from unittest import TestCase

from angrid.geometry.assets.adaptive import IndexedAsset
from angrid.importers import import_model
from angrid.geometry.queries.recursive_observation import observe_cells
from angrid.core.errors import WorldError


def fixture(default="empty"):
    nodes = [
        {"depth": 0, "morton": 0, "child_mask": 0b1011},
        {"depth": 1, "morton": 0, "state": "solid"},
        {"depth": 1, "morton": 1, "child_mask": 0b111},
        {"depth": 1, "morton": 3, "state": "boundary", "surface_refs": [12345678]},
        {"depth": 2, "morton": 8, "state": "solid"},
        {"depth": 2, "morton": 9, "state": "unknown"},
        {"depth": 2, "morton": 10, "state": "empty"},
    ]
    return {"asset_ref": "fixture", "parts": [{"part_id": "anonymous", "octree": {
        "origin_m": [-1, -1, -1], "root_size_m": 2, "max_depth": 2,
        "default_leaf_state": default, "nodes": nodes}}]}


class RecursiveObservationTests(TestCase):
    def test_all_octants_states_and_real_resolution(self):
        asset = fixture()
        before = deepcopy(asset)
        result = observe_cells(asset, "anonymous", levels=2)
        cells = result["cells"]
        self.assertEqual(len(cells), 17)
        self.assertEqual([c["depth"] for c in cells], [0] + [1]*8 + [2]*8)
        self.assertEqual(cells[0]["state"], "mixed")
        self.assertEqual([(c["morton"], c["state"], c["stored"]) for c in cells[1:5]],
                         [(0, "solid", True), (1, "mixed", True), (2, "empty", False), (3, "boundary", True)])
        self.assertEqual([(c["state"], c["stored"]) for c in cells[9:13]],
                         [("solid", True), ("unknown", True), ("empty", True), ("empty", False)])
        self.assertEqual([s["size_m"] for s in result["level_summary"]], [2, 1, .5])
        self.assertTrue(result["complete"])
        self.assertEqual(result["frontier"], [])
        self.assertNotIn("surface_refs", cells[4])
        self.assertEqual(asset, before)
        implicit = observe_cells(fixture("unknown"), "anonymous", depth=1, morton=4)["cells"][0]
        self.assertEqual((implicit["state"], implicit["stored"]), ("unknown", False))

    def test_frontier_can_resume_original_request_without_overlap(self):
        asset = fixture()
        full = observe_cells(asset, "anonymous", levels=2)
        page = observe_cells(asset, "anonymous", levels=2, max_nodes=4)
        self.assertFalse(page["complete"])
        self.assertEqual(page["stop_reason"], "node_budget_reached")
        observed = list(page["cells"])
        for args in page["frontier"]:
            observed.extend(observe_cells(asset, "anonymous", **args)["cells"])
        key = lambda c: (c["depth"], c["morton"])
        self.assertEqual(sorted(observed, key=key), sorted(full["cells"], key=key))
        local = observe_cells(asset, "anonymous", depth=2, morton=0)
        self.assertEqual(local["resolved_root"], {"depth": 1, "morton": 0})
        self.assertEqual(local["returned_nodes"], 1)

    def test_indexed_reads_are_limited_to_actual_octants_and_historical_path(self):
        asset = fixture()
        tree = asset["parts"][0]["octree"]
        nodes = {(n["depth"], n["morton"]): n for n in tree.pop("nodes")}
        calls = []
        def read(part, depth, morton):
            calls.append((depth, morton))
            self.assertEqual(part, "anonymous")
            return nodes[(depth, morton)]
        indexed = IndexedAsset(asset, read)
        small = observe_cells(indexed, "anonymous", levels=2, max_nodes=1)
        self.assertEqual(calls, [(0, 0)])
        self.assertEqual(len(small["frontier"]), 8)
        calls.clear()
        result = observe_cells(indexed, "anonymous", depth=2, morton=15)
        self.assertEqual(calls, [(0, 0), (1, 1)])
        self.assertFalse(result["cells"][0]["stored"])

    def test_slice_boundary_half_open_and_limits(self):
        asset = fixture()
        for z, children in ((0, [4, 5, 6, 7]), (-1, [0, 1, 2, 3]), (1, [4, 5, 6, 7])):
            cells = observe_cells(asset, "anonymous", slice_m=z)["cells"]
            self.assertEqual([c["morton"] for c in cells[1:]], children)
        self.assertEqual(observe_cells(asset, "anonymous", slice_m=2)["cells"], [])
        for kwargs in ({"depth": 3}, {"depth": 1, "morton": 8}, {"max_nodes": 0},
                       {"max_nodes": 4097}, {"levels": True}, {"slice_m": float("nan")}, {"axis": "v"}):
            with self.assertRaises(WorldError):
                observe_cells(asset, "anonymous", **kwargs)

    def test_actual_anonymous_part_slice_uses_only_its_tree(self):
        asset, _ = import_model("GLTF/AI_Geometry_Input.glb", voxel_size_m=.2, part_ids=["B002"])
        tree = asset["parts"][0]["octree"]
        tree_only = {"asset_ref": asset["asset_ref"], "parts": [{"part_id": "anonymous", "octree": tree}]}
        result = observe_cells(tree_only, "anonymous", levels=tree["max_depth"], slice_m=.3, max_nodes=4096)
        self.assertTrue(result["complete"])
        self.assertEqual(result["level_summary"][-1]["size_m"], .2)
        self.assertTrue(any(c["state"] == "boundary" for c in result["cells"]))
        self.assertTrue(any(c["state"] == "empty" for c in result["cells"]))
        self.assertEqual(result["geometry_basis"], "stored_octree_cells")
