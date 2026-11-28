"""Propose one indexed observation after an unresolved continuous rotation check."""

import math

from ...agent.jev_choice import JevUnavailable, rank_candidates
from ...core.rotation import IDENTITY, inverse_axes, rotate_vector


_SUPPORTED_REASONS = {"angular_roots_below_output_precision", "oblique_projection_roundoff_enclosure"}
_SURVEY = "survey_axial_levels"
_SECTION = "measure_axial_section"


def _observations(pair, sweep, entity, snapshot, low, high):
    fixed = pair["obstacle"]
    common = {**snapshot, "entity_id": fixed["entity_id"], "part_id": fixed["part_id"],
              "surface_policy": "indexed_only"}
    axis, pivot = sweep["axis"], sweep["pivot_m"]
    middle = low / 2 + high / 2
    actions = {_SECTION: {
        "evidence": "Read the obstacle contour on one plane perpendicular to the rotation axis, at the midpoint "
                    "of the shared height range. A closed contour locates possible contact features at this height.",
        "next_call": {"name": "geometry-measure-section", "arguments": {
            **common, "coordinate_space": "world", "plane_normal": axis,
            "plane_point_m": [p + middle * n for p, n in zip(pivot, axis)]}}}}

    # The level tool measures along an asset-local coordinate axis. Do not round an oblique vector to it.
    inverse = inverse_axes(entity.get("rotation_axes", IDENTITY))
    local_normal = rotate_vector(inverse, axis)
    active = [i for i, component in enumerate(local_normal) if component != 0]
    if len(active) == 1 and abs(local_normal[active[0]]) == 1:
        i = active[0]
        # The sweep computes t = sign * round(local_coordinate + local_shift[i]).
        # Enclose that addition's rounding *before* undoing the shift. Rounding
        # only the final difference can drop a cap when the subtraction cancels.
        local_shift = rotate_vector(inverse, [x - p for x, p in zip(entity["translation_m"], pivot)])
        lo, hi = sorted(local_normal[i] * bound for bound in (low, high))
        lo = math.nextafter(math.nextafter(lo, -math.inf) - local_shift[i], -math.inf)
        hi = math.nextafter(math.nextafter(hi, math.inf) - local_shift[i], math.inf)
        survey_args = {**common, "axis": "xyz"[i]}
        if math.isfinite(lo) and math.isfinite(hi):
            survey_args["range_m"] = [lo, hi]
        actions[_SURVEY] = {
            "evidence": "Survey indexed vertex heights and faces perpendicular to the sweep axis throughout "
                        "the shared axial range. The returned levels can locate changes in section geometry "
                        "before choosing a plane that passes through material.",
            "next_call": {"name": "geometry-survey-surface-levels", "include_diagnostics": True,
                          "arguments": survey_args}}
    return actions


def rotation_followup(sweep, entities, branch, step, strategy):
    """Use the untouched result of the indexed kernel and poses from its own captured snapshot."""
    pending = [p for p in sweep["pairs"] if not p["complete"]]
    plan = {"status": "sweep_complete" if sweep["complete"] else "no_supported_action",
            "strategy_requested": strategy, "strategy_used": "none", "fallback_reason": None,
            "unresolved_pair_count": len(pending)}
    for pair in pending:
        if pair.get("stop_reason") not in _SUPPORTED_REASONS:
            continue
        (a, b), (c, d) = pair["axial_ranges_m"]
        low, high = max(a, c), min(b, d)
        if low < high:
            break
    else:
        return plan

    actions = _observations(pair, sweep, entities[pair["obstacle"]["entity_id"]],
                            {"branch": branch, "step": step}, low, high)
    selected = _SURVEY if _SURVEY in actions else _SECTION
    plan.update(status="proposed", strategy_used="local" if len(actions) > 1 else "only_action",
                available_actions=list(actions), pair={"moving": pair["moving"], "obstacle": pair["obstacle"]},
                stop_reason=pair["stop_reason"], shared_axial_range_m=[low, high])
    if strategy == "jev" and len(actions) > 1:
        options = {key: value["evidence"] for key, value in actions.items()}
        observation = (
            f"The unresolved pair has axial spans {pair['axial_ranges_m']} m and radial bounds "
            f"{pair.get('radial_bounds_m')} m about its rotation axis. Its indexed sweep stopped with "
            f"{pair['stop_reason']}. The requested angular range is {sweep['angle_range_deg']} degrees. "
            f"There are {len(pending)} unresolved pairs out of {len(sweep['pairs'])}. "
            "The objective requires first contact, all penetration intervals and coverage of the motion."
        )
        try:
            choice = rank_candidates("Which observation would best locate a material witness for this pair?",
                                     options, observation=observation, limit=1, question="action")
            selected, = choice["selected"]
            plan.update(strategy_used="jev", jev={key: choice[key] for key in ("model", "usage", "elapsed_ms")})
        except JevUnavailable as exc:
            plan["fallback_reason"] = exc.reason
    plan.update(selected_action=selected, observation_purpose=actions[selected]["evidence"],
                next_call=actions[selected]["next_call"],
                verification="Check observation completeness. Bound the moving and fixed contact features, "
                             "the other heights, every remaining pair and the whole angular domain before "
                             "reporting first contact or all penetration intervals.")
    return plan
