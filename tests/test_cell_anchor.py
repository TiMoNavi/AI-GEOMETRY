from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import pytest

from angrid.application.session import Session
from angrid.core.world import read_json


EMPTY = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"


def invoke(session, name, **args):
    response = session.invoke(name, args, expected_revision=session.revision)
    assert response["status"] == "ok", response.get("error")
    return response["result"]


def supports(entity, parts, sides):
    return {axis: {"selection": {"entity_id": entity, "part_id": part}, "side": side}
            for axis, part, side in zip("xyz", parts, sides)}


def test_indexed_anchor_validates_the_world_face_witness_and_usable_pivot_after_rotation():
    with closing(Session(read_json(EMPTY))) as session:
        asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb", part_ids=["A002"],
                       voxel_size_m=.25)
        invoke(session, "instantiate_geometry_asset", base_version=0, entity_id="cube", asset_ref=asset["asset_ref"],
               translation_m=[2, 3, 4])
        axes = supports("cube", ["A002"] * 3, ["min", "max", "center"])
        for axis in axes.values():
            axis["basis"] = "indexed_surface"
        name = "geometry-locate-cell-anchor"
        with patch.object(session._store, "get_geometry_blob", side_effect=AssertionError("unexpected GLB decode")):
            first = invoke(session, name, axes=axes, tolerance_m=.001)
            assert first["status"] == "within_tolerance"
            assert first["geometry_reads"]["indexed_surface_face_reads"] == 12
            assert first["geometry_reads"]["indexed_node_lookups"] == 0
            invoke(session, "geometry-rotate", base_version=1, ids=["cube"], axis="z", angle_deg=30,
                   pivot_m=first["point_world_m"], pivot_evidence=first["pivot_evidence"])
            rotated = invoke(session, name, axes=axes, tolerance_m=.001)
            for j, (axis, side) in enumerate((("x", "min"), ("y", "max"))):
                info = rotated["indexed_support_evidence"][axis][side]
                assert info["extreme_exact"]
                coordinate = info["face_witness"]["point_world_m"][j]
                lo, hi = rotated["axis_intervals_m"][axis]
                assert lo <= coordinate <= hi
            partial = invoke(session, name, axes=axes, tolerance_m=.001, max_nodes=1)
            assert partial["status"] == "unresolved_indexed_surface_support"
            assert partial["point_world_m"] is None


def test_indexed_surface_distance_resumes_on_the_original_pose_with_face_evidence():
    with closing(Session(read_json(EMPTY))) as session:
        asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb", part_ids=["A002"],
                       voxel_size_m=.5)
        for step, (entity, offset) in enumerate([("a", 0), ("b", 3)]):
            invoke(session, "instantiate_geometry_asset", base_version=step, entity_id=entity,
                   asset_ref=asset["asset_ref"], translation_m=[offset, 0, 0])
        name = "geometry-measure-cell-clearance"
        first, second = ({"entity_id": entity, "part_id": "A002"} for entity in ("a", "b"))
        with patch.object(session._store, "get_geometry_blob", side_effect=AssertionError("unexpected GLB decode")):
            initial = invoke(session, name, moving=first, fixed=second, metric="indexed_surface",
                             max_nodes=1, max_pairs=1)
            assert initial["stop_reason"] == "node_budget_reached"
            measured = invoke(session, name, continuation_ref=initial["continuation_ref"],
                              max_nodes=65536, max_pairs=65536)
            assert measured["distance_exact"]
            assert measured["distance_interval_m"] == [.5, .5]
            assert measured["evidence"]["part_a_id"] == "A002"
            assert measured["geometry_reads"]["source_blob_reads"] == 0
            assert measured["geometry_reads"]["indexed_surface_face_reads"] > 0
            partial = {**first, "regions": [{"depth": 1, "morton": 0}]}
            refused = session.invoke(name, {"moving": partial, "fixed": second, "metric": "indexed_surface"})
            assert refused["status"] == "failed" and "complete part" in refused["error"]

