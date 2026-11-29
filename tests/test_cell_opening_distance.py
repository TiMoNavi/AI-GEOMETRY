from contextlib import closing
import asyncio
import math
from unittest.mock import patch

import pytest
from shapely import Polygon, box
from shapely.ops import unary_union

from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.geometry.io.projected_grid import _rasterize
from angrid.geometry.queries.cell_opening_distance import _covers, opening_footprint_distances
from angrid.geometry.queries.cell_support_contact import support_contact
from angrid.core.rotation import IDENTITY, axis_angle_rotation

EMPTY = __import__("pathlib").Path(__file__).resolve().parents[1] / "examples/m1/empty.json"


SUPPORTS = [("floor", "C001", "upper_support"), ("wall", "C002", "lower_support"),
            ("subject", "C040", "projection")]
# Successive translations give the three specified room-relative centres:
# (.70, 1.62), (1.60, 1.62) and (1.20, 2.40) metres.
PLACEMENTS = [([], .469999790, "fail"), ([.9, 0, 0], 1.369999790, "pass"),
              ([-.4, .78, 0], 1.196202, "pass")]


def invoke(session, name, **args):
    response = session.invoke(name, args, expected_revision=session.revision)
    assert response["status"] == "ok", response.get("error")
    return response["result"]


def test_projected_grid_encloses_oblique_edges_and_holes():
    polygon = Polygon([(0.003, .02), (1.13, .27), (.94, 2.02), (-.42, 1.18)])
    polygon = polygon.difference(box(.12, .54, .27, .69))
    pitch = 2**-6
    inner, outer = _covers({"pitch_m": pitch, "blocks": _rasterize(polygon, pitch)})
    assert outer.covers(polygon) and polygon.covers(inner)
    assert outer.intersection(box(.16, .58, .23, .65)).is_empty
    orthogonal = unary_union([box(.00003, .2, .25, 1.), box(.249, .3, 2., .9)])
    blocks = _rasterize(orthogonal, 2**-18)
    assert len(blocks) < 100
    inner, outer = _covers({"pitch_m": 2**-18, "blocks": blocks})
    assert outer.covers(orthogonal) and orthogonal.covers(inner)


def test_exact_one_metre_is_inclusive_and_a_segment_inside_a_footprint_measures_its_boundary():
    pose = ((1, 2, 3), [0, 0, 0])

    def area(rectangles):
        return ({"pitch_m": .25, "origin_m": [0, 0, 0], "axis": "z", "support_index": [0, 0],
                 "blocks": [[*r, "solid"] for r in rectangles]}, pose)

    wall = area([(0, 0, 2, 4), (0, 12, 2, 20)])
    floor = area([(-10, -10, 30, 30)])
    subject = area([(6, 6, 10, 10)])
    at = opening_footprint_distances(wall, floor, subject, "x", "max", .001, 1.)["openings"][0]
    assert at["distance_interval_m"] == [1, 1] and at["threshold_status"] == "pass"
    no_threshold = opening_footprint_distances(wall, floor, subject, "x", "max", .001, None)["openings"][0]
    assert no_threshold["distance_interval_m"] == [1, 1] and no_threshold["threshold_status"] is None
    assert no_threshold["straight_wall_certified"]
    above = opening_footprint_distances(wall, floor, subject, "x", "max", .001, math.nextafter(1., 2.))["openings"][0]
    assert above["threshold_status"] == "fail"
    enclosing = area([(-10, -10, 6, 20)])
    inside = opening_footprint_distances(wall, floor, enclosing, "x", "max", .001, 1.)["openings"][0]
    assert inside["distance_interval_m"] == [1, 1] and inside["threshold_status"] == "pass"
    assert math.dist(inside["nearest_pair"]["footprint_world_m"], inside["nearest_pair"]["segment_world_m"]) == 1.


