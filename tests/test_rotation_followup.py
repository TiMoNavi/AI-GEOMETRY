"""The action advisor can change one proposed probe, never the sweep verdict."""

from copy import deepcopy
from unittest.mock import patch

import pytest

from angrid.agent.jev_choice import JevUnavailable
from angrid.application.handlers.rotation_followup import rotation_followup
from angrid.core.rotation import axis_angle_rotation


PROVIDER = "angrid.application.handlers.rotation_followup.rank_candidates"


@pytest.fixture
def geometry():
    mover = {"entity_id": "private-door", "part_id": "private-leaf", "asset_ref": "private-asset"}
    fixed = {"entity_id": "private-chair", "part_id": "private-seat", "asset_ref": "private-chair-asset"}
    pair = {"moving": mover, "obstacle": fixed, "complete": False, "axial_ranges_m": [[-3, 4], [1, 3]],
            "radial_bounds_m": [[0, 3], [1, 2]], "stop_reason": "angular_roots_below_output_precision"}
    sweep = {"axis": [0, 0, -1], "pivot_m": [1, 2, 8], "angle_range_deg": [-30, 60], "complete": False,
             "pairs": [pair, {"complete": False, "stop_reason": "indexed_face_budget_exhausted"}]}
    # Local X points along world -Z. The fixed origin is at world z=1, giving t=local_x+7.
    entities = {"private-chair": {"rotation_axes": [3, 2, -1], "translation_m": [1, 2, 1]}}
    return sweep, entities


def test_local_survey_under_negative_axis_pinned_to_original_snapshot(geometry):
    sweep, entities = geometry
    original = deepcopy(sweep)
    with patch(PROVIDER) as provider:
        plan = rotation_followup(sweep, entities, "historical", 7, "local")
    provider.assert_not_called()
    assert sweep == original
    assert plan["unresolved_pair_count"] == 2 and plan["pair"]["obstacle"]["entity_id"] == "private-chair"
    assert plan["strategy_used"] == "local" and plan["selected_action"] == "survey_axial_levels"
    call = plan["next_call"]
    assert call["include_diagnostics"] and call["name"] == "geometry-survey-surface-levels"
    args = call["arguments"]
    assert args["axis"] == "x" and args["range_m"] == pytest.approx([-6., -4.])
    assert args["surface_policy"] == "indexed_only" and (args["branch"], args["step"]) == ("historical", 7)


@pytest.mark.parametrize("bounds", [(0., .08), (-.08, 0.)])
def test_local_survey_includes_both_plate_caps_after_axial_shift(geometry, bounds):
    sweep, entities = geometry
    sweep["pivot_m"] = [0, 0, 1]
    entities["private-chair"] = {"translation_m": [0, 0, .38]}
    # The indexed sweep projects the plate relative to the pivot before reporting its span.
    shift = .38 - 1.
    projected = sorted(-(z + shift) for z in bounds)
    sweep["pairs"][0]["axial_ranges_m"] = [[-1., 1.], projected]
    plan = rotation_followup(sweep, entities, "main", 3, "local")
    lo, hi = plan["next_call"]["arguments"]["range_m"]
    assert lo <= bounds[0] < bounds[1] <= hi
    assert [lo, hi] == pytest.approx(bounds, abs=1e-15, rel=0)
    assert plan["shared_axial_range_m"] == projected


def test_jev_sees_actions_and_sweep_evidence_and_returns_one_executable_probe(geometry):
    sweep, entities = geometry
    with patch(PROVIDER) as provider:
        provider.return_value = {"selected": ["measure_axial_section"], "model": "test", "usage": {}, "elapsed_ms": 2}
        plan = rotation_followup(sweep, entities, "historical", 7, "jev")
    assert "private-" not in str(provider.call_args) and "historical" not in str(provider.call_args)
    assert provider.call_args.kwargs["question"] == "action" and provider.call_args.kwargs["limit"] == 1
    assert plan["strategy_used"] == "jev" and plan["selected_action"] == "measure_axial_section"
    assert plan["next_call"]["arguments"] == {
        "branch": "historical", "step": 7, "entity_id": "private-chair", "part_id": "private-seat",
        "coordinate_space": "world", "surface_policy": "indexed_only", "plane_normal": [0, 0, -1],
        "plane_point_m": [1., 2., 6.]}
    with patch(PROVIDER, side_effect=JevUnavailable("timeout")):
        fallback = rotation_followup(sweep, entities, "historical", 7, "jev")
    assert (fallback["strategy_used"], fallback["fallback_reason"]) == ("local", "timeout")
    assert fallback["selected_action"] == "survey_axial_levels"


def test_skip_gateway_when_solved_lacking_evidence_or_only_one_valid_action(geometry):
    sweep, entities = geometry
    with patch(PROVIDER, side_effect=AssertionError("unexpected provider dispatch")):
        complete = {**sweep, "complete": True, "pairs": [{"complete": True}]}
        assert rotation_followup(complete, entities, "main", 1, "jev")["status"] == "sweep_complete"
        unsupported = {**sweep, "pairs": sweep["pairs"][1:]}
        assert rotation_followup(unsupported, entities, "main", 1, "jev")["status"] == "no_supported_action"
        entities["private-chair"]["rotation_axes"] = axis_angle_rotation("x", 20)
        plan = rotation_followup(sweep, entities, "main", 1, "jev")
        assert plan["strategy_used"] == "only_action" and plan["selected_action"] == "measure_axial_section"
        sweep["pairs"][0]["axial_ranges_m"] = [[0, 1], [1, 2]]
        assert rotation_followup(sweep, entities, "main", 1, "jev")["status"] == "no_supported_action"
