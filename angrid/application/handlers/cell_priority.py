"""Prioritize occupied or unresolved regions using one budgeted occupancy observation."""

from hashlib import sha256
from time import perf_counter

from ...core.errors import WorldError
from ...core.operation_events import operation_event_buffer
from ...core.rotation import rotation_matrix
from ...geometry.assets.voxel_assets import _cell_bounds, _decode_morton
from ...geometry.queries.cell_selection import normalize_regions
from ..sentinels import _OMITTED


_MAX_CANDIDATES = 64
MAX_REGION_BUDGET = 8
_VIEWS = {"xy": (0, 1), "xz": (0, 2), "yz": (1, 2)}
# When states share a projection ray, an observed boundary/solid carries more
# information than possible occupancy. These are ray observations, not slices.
_SYMBOLS = ".?:+~#"
_STATES = {"solid": "#", "boundary": "~", "mixed": "+", "unknown": "?"}
_LEGEND = (
    "Metric boxes and projections use asset-local X,Y,Z. In each view (xy, xz, yz), columns increase "
    "along the first axis and rows decrease along the second. A pixel summarizes its entire ray through "
    "the candidate. In descending priority: # solid encountered, ~ boundary at this pitch, + unresolved "
    "mixed node, : a coarser boundary somewhere in the covering cell, ? unknown, . entirely known empty. "
    "A projected mark is not an occupied 3D point."
)


def priority_hint(cells, max_depth):
    """Point shape searches at the ranking tool before a broad frontier is expanded."""
    mixed_count = sum(cell["state"] == "mixed" and cell["depth"] < max_depth for cell in cells)
    if mixed_count > MAX_REGION_BUDGET:
        return {"tool": "geometry-prioritize-cell-regions", "refinable_mixed_cells": mixed_count,
                "max_candidates": _MAX_CANDIDATES, "max_region_budget": MAX_REGION_BUDGET,
                "guidance": "For a local shape search, rank relevant returned mixed addresses on this snapshot "
                            "with a shape goal and a fine-inspection budget. When the candidate limit is exceeded, "
                            "rank the previous parent selection at a coarser candidate_depth or narrow the scope. "
                            "Inspect the proposed selection and keep deferred regions unresolved."}


def _group_observed(cells, candidate_depth):
    groups = {}
    for cell in cells:
        depth = min(cell["depth"], candidate_depth)
        address = (depth, cell["morton"] >> (3 * (cell["depth"] - depth)))
        groups.setdefault(address, []).append(cell)
    return groups


def _describe_region(tree, address, cells, levels):
    depth, morton = address
    pitch = tree["root_size_m"] / (1 << depth)
    state = cells[0]["state"] if cells[0]["depth"] == depth else "mixed"
    evidence = {"bounds_local_m": _cell_bounds(tree, depth, morton), "cell_width_m": pitch, "state": state}
    if not levels:
        return evidence, int(state not in {"unknown", "empty"})

    grid_depth = depth + levels
    side = 1 << (grid_depth - depth)
    base = [i * side for i in _decode_morton(morton, depth)]
    grids = {name: [bytearray(side) for _ in range(side)] for name in _VIEWS}
    for cell in cells:
        span = 1 << (grid_depth - cell["depth"])
        coordinates = [i * span - start for i, start in zip(_decode_morton(cell["morton"], cell["depth"]), base)]
        symbol = _STATES[cell["state"]]
        if cell["state"] == "boundary" and cell["evidence_depth"] < grid_depth:
            symbol = ":"
        priority = _SYMBOLS.index(symbol)
        for name, (u, v) in _VIEWS.items():
            for y in range(coordinates[v], coordinates[v] + span):
                row = grids[name][side - 1 - y]
                for x in range(coordinates[u], coordinates[u] + span):
                    row[x] = max(row[x], priority)
    evidence["projection_pitch_m"] = pitch / side
    evidence["projections"] = {name: ["".join(_SYMBOLS[p] for p in row) for row in grid]
                               for name, grid in grids.items()}
    occupied_priority = _SYMBOLS.index("+")
    covered = sum(p >= occupied_priority for grid in grids.values() for row in grid for p in row)
    return evidence, covered