def test_support_contact_requires_exact_height_equality_and_positive_inner_overlap():
    pose = (IDENTITY, [0., 0., 0.])

    def paired(support_kind):
        squares = {"encoding": "square_cell_blocks_v2", "axis": "z", "kind": "projection",
                   "pitch_m": .001, "origin_m": [0, 0, 0], "support_index": None}
        squares.update(blocks=[[0, 0, 4, 4, "solid"]],
                       offset_blocks=[[[0, 0, 4, 4, "solid"]] for _ in range(3)])
        support = {"encoding": "square_cell_blocks_v2", "axis": "z", "kind": support_kind,
                   "pitch_m": .001, "origin_m": [0, 0, 0], "support_index": [0, 0],
                   "blocks": [[0, 0, 1, 1, "solid"]],
                   "offset_blocks":[[[0, 0, 1, 1, "solid"]] for _ in range(3)]}
        return [support, squares]

    first, second = (paired("lower_support"), pose), (paired("upper_support"), pose)
    equal = support_contact(first, second, "z", "min", "max")
    assert equal["status"] == "face_contact" and equal["strictly_equal_support_planes"]
    assert equal["signed_height_difference_interval_m"] == [0, 0]
    assert equal["projected_overlap_area_interval_m2"][0] > 0
    moved = (second[0], (IDENTITY, [0, 0, .002]))
    separated = support_contact(first, moved, "z", "min", "max")
    assert separated["status"] == "separated" and not separated["strictly_equal_support_planes"]
    assert separated["signed_height_difference_interval_m"][1] < 0
    # Whole-object projections overlap, but the actual lower/upper supports do not.
    first_support = first[0][0]
    second_support = {**second[0][0], "kind": "upper_support", "blocks": [[12, 0, 16, 4, "solid"]],
                      "offset_blocks": [[[12, 0, 16, 4, "solid"]] for _ in range(3)]}
    first[0][0] = first_support
    second[0][0] = second_support
    non_contact = support_contact(first, second, "z", "min", "max")
    assert non_contact["strictly_equal_support_planes"] and non_contact["projected_overlap_area_interval_m2"] == [0, 0]
    assert non_contact["status"] == "not_face_contact"

    turned = (axis_angle_rotation("x", 90), [0., 0., 0.])
    turned_first = (paired("upper_support"), turned)
    turned_second = (paired("lower_support"), turned)
    permuted = support_contact(turned_first, turned_second, "y", "min", "max")
    assert permuted["status"] == "face_contact" and permuted["signed_height_difference_interval_m"] == [0, 0]
    assert all(row["local_axis"] == "z" for row in permuted["support_evidence"])


def test_official_chair_lowest_support_and_floor_top_have_distinct_support_evidence():
    with closing(Session(read_json(EMPTY))) as session:
        selections = {}
        for entity, part, kind in [("chair", "C040", "lower_support"), ("floor", "C001", "upper_support")]:
            grids = [{"part_id": part, "axis": "z", "kind": kind, "pitch_m": .001}]
            asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                           part_ids=[part], voxel_size_m=.1, projection_grids=grids)
            registration = asset["source"]["source_to_asset"]
            invoke(session, "instantiate_geometry_asset", entity_id=entity, asset_ref=asset["asset_ref"],
                   base_version=session.world["version"], translation_m=[-registration[i] for i in (3, 7, 11)])
            selections[entity] = {"entity_id": entity, "part_id": part}
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read")):
            contact = invoke(session, "geometry-measure-cell-support-contact",
                             first=selections["chair"], second=selections["floor"], axis="z",
                             first_side="min", second_side="max")
        assert contact["strictly_equal_support_planes"]
        assert contact["status"] == "face_contact"
        assert contact["signed_height_difference_interval_m"] == [0, 0]
        assert contact["projected_overlap_area_interval_m2"][0] > 0
        assert contact["geometry_reads"]["source_mesh_faces_loaded"] == 0
        print(contact["projected_overlap_area_interval_m2"])


