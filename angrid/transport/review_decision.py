"""Keep the recorded alternatives and choice together before compacting a tool result."""

from itertools import islice

from ..core.rotation import valid_axes
from ..geometry.assets.voxel_assets import MAX_OCTREE_DEPTH
from .review_evidence import identifier, vector


def _record(value):
    return value if isinstance(value, dict) else {}


def _identifier(value):
    return identifier(value) and len(value) <= 128


def _candidate_target(region, evidence, selection, result):
    entity, part = selection.get("entity_id"), selection.get("part_id")
    depth, morton = region.get("depth"), region.get("morton")
    if (not _identifier(entity) or not _identifier(part) or type(depth) is not int
            or not 0 <= depth <= MAX_OCTREE_DEPTH or type(morton) is not int or not 0 <= morton < 8 ** depth):
        return None
    target = {"entity_id": entity, "part_id": part, "role": "subject", "depth": depth, "morton": morton}
    bounds = evidence.get("bounds_local_m")
    if (isinstance(bounds, (tuple, list)) and len(bounds) == 2 and all(vector(v, 3) for v in bounds)
            and all(lo <= hi for lo, hi in zip(*bounds))):
        target["local_bounds_m"] = {"min": bounds[0], "max": bounds[1]}
    if valid_axes(result.get("rotation_axes")) and vector(result.get("translation_m"), 3):
        target["world_pose"] = {"axes": result["rotation_axes"], "translation": result["translation_m"]}
    return target


def _projections(value):
    # The region observer emits square grids with at most three observation levels.
    grids = {}
    for view in ("xy", "xz", "yz"):
        grid = _record(value).get(view)
        if (isinstance(grid, list) and 1 <= len(grid) <= 8
                and all(isinstance(row, str) and len(row) == len(grid) for row in grid)):
            grids[view] = grid
    return grids


def review_decision(result, args):
    result = _record(result)
    plan = result if "selected_action" in result else _record(result.get("followup"))
    candidates = []
    partial = False
    if _identifier(plan.get("selected_action")):
        choice = plan
        selected = [plan["selected_action"]]
        listed = isinstance(plan.get("available_actions"), list)
        available = plan["available_actions"] if listed else []
        candidates = [{"id": value} for value in available[:64] if _identifier(value)]
        purpose = plan.get("observation_purpose")
        if isinstance(purpose, str) and purpose.strip():
            for candidate in candidates:
                if candidate["id"] == selected[0]:
                    candidate["description"] = purpose[:500]
        partial = not listed or len(candidates) != len(available)
        decision = {"kind": "actions"}
        if not partial:
            decision["candidate_count"] = len(candidates)
        next_tool = _record(plan.get("next_call")).get("name")
        if _identifier(next_tool):
            decision["next_tool"] = next_tool
    elif (isinstance(result.get("candidates"), dict) or "candidate_count" in result) and (
            "selected_ids" in result or "region_budget" in result and "strategy_used" in result):
        choice = result
        selection = _record(result.get("selection")) or _record(_record(args).get("selection"))
        ids = result.get("selected_ids")
        selected = [rid for rid in ids[:64] if _identifier(rid)] if isinstance(ids, list) else []
        partial = not isinstance(ids, list) or len(selected) != len(ids)
        decision = {"kind": "regions"}
        goal = _record(args).get("goal")
        if isinstance(goal, str) and goal:
            decision["goal"] = goal[:500]
        for key in ("candidate_count", "eligible_candidate_count", "unknown_only_count", "region_budget"):
            if type(result.get(key)) is int and result[key] >= 0:
                decision[key] = result[key]
        options = _record(result.get("candidates"))
        for rid, candidate in islice(options.items(), 64):
            if rid in ("omitted_items", "omitted_fields") or not _identifier(rid) or not isinstance(candidate, dict):
                partial = True
                continue
            entry = {"id": rid}
            evidence = _record(candidate.get("evidence"))
            if target := _candidate_target(_record(candidate.get("region")), evidence, selection, result):
                entry["target"] = target
            if type(candidate.get("has_structure_evidence")) is bool:
                entry["has_structure_evidence"] = candidate["has_structure_evidence"]
            grids = _projections(evidence.get("projections"))
            if grids:
                entry["projections"] = grids
            if ("omitted_fields" in candidate or "omitted_items" in candidate or "omitted_items" in evidence
                    or "omitted_fields" in evidence
                    or ("projections" in evidence and len(grids) != 3)):
                partial = True
            candidates.append(entry)
        if result.get("status") != "candidate_limit":
            partial |= len(candidates) < decision.get("candidate_count", 0)
        partial |= len(options) > 64
    else:
        return None
    for key in ("status", "strategy_requested", "strategy_used", "fallback_reason"):
        if _identifier(choice.get(key)):
            decision[key] = choice[key]
    decision.update(candidates=candidates, selected_ids=selected)
    if partial or not set(selected).issubset(c["id"] for c in candidates):
        decision["partial"] = True
    return decision
