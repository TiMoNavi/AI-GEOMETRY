from contextlib import closing
from unittest.mock import patch

from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.geometry.queries.cell_volume_bounds import CellVolumeBounds
from angrid.geometry.assets.volume import root_volume_summary


def invoke(session, name, **args):
    reply = session.invoke(name, args, expected_revision=session.revision)
    assert reply["status"] == "ok", reply.get("error")
    return reply["result"]


def test_largest_selected_contribution_first_and_early_tolerance():
    tree = {"max_depth": 3, "root_size_m": 8, "origin_m": [0, 0, 0], "default_leaf_state": "empty"}
    visits = []
    def read(depth, morton):
        visits.append((depth, morton))
        return {"child_mask": 129} if depth == 0 else {"state": "solid"}
    # Child 0 contains one selected fine cube, while the entire child 7 was selected.
    regions = [{"depth": 3, "morton": 0}, {"depth": 1, "morton": 7}]
    search = CellVolumeBounds(tree, read, regions, 1)
    page, more = search.advance(max_nodes=2)
    assert visits == [(0, 0), (1, 7)]
    assert page["volume_interval_m3"] == [64, 65] and page["met_tolerance"] and not more


def test_root_summary_handles_implicit_unknowns_and_keeps_paging_and_tolerance_ties():
    tree = {"max_depth": 2, "root_size_m": 4, "origin_m": [0, 0, 0], "default_leaf_state": "unknown",
            "nodes": [{"depth": 0, "morton": 0, "child_mask": 7},
                      {"depth": 1, "morton": 2, "state": "boundary"},
                      {"depth": 1, "morton": 0, "child_mask": 1},
                      {"depth": 2, "morton": 0, "state": "empty"},
                      {"depth": 1, "morton": 1, "state": "solid"}]}
    nodes = {(n["depth"], n["morton"]): n for n in tree["nodes"]}
    summary = root_volume_summary(tree)
    assert summary == {"node_count": 5, "solid_units": 8, "uncertain_units": 55, "uncertain_leaf_count": 13,
                       "largest_leaves": [[1, 2, "boundary"], *[[1, i, "unknown"] for i in range(3, 8)],
                                          [2, 1, "unknown"], [2, 2, "unknown"]]}
    def result(tolerance, regions=None, budget=5, use_summary=True):
        query = CellVolumeBounds(tree, lambda d, m: nodes[d, m], regions, tolerance,
                                 root_summary=summary if use_summary else None)
        return query.advance(max_nodes=budget)

    fast, more = result(54)
    assert not more and fast["volume_summary_used"] and fast["visited_nodes_total"] == 0
    assert fast["volume_interval_m3"] == [8, 63] and fast["uncertain_leaf_count"] == 13
    walked, _ = result(54, use_summary=False)
    for field in ("volume_interval_m3", "largest_uncertain_leaves", "stop_reason", "leaf_uncertainty_upper_m3"):
        assert fast[field] == walked[field]
    for args in [(55,), (64,), (0, None, 1), (0, [{"depth": 1, "morton": 0}])]:
        assert result(*args) == result(*args, use_summary=False)


def test_import_roi_and_resume_volume_against_single_pass_and_history():
    spec = {"source_path": "GLTF/AI_Geometry_Input.glb", "part_ids": ["A002"], "voxel_size_m": .5}
    region = {"part_id": "A002", "region_m": [[0, 0, 0], [.125, .125, .125]], "target_cell_size_m": .125}
    with closing(Session(new_world())) as s:
        initial = invoke(s, "import_model", **spec)
        def place(name, ref):
            invoke(s, "instantiate_geometry_asset", asset_ref=ref, entity_id=name, translation_m=[0, 0, 0],
                   base_version=s.world["version"])
            return {"entity_id": name, "part_id": "A002"}
        base = place("base", initial["asset_ref"])
        old = invoke(s, "geometry-bound-cell-volume", selection=base, tolerance_m3=0, max_nodes=65536)
        fine = invoke(s, "import_model", **spec, local_refinement={"regions": [region], "max_child_tests": 256})
        assert fine["geometry_reads"]["source_blob_reads"] == 1
        assert fine["geometry_reads"]["source_scene_decodes"] == 1
        summary = fine["import_report"]["local_refinement"]["regions"][0]
        assert summary["met_surface_resolution"] and 0 < summary["child_tests_charged"] <= 256
        selection = place("fine", fine["asset_ref"])
        with patch.object(s._store, "surface_bytes", side_effect=AssertionError("source read during a cell query")):
            first = invoke(s, "geometry-bound-cell-volume", selection=selection, tolerance_m3=0, max_nodes=1)
            token = first["continuation_ref"]
            wrong = s.invoke("geometry-bound-cell-volume", {"continuation_ref": token, "step": 0})
            assert wrong["status"] == "failed"
            last = invoke(s, "geometry-bound-cell-volume", continuation_ref=token, max_nodes=65536)
            assert s.invoke("geometry-bound-cell-volume", {"continuation_ref": token})["status"] == "failed"
            all_at_once = invoke(s, "geometry-measure-cells", selection=selection, max_nodes=65536)
            historical = invoke(s, "geometry-bound-cell-volume", selection=base, step=1, tolerance_m3=0, max_nodes=65536)
        assert last["geometry_reads"]["source_blob_reads"] == last["geometry_reads"]["indexed_surface_face_reads"] == 0
        assert last["visited_nodes_total"] == 1 + last["geometry_reads"]["indexed_node_lookups"]
        assert last["volume_interval_m3"] == all_at_once["volume_interval_m3"]
        lo, hi = last["volume_interval_m3"]
        assert old["volume_interval_m3"][0] <= lo <= 15.625 <= hi <= old["volume_interval_m3"][1]
        assert old["leaf_uncertainty_upper_m3"] > last["leaf_uncertainty_upper_m3"]
        assert last["stop_reason"] == "stored_cell_resolution" and last["largest_uncertain_leaves"]
        assert historical["volume_interval_m3"] == old["volume_interval_m3"]
        limited = invoke(s, "import_model", **spec, local_refinement={"regions": [region, region],
                                                                     "max_child_tests": 8})
        reports = limited["import_report"]["local_refinement"]["regions"]
        assert sum(r["child_tests_charged"] for r in reports) == 8
        assert not any(r["met_surface_resolution"] for r in reports)
