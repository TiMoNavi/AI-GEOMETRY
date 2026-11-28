import json
import unittest

from angrid.geometry.assets.dependencies import ParameterDependencyGraph
from angrid.core.errors import WorldError


def room_graph():
    graph = ParameterDependencyGraph()
    graph.add_parameter("width", 4.8)
    graph.add_parameter("depth", 4.0)
    graph.add_feature("window_center", {"width": 0.5})
    graph.add_feature("right_jamb", {"window_center": 1}, offset=0.7)
    graph.add_geometry("right_wall", ["width"])
    graph.add_geometry("picture", ["right_wall"])
    graph.add_geometry("opening", ["right_jamb", "window_center"], local_bounds_m=[
        {"min": [0, 0, 0], "max": [4, 0.2, 3]},
    ], octree_nodes=[{"asset_ref": "sha256:" + "0" * 64, "part_id": "wall", "depth": 1, "morton": 7}])
    graph.add_geometry("front_edge", ["depth"])
    return graph


class ParameterDependencyTests(unittest.TestCase):
    def test_width_edit_propagates_to_shifted_features_and_bound_geometry(self):
        graph = room_graph()
        receipt = graph.set_parameters({"width": 6.4})
        self.assertEqual(receipt["value_changes"]["width"], {"before": 4.8, "after": 6.4})
        self.assertEqual(receipt["value_changes"]["window_center"], {"before": 2.4, "after": 3.2})
        self.assertAlmostEqual(graph.value("right_jamb"), 3.9)
        geometry = receipt["affected_geometry"]
        self.assertEqual([item["geometry_id"] for item in geometry], ["right_wall", "picture", "opening"])
        self.assertTrue(geometry[0]["whole_geometry"])
        self.assertFalse(geometry[2]["whole_geometry"])
        self.assertEqual(geometry[2]["local_bounds_m"][0]["max"], [4, 0.2, 3])
        self.assertEqual(geometry[2]["octree_nodes"][0]["morton"], 7)

        geometry[2]["local_bounds_m"][0]["max"][0] = 100
        reverse = graph.set_parameters({"width": 4.8})
        self.assertEqual(reverse["affected_geometry"][2]["local_bounds_m"][0]["max"][0], 4)
        self.assertEqual(graph.value("window_center"), 2.4)

    def test_combined_edit_that_preserves_derived_value_skips_dependent_geometry(self):
        graph = ParameterDependencyGraph()
        graph.add_parameter("left", 0)
        graph.add_parameter("right", 5)
        graph.add_feature("width", {"right": 1, "left": -1})
        graph.add_geometry("width_label", ["width"])
        graph.add_geometry("wall", ["right", "width"])
        receipt = graph.set_parameters({"left": 2, "right": 7})
        self.assertEqual(set(receipt["value_changes"]), {"left", "right"})
        self.assertEqual([item["geometry_id"] for item in receipt["affected_geometry"]], ["wall"])
        self.assertEqual(graph.set_parameters({"right": 7}), {"value_changes": {}, "affected_geometry": []})

    def test_snapshot_round_trip_retains_edit_order_and_original_values(self):
        graph = room_graph()
        snapshot = graph.to_dict()
        restored = ParameterDependencyGraph.from_dict(json.loads(json.dumps(snapshot)))
        self.assertEqual(restored.to_dict(), snapshot)
        self.assertEqual(graph.set_parameters({"width": 5}), restored.set_parameters({"width": 5}))
        self.assertEqual(snapshot["nodes"][0]["value"], 4.8)

    def test_reject_missing_dependencies_cycles_and_malformed_scopes(self):
        graph = room_graph()
        before = graph.to_dict()
        node = {"asset_ref": "sha256:" + "0" * 64, "part_id": "wall", "depth": 2, "morton": 64}
        for options in [
            {"depends_on": ["missing"]},
            {"depends_on": ["picture"], "local_bounds_m": [{"min": [5, 0, 0], "max": [0, 0, 0]}]},
            {"depends_on": ["picture"], "octree_nodes": [node]},
            {"depends_on": ["picture"], "octree_nodes": [dict(node, morton=0, asset_ref="stale")]},
        ]:
            with self.subTest(options=options), self.assertRaises(WorldError):
                graph.add_geometry("frame", **options)
        self.assertEqual(graph.to_dict(), before)
        before["nodes"][2]["weights"] = {"right_jamb": 1}
        with self.assertRaises(WorldError):
            ParameterDependencyGraph.from_dict(before)

    def test_failed_batch_edit_does_not_publish_intermediate_values(self):
        graph = room_graph()
        graph.add_feature("double_depth", {"depth": 2})
        before = graph.to_dict()
        for edit in ({"width": 6.4, "depth": 1e308}, {"width": 6.4, "right_jamb": 2},
                     {"width": True}, {"depth": float("nan")}):
            with self.subTest(edit=edit), self.assertRaises(WorldError):
                graph.set_parameters(edit)
            self.assertEqual(before, graph.to_dict())
            self.assertEqual(graph.value("window_center"), 2.4)
