"""Cross-query lower bounds for unsigned point-to-surface distance."""

from contextlib import closing
import math
from unittest.mock import patch

import pytest

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json


def call(session, tool, **args):
    reply = session.invoke(tool, args, expected_revision=session.revision)
    assert reply["status"] == "ok", reply.get("error")
    return reply["result"]


def instantiate(session, asset_ref, entity_id, translation):
    call(session, "instantiate_geometry_asset", asset_ref=asset_ref, entity_id=entity_id,
         base_version=session.world["version"], translation_m=translation)


@pytest.fixture
def cube():
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        ref = call(session, "geometry-create-plate", width_m=1, depth_m=1, thickness_m=1,
                   voxel_size_m=.25)["asset_ref"]
        instantiate(session, ref, "cube", [0, 0, 0])
        yield session, ref


def query(session, point, entity_id="cube", **options):
    return call(session, "query_point_to_part", entity_id=entity_id, part_id="plate",
                point_m=point, **options)


def test_inclusive_threshold_transfers_and_one_ulp_above_falls_back(cube):
    session, _ = cube
    center = query(session, [.5, .5, .5])
    assert center["signed_distance_m"] == -.5 and center["distance_exact"]
    point = [.625, .5, .5]
    equal = query(session, point, threshold_m=.375, max_cells=1, triangle_budget=1)
    assert equal["threshold_basis"] == "prior_point_lipschitz"
    assert equal["prior_point_m"] == [.5, .5, .5] and equal["prior_distance_lower_interval_m"] == [.5, .5]
    assert equal["meets_threshold"] and equal["distance_interval_m"] == [.375, None]
    assert equal["visited_nodes"] == equal["triangles_tested"] == 0
    assert not equal["distance_exact"] and equal["nearest_face_id"] is None
    assert equal["signed_distance_m"] is None and equal["point_classification"] == "undetermined"

    above = query(session, point, threshold_m=math.nextafter(.375, math.inf))
    assert above["meets_threshold"] is False and above["triangles_tested"] > 0
    assert above.get("threshold_basis") != "prior_point_lipschitz"
    corner = query(session, [1, 1, 1], threshold_m=.125)
    assert corner["meets_threshold"] is False and corner["triangles_tested"] > 0


def test_resumed_search_can_seed_a_nearby_threshold(cube):
    session, _ = cube
    limited = query(session, [.5, .5, .5], max_cells=1, triangle_budget=1)
    assert limited["stop_reason"] == "node_budget_reached" and not limited["distance_exact"]
    completed = call(session, "resume_geometry_query", continuation_ref=limited["continuation_ref"],
                     max_cells=1000, triangle_budget=1000)
    assert completed["distance_exact"] and completed["signed_distance_m"] == -.5
    neighbor = query(session, [.5, .375, .5], threshold_m=.25, max_cells=1)
    assert neighbor["threshold_basis"] == "prior_point_lipschitz" and neighbor["visited_nodes"] == 0
    far = query(session, [10, 10, 10], threshold_m=.25, max_cells=1)
    assert far["meets_threshold"] and far["visited_nodes"] == 0
    assert far.get("threshold_basis") != "prior_point_lipschitz"


def test_changed_asset_and_translated_instance_do_not_share_old_bound(cube):
    session, ref = cube
    assert query(session, [.5, .5, .5])["unsigned_distance_m"] == .5
    instantiate(session, ref, "translated", [.5, 0, 0])
    thin = call(session, "geometry-create-plate", width_m=1, depth_m=1, thickness_m=.5,
                voxel_size_m=.25)["asset_ref"]
    instantiate(session, thin, "thin", [0, 0, 0])
    for entity_id in ("translated", "thin"):
        result = query(session, [.5, .5, .5], entity_id, threshold_m=.125)
        assert result["meets_threshold"] is False and result["triangles_tested"] > 0
        assert result.get("threshold_basis") != "prior_point_lipschitz"


def test_incomplete_coverage_ignores_even_an_existing_anchor(cube):
    session, ref = cube
    assert query(session, [.5, .5, .5])["distance_exact"]
    asset = session._store.indexed_asset(ref, session._lock, part_ids=["plate"], include_surface=True)
    asset["parts"][0]["indexed_surface_face_count"] = 0
    with patch.object(session._store, "indexed_asset", return_value=asset):
        result = query(session, [.625, .5, .5], threshold_m=.25)
    assert result["stop_reason"] == "incomplete_surface_candidate_coverage"
    assert result["meets_threshold"] is None and not result["complete_for_source_surface"]


def test_arbitrary_rotation_repeats_exact_search_without_transfer(cube):
    session, _ = cube
    call(session, "geometry-rotate", base_version=session.world["version"], ids=["cube"],
         pivot_m=[.5, .5, .5], axis="z", angle_deg=30)
    assert query(session, [.5, .5, .5])["distance_exact"]
    result = query(session, [.5, .5, .5], threshold_m=.125)
    assert result["meets_threshold"] and result["visited_nodes"] > 0
    assert result.get("threshold_basis") != "prior_point_lipschitz"