def test_competition_floor_corner_has_part_evidence_and_rotates_in_its_own_frame():
    with closing(Session(read_json(EMPTY))) as session:
        imported = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                          part_ids=["C001", "C002"], voxel_size_m=.05)
        source_pose = imported["source"]["source_to_asset"]
        invoke(session, "instantiate_geometry_asset", base_version=0, entity_id="room",
               asset_ref=imported["asset_ref"], translation_m=[-source_pose[i] for i in (3, 7, 11)])
        # The inner left wall (max X) and the front/top of the floor locate the same corner
        # as using the floor's min X. No world or asset bounding box is a valid substitute.
        axes = supports("room", ["C002", "C001", "C001"], ["max", "min", "max"])
        query = {"axes": axes, "max_nodes": 65536, "tolerance_m": .001}
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read")):
            fine = invoke(session, "geometry-locate-cell-anchor", **query)
            assert fine["status"] == "outside_tolerance"
            assert fine["geometry_reads"]["source_blob_reads"] == 0
            assert fine["axis_intervals_m"]["x"][0] > 4.37
            assert fine["point_world_m"] == pytest.approx([4.6, -2, 0], abs=1e-9)
            assert .043 < fine["position_error_upper_m"] < .044
            assert len(fine["inputs"]) == 2
            params = {"base_version": 1, "ids": ["room"], "axis": "z", "angle_deg": 90,
                      "pivot_m": fine["point_world_m"], "pivot_evidence": fine["pivot_evidence"]}
            failed = session.invoke("geometry-rotate", params, expected_revision=session.revision)
            assert failed["status"] == "failed" and "outside_tolerance" in failed["error"]
            assert session.world["version"] == 1

            coarse = invoke(session, "geometry-locate-cell-anchor", **{**query, "tolerance_m": .05})
            assert coarse["status"] == "within_tolerance"
            point = coarse["point_world_m"]
            rotated = invoke(session, "geometry-rotate", **{**params, "pivot_m": point,
                             "pivot_evidence": coarse["pivot_evidence"]})
            assert rotated["step"]["geometry_edit"]["cell_pivot"]["point_world_m"] == point
            assert rotated["geometry_reads"]["source_mesh_faces_loaded"] == 0
            assert rotated["geometry_reads"]["indexed_node_lookups"] > 0
            # After a positive quarter-turn, the old min-Y plane is max-X and max-X is max-Y.
            rotated_axes = supports("room", ["C001", "C002", "C001"], ["max", "max", "max"])
            after = invoke(session, "geometry-locate-cell-anchor", **{**query, "axes": rotated_axes})
            assert after["point_world_m"] == pytest.approx(point, abs=1e-10)
            back_corner = supports("room", ["C001"] * 3, ["min", "max", "max"])
            before = invoke(session, "geometry-locate-cell-anchor", **{**query, "axes": back_corner},
                            branch=coarse["branch"], step=coarse["step"])["point_world_m"]
            opposite = supports("room", ["C001"] * 3, ["min", "min", "max"])
            after = invoke(session, "geometry-locate-cell-anchor", **{**query, "axes": opposite})
            x, y, z = point
            assert after["point_world_m"] == pytest.approx([x - (before[1]-y), y + (before[0]-x), before[2]])
            stale = session.invoke("geometry-rotate", {**params, "base_version": 2,
                                   "pivot_evidence": coarse["pivot_evidence"]}, expected_revision=session.revision)
            assert stale["status"] == "failed" and "different snapshot" in stale["error"]


def test_bound_anchor_rejects_substituted_point_and_empty_evidence():
    with closing(Session(read_json(EMPTY))) as session:
        plate = invoke(session, "geometry-create-plate", width_m=.25, depth_m=.25, thickness_m=.25,
                       voxel_size_m=.03125)
        invoke(session, "instantiate_geometry_asset", entity_id="part", asset_ref=plate["asset_ref"],
               base_version=0, translation_m=[1, 2, 3])
        axes = supports("part", ["plate"] * 3, ["center", "center", "max"])
        anchor = invoke(session, "geometry-locate-cell-anchor", axes=axes, tolerance_m=.1)
        assert anchor["status"] == "within_tolerance"
        assert len(anchor["inputs"]) == 1
        result = session.invoke("geometry-rotate", {"base_version": 1, "ids": ["part"], "pivot_m": [0, 0, 0],
            "pivot_evidence": anchor["pivot_evidence"], "axis": "z", "angle_deg": 90}, expected_revision=session.revision)
        assert result["status"] == "failed" and "differs from" in result["error"]
        axes["x"]["selection"]["regions"] = []
        incomplete = invoke(session, "geometry-locate-cell-anchor", axes=axes, tolerance_m=.1)
        assert incomplete["status"] == "unresolved_no_solid_witness"
        assert incomplete["axis_intervals_m"]["x"] is None
        assert incomplete["point_world_m"] is None


def test_fine_projected_supports_locate_an_official_corner_and_window_center():
    kinds = [("C001", "z", "projection"), ("C001", "z", "upper_support"),
             ("C002", "x", "upper_support"), ("C020", "z", "projection"), ("C020", "y", "projection")]
    specs = [dict(part_id=part, axis=axis, kind=kind, pitch_m=.001) for part, axis, kind in kinds]
    with closing(Session(read_json(EMPTY))) as session:
        imported = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                          part_ids=["C001", "C002", "C020"], voxel_size_m=.1, projection_grids=specs)
        registration = imported["source"]["source_to_asset"]
        invoke(session, "instantiate_geometry_asset", entity_id="room", asset_ref=imported["asset_ref"], base_version=0,
               translation_m=[-registration[i] for i in (3, 7, 11)])

        def locate(parts, sides):
            axes = supports("room", parts, sides)
            for spec in axes.values():
                spec["basis"] = "projection_grids"
            return invoke(session, "geometry-locate-cell-anchor", axes=axes, tolerance_m=.001)

        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read")):
            corner = locate(["C002", "C001", "C001"], ["max", "min", "max"])
            window = locate(["C020"]*3, ["center"]*3)
            for result, oracle in [(corner, (4.5999999046, -2., 0.)), (window, (7., 2.099999845, 1.599999934))]:
                assert result["status"] == "within_tolerance"
                assert result["position_error_upper_m"] <= .001
                assert result["geometry_reads"]["indexed_node_lookups"] == result["source_triangle_reads"] == 0
                assert all(result["projected_support_evidence"].values())
                for index, (low, high) in enumerate(result["axis_intervals_m"].values()):
                    assert low <= oracle[index] <= high
                print(result["point_world_m"], result["position_error_upper_m"])
            incomplete = locate(["C002"]*3, ["center", "min", "max"])
            assert incomplete["status"] == "unresolved_projected_support" and incomplete["point_world_m"] is None
            invoke(session, "geometry-rotate", ids=["room"], base_version=1, axis="z", angle_deg=90,
                   pivot_m=corner["point_world_m"], pivot_evidence=corner["pivot_evidence"])
            # Local +X maps to world +Y. Reuse the original support indices after the edit.
            after = locate(["C020"]*3, ["center"]*3)
            x, y, _ = corner["point_world_m"]
            wx, wy, wz = window["point_world_m"]
            assert after["point_world_m"] == pytest.approx((x - (wy-y), y + (wx-x), wz))