class CellPriorityHandlers:
    def _prioritize_cell_regions(self, *, selection, goal, region_budget, strategy="auto", candidate_depth=2,
                                 observation_levels=1, max_nodes=4096, branch=_OMITTED, step=_OMITTED):
        if not isinstance(goal, str) or not 1 <= len(goal.strip()) <= 500:
            raise WorldError("goal requires a target description of 1 to 500 characters")
        if strategy not in ("auto", "local", "jev"):
            raise WorldError("strategy must be auto, local or jev")
        if type(region_budget) is not int or not 1 <= region_budget <= MAX_REGION_BUDGET:
            raise WorldError(f"region_budget must be 1 to {MAX_REGION_BUDGET}")
        if type(candidate_depth) is not int or not 1 <= candidate_depth <= 17:
            raise WorldError("candidate_depth must be 1 to 17")
        if type(observation_levels) is not int or not 0 <= observation_levels <= 3:
            raise WorldError("observation_levels must be 0 to 3")
        if type(max_nodes) is not int or not 1 <= max_nodes <= 65536:
            raise WorldError("max_nodes must be 1 to 65536")
        context, (target,) = self._cell_inputs(branch, step, selection)
        tree = target.tree
        regions = normalize_regions(target.regions, tree["max_depth"])
        depth = min(candidate_depth, tree["max_depth"])
        if any(region["depth"] > depth for region in regions):
            raise WorldError("candidate_depth must reach every input region")
        observation_depth = min(depth + observation_levels, tree["max_depth"])

        def query():
            started = perf_counter()
            operation = "geometry-prioritize-cell-regions"
            events = operation_event_buffer({**context, "operation": operation, "targets": [target.progress_target()]})
            # A completed walk covers the domain. Omitted empty cells then give known-empty rays.
            walk = target.walk(max_nodes, regions=regions, stop_depth=observation_depth,
                               accepted_states=set(_STATES), events=events)
            atoms = [{"label": "粗查候选区域", "operation": operation, "start": 0, "count": len(events)}]
            receipt = target.receipt(walk)
            observation = _LEGEND + f" World +Z in these local axes: {list(rotation_matrix(target.pose[0])[2])}."
            result = {**context, **receipt, "measurement_target": "candidate_regions_for_followup",
                      "operation_trace": target.operation_trace(operation, context, walk, events, atoms),
                      "coordinate_space": "asset_local", "observation": observation, "candidate_depth": depth,
                      "observation_depth": observation_depth, "region_budget": region_budget,
                      "strategy_requested": strategy, "strategy_used": "none", "fallback_reason": None,
                      "selection": {**target.ref, "regions": []}, "deferred_selection": {**target.ref, "regions": regions},
                      "candidate_count": None, "eligible_candidate_count": None, "unknown_only_count": None,
                      "selected_ids": [], "candidates": {}}
            if not walk["complete"]:
                result.update(status="incomplete_observation", preparation_ms=1000 * (perf_counter() - started))
                return result
            groups = _group_observed(walk["cells"], depth)
            structural = {address for address, cells in groups.items()
                          if any(cell["state"] != "unknown" for cell in cells)}
            result.update(candidate_count=len(groups), eligible_candidate_count=len(structural),
                          unknown_only_count=len(groups) - len(structural))
            if len(groups) > _MAX_CANDIDATES:
                result.update(status="candidate_limit", candidate_limit=_MAX_CANDIDATES,
                              preparation_ms=1000 * (perf_counter() - started))
                return result

            candidates = result["candidates"]
            observations = {}
            # Stable pseudonyms allow replay without exposing the space-filling order.
            asset_ref = target.ref["asset_ref"]
            addresses = sorted(groups, key=lambda addr: sha256(f"{asset_ref}/{addr[0]}/{addr[1]}".encode()).digest())
            for index, address in enumerate(addresses):
                rid = f"C{index:03d}"
                evidence, score = _describe_region(tree, address, groups[address], observation_depth - depth)
                if address in structural:
                    observations[rid] = evidence
                candidates[rid] = {"region": {"depth": address[0], "morton": address[1]}, "evidence": evidence,
                                   "has_structure_evidence": address in structural, "local_score": score}
            result["preparation_ms"] = 1000 * (perf_counter() - started)
            ranked = sorted(candidates, key=lambda rid: (-candidates[rid]["local_score"],
                                                         candidates[rid]["region"]["depth"],
                                                         candidates[rid]["region"]["morton"]))
            eligible = [rid for rid in ranked if rid in observations]
            selected = eligible[:region_budget]
            if len(ranked) <= region_budget:
                selected = ranked
                result["strategy_used"] = "all"
            elif not eligible:
                result.update(status="insufficient_evidence",
                              deferred_selection={**target.ref, "regions": [candidates[rid]["region"] for rid in ranked]})
                return result
            elif len(eligible) <= region_budget:
                result["strategy_used"] = "all_eligible"
            elif strategy == "local":
                result["strategy_used"] = "local"
            else:
                from ...agent.jev_choice import JevUnavailable, rank_candidates

                gateway_start = perf_counter()
                try:
                    decision = rank_candidates(goal.strip(), observations, limit=region_budget, observation=observation)
                    selected = decision["selected"]
                    result["strategy_used"] = "jev"
                    result["jev"] = {key: decision[key] for key in ("model", "elapsed_ms", "usage")}
                except JevUnavailable as exc:
                    result.update(strategy_used="local", fallback_reason=exc.reason)
                result["decision_ms"] = 1000 * (perf_counter() - gateway_start)
            result["selected_ids"] = selected
            result["selection"]["regions"] = [candidates[rid]["region"] for rid in selected]
            result["deferred_selection"]["regions"] = [candidates[rid]["region"] for rid in ranked if rid not in selected]
            result["status"] = "proposed" if selected else "no_candidates"
            return result

        return query