@pytest.mark.parametrize("pitch", [.001, 2**-12])
def test_official_room_base_edge_and_three_chair_placements_from_stored_cells(pitch):
    with closing(Session(read_json("examples/m1/empty.json"))) as session:
        inputs = {}
        for name, part, kind in SUPPORTS:
            asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                           part_ids=[part], voxel_size_m=.1, projection_grids=[
                               {"part_id": part, "kind": kind, "axis": "z", "pitch_m": pitch}])
            pose = asset["source"]["source_to_asset"]
            invoke(session, "instantiate_geometry_asset", entity_id=name, asset_ref=asset["asset_ref"],
                   base_version=session.world["version"], translation_m=[-pose[i] for i in (3, 7, 11)])
            inputs[name] = {"entity_id": name, "part_id": part}

        def measure(**snapshot):
            result = invoke(session, "geometry-measure-cell-opening-distance", **inputs,
                            normal_axis="x", side="max", tolerance_m=.001, threshold_m=1., **snapshot)
            assert result["geometry_reads"]["source_blob_reads"] == 0
            assert result["geometry_reads"]["indexed_surface_face_reads"] == 0
            return result

        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read")):
            for delta, exact, threshold in PLACEMENTS:
                if delta:
                    invoke(session, "translate", base_version=session.world["version"],
                           ids=["subject"], delta=delta, unit="m")
                result = measure()
                assert result["status"] == "complete" and len(result["openings"]) == 1
                opening = result["openings"][0]
                lo, hi = opening["distance_interval_m"]
                assert lo <= exact <= hi and max(round(exact, 3)-lo, hi-round(exact, 3)) < .001
                assert opening["threshold_status"] == threshold
                for p, q in zip(opening["endpoints_world_m"], [(4.6, -1.55, 0), (4.6, -.55, 0)]):
                    assert math.dist(p, q) < .001
                pair = opening["nearest_pair"]
                assert pair["distance_suboptimality_upper_m"] < (.0015 if pitch == .001 else .001)
                assert abs(math.dist(pair["footprint_world_m"], pair["segment_world_m"]) - exact) < .001
                assert pair["footprint_planar_error_upper_m"] < .001 and pair["segment_planar_error_upper_m"] < .001
                assert len(pair["footprint_evidence"]["nearby_cells"]) == 4
                assert all(len(jamb) == 4 for jamb in pair["segment_evidence"]["endpoint_cells"])
            # Moving the same parts in a rigid assembly must move both points in world space.
            before = opening["nearest_pair"]["segment_world_m"]
            invoke(session, "geometry-rotate", base_version=session.world["version"], ids=list(inputs),
                   axis="z", angle_deg=31., pivot_m=[0., 0., 0.])
            rotated = measure()["openings"][0]
            assert rotated["distance_interval_m"] == pytest.approx([lo, hi])
            angle = math.radians(31.)
            assert rotated["nearest_pair"]["segment_world_m"] == pytest.approx([
                math.cos(angle)*before[0] - math.sin(angle)*before[1],
                math.sin(angle)*before[0] + math.cos(angle)*before[1], 0.])
            historic = measure(branch="main", step=3)["openings"][0]
            assert historic["threshold_status"] == "fail"
            invoke(session, "translate", ids=["floor"], unit="m", delta=[0, 0, -.01],
                   base_version=session.world["version"])
            assert measure()["status"] == "unresolved_wall_floor_height"


def test_discover_floor_level_gaps_after_import_without_projected_grids():
    with closing(Session(read_json(EMPTY))) as session:
        parts = ["C001", "C002", "C003", "C004", "C040"]
        asset = invoke(session, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                       part_ids=parts, voxel_size_m=.1)
        invoke(session, "instantiate_geometry_asset", entity_id="room", asset_ref=asset["asset_ref"],
               base_version=session.world["version"], translation_m=[2., -3., 1.])
        snapshot = session.world["version"]
        floor, door_wall, window_wall, plain_wall, subject = [
            {"entity_id": "room", "part_id": part} for part in parts]
        options = {"floor": floor, "subject": subject, "indexed_grid_pitch_m": .001,
                   "threshold_m": 1., "tolerance_m": .001}
        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("source read")):
            with patch("angrid.persistence.store.read_faces", side_effect=AssertionError("budget read")):
                failed = session.invoke("geometry-measure-cell-opening-distance", {
                    **options, "wall": door_wall, "normal_axis": "x", "side": "max", "max_indexed_faces": 1})
                assert failed["status"] == "failed" and "max_indexed_faces" in failed["error"]
            for wall, normal, side in ((door_wall, "x", "max"), (window_wall, "y", "min"), (plain_wall, "x", "min")):
                measured = invoke(session, "geometry-measure-cell-opening-distance",
                                  wall=wall, normal_axis=normal, side=side, **options)
                assert measured["status"] == "complete"
                assert measured["geometry_reads"]["indexed_node_lookups"] == 0
                assert measured["geometry_reads"]["source_blob_reads"] == 0
                roles = measured["inputs"].values()
                assert all(role["grid_source"] == "indexed_part_faces" for role in roles)
                assert sum(role["indexed_faces_read"] for role in roles) == measured["geometry_reads"]["indexed_surface_face_reads"]
                if wall == door_wall:
                    opening, = measured["openings"]
                    assert opening["threshold_status"] == "fail"
                    lo, hi = opening["distance_interval_m"]
                    assert lo <= .469999790 <= hi
                else:
                    assert measured["openings"] == []
        assert session.world["version"] == snapshot


