from contextlib import closing

from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.transport.call_log import CallLog, visualization_receipt


def test_translated_cut_renders_world_seam_without_expanding_tool_response():
    with closing(Session(read_json("examples/m1/empty.json"))) as session, closing(CallLog(":memory:")) as log:
        def invoke(tool, **args):
            call = log.start("demo", {"tool": tool, "args": args}, "http", None, None)
            response = session.invoke(tool, args, expected_revision=session.revision, observe=call.stage)
            assert response["status"] == "ok", response
            return call.finish(response, 200)["result"]

        plate = invoke("geometry-create-plate")
        invoke("instantiate_geometry_asset", base_version=0, entity_id="plate", asset_ref=plate["asset_ref"],
               translation_m=[.5, .75, -1.])
        result = invoke("geometry-split-part", base_version=1, entity_id="plate", part_id="plate",
                        plane_point_m=[.03125, 0., 0.], plane_normal=[1., 0., 0.], keep_side="positive")
        call, = log.page("demo", limit=1, order="desc")["calls"]
        visual = call["visualization"]
        ring, = visual["evidence"]["polygons"]
        assert visual["snapshot"] == {"branch": "main", "step": 2, "world_version": 2}
        assert all(point[0] == .53125 for point in ring)
        assert min(point[1] for point in ring) == .75 and max(point[1] for point in ring) == .875
        assert len(ring) == result["step"]["geometry_edit"]["seam_edge_count"]
        assert "seam_contours_world_m" not in result["step"]["geometry_edit"]
        assert "seam_contours_world_m" not in call["result"]["step"]["geometry_edit"]


def test_truncated_legacy_contour_never_becomes_a_closed_scene_polygon():
    edit = {"operation": "split_part", "seam_contours_world_m": [
        [[1, 2, 3], [1, 3, 4], [1, 5, 6], {"omitted_items": 30}]]}
    visual = visualization_receipt("geometry-split-part", {}, {"step": {"geometry_edit": edit}}, {})
    assert "evidence" not in visual