@pytest.mark.parametrize("pitch", [.001, 2**-12], ids=["default-1mm", "fine-grid"])
def test_three_poses_over_voxel_mcp(tmp_path, pitch):
    """Run with pytest -q -s -k three_poses_over_voxel_mcp to print the saved-step measurements."""
    pytest.importorskip("mcp")
    from tests.test_documents import serve, request
    from tests.test_mcp import call_operation, mcp_client

    async def verify(server, document_id):
        inputs = {}
        async with mcp_client(f"http://127.0.0.1:{server.server_port}", document_id, profile="voxel") as client:
            async def call(name, **args):
                reply = await call_operation(client, name, args)
                assert not reply.isError, reply.content
                response = reply.structuredContent
                assert response["status"] == "ok", response.get("error")
                return response

            state = (await call("history_read", limit=0))["state"]
            for name, part, kind in SUPPORTS:
                requested_grids = [{"part_id": part, "axis": "z", "kind": kind, "pitch_m": pitch}]
                if name == "subject":
                    requested_grids.append({"part_id": part, "axis": "z", "kind": "lower_support",
                                            "pitch_m": pitch})
                loaded = await call("import_model", source_path="GLTF/AI_Geometry_Input.glb", part_ids=[part],
                                    expected_revision=state["revision"], voxel_size_m=.1,
                                    projection_grids=requested_grids)
                asset, state = loaded["result"], loaded["state"]
                assert "bounds_m" not in asset and "blocks" not in asset["parts"][0]["projection_grids"][0]
                registration = asset["source"]["source_to_asset"]
                state = (await call("instantiate_geometry_asset", asset_ref=asset["asset_ref"], entity_id=name,
                                    expected_revision=state["revision"], base_version=state["world_version"],
                                    translation_m=[-registration[i] for i in (3, 7, 11)]))["state"]
                inputs[name] = {"entity_id": name, "part_id": part}

            contact = await call("geometry-measure-cell-support-contact", first=inputs["subject"],
                                 second=inputs["floor"], axis="z", first_side="min", second_side="max")
            support_result = contact["result"]
            assert support_result["status"] == "face_contact" and support_result["strictly_equal_support_planes"]
            assert support_result["signed_height_difference_interval_m"] == [0, 0]
            assert support_result["projected_overlap_area_interval_m2"][0] > 0
            assert support_result["geometry_reads"]["source_mesh_faces_loaded"] == 0
            print(f"{pitch=} Q02 chair/floor support area {support_result['projected_overlap_area_interval_m2']}")

            for delta, _, _ in PLACEMENTS[1:]:
                state = (await call("translate", ids=["subject"], unit="m", delta=delta,
                                    expected_revision=state["revision"], base_version=state["world_version"]))["state"]
            for step, (_, exact, status) in enumerate(PLACEMENTS, start=3):
                reply = await call("geometry-measure-cell-opening-distance", branch="main", step=step,
                                   normal_axis="x", side="max", threshold_m=1., tolerance_m=.001, **inputs)
                result = reply["result"]
                opening, = result["openings"]
                assert result["step"] == step and opening["threshold_status"] == status
                assert result["geometry_reads"]["source_mesh_faces_loaded"] == 0
                assert result["geometry_reads"]["indexed_surface_face_reads"] == 0
                assert result["geometry_reads"]["source_blob_reads"] == 0
                lo, hi = opening["distance_interval_m"]
                assert lo <= exact <= hi and max(round(exact, 3)-lo, hi-round(exact, 3)) < .001
                witness = opening["nearest_pair"]
                print(f"{pitch=} {step=} [{lo:.9f},{hi:.9f}] m {status} "
                      f"{witness['footprint_world_m']} -> {witness['segment_world_m']} "
                      f"point radii {witness['footprint_planar_error_upper_m']:.9f}, "
                      f"{witness['segment_planar_error_upper_m']:.9f} m")

    with serve(tmp_path / "acceptance.sqlite") as server:
        status, payload = request(server, "POST", "/api/documents", {"name": "Q04-05"})
        assert status == 201
        doc = payload["document"]["id"]
        if pitch < .001:
            status, _ = request(server, "POST", f"/api/documents/{doc}/agent/settings",
                                {"project_settings": {"import_voxel_size_m": .1, "minimum_cell_size_m": pitch}})
            assert status == 200
        asyncio.run(verify(server, doc))
