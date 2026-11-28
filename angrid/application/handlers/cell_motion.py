"""Apply one proposed rigid motion to selected parts of an immutable snapshot."""

from fractions import Fraction
from math import ulp

from ...core.errors import WorldError
from ...core.validation import finite_number
from ...geometry.spatial.oriented_box import BoxFrame
from ..sentinels import _OMITTED


def _members(value, name):
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise WorldError(f"{name} requires 1 through 16 cell selections")


def _group_status(statuses):
    if "blocked" in statuses:
        return "blocked"
    return "clear" if statuses == {"clear"} else "unresolved"


def _motion_walk(target, budget, separated):
    walk = target.walk(budget, stop_depth=0 if separated else None)
    receipt = target.receipt(walk)
    if separated:
        receipt["traversal"].update(stop_depth=0, stop_reason="disjoint_swept_occupied_envelopes")
    return walk, receipt


class CellMotionHandlers:
    def _separated_motion_pairs(self, targets, moving_count, *, axis=None, delta_m=(0, 0, 0)):
        """Prove strict separation throughout the motion before expanding either occupancy tree."""
        if any(t.regions is not None for t in targets):
            return {}
        if not isinstance(delta_m, (list, tuple)) or len(delta_m) != 3 or not all(map(finite_number, delta_m)):
            return {}
        # Rotation preserves projection on its axis. For a world-axis rotation
        # this is one coordinate; translation sweeps a known interval on all three.
        axes = range(3) if axis is None else [i for i, coefficient in enumerate(axis) if coefficient]
        if axis is not None and len(axes) != 1:
            return {}
        bounds = []
        for target in targets:
            with self._lock:
                box, basis, certified = self._store.part_location_box(
                    target.ref["asset_ref"], target.ref["part_id"], target.entity_bounds)
            if not certified or basis != "stored_occupied_voxel_envelope":
                return {}
            # Inventory endpoints round origin + index * cell width to float.
            # Bound both operations before applying the exact stored world pose.
            low, high = [], []
            for origin, a, b in zip(target.tree["origin_m"], box["min"], box["max"]):
                scale = max(abs(origin), target.tree["root_size_m"], abs(a), abs(b))
                pad = 4 * Fraction(ulp(scale))
                low.append(Fraction(a) - pad)
                high.append(Fraction(b) + pad)
            frame = BoxFrame({"rotation_axes": target.pose[0], "translation_m": target.pose[1]})
            bounds.append(frame.bounds(low, high))

        proofs = {}
        for i, (moving_lo, moving_hi) in enumerate(bounds[:moving_count]):
            for j, (fixed_lo, fixed_hi) in enumerate(bounds[moving_count:]):
                for dimension in axes:
                    delta = Fraction(delta_m[dimension])
                    low = moving_lo[dimension] + min(0, delta)
                    high = moving_hi[dimension] + max(0, delta)
                    gap = max(low - fixed_hi[dimension], fixed_lo[dimension] - high)
                    if gap > 0:
                        proofs[i, j] = {"basis": "stored_occupied_voxel_envelope",
                                        "world_axis": "xyz"[dimension], "gap_lower_m_exact": str(gap)}
                        break
                else:
                    # Preserve the original group budget, scheduling and witnesses
                    # whenever even one pair needs the detailed sweep.
                    return {}
        return proofs

    def _motion_selections(self, moving, obstacles, branch, step):
        _members(moving, "moving")
        _members(obstacles, "obstacles")
        context, targets = self._cell_inputs(branch, step, *moving, *obstacles)
        if any(a.ref == b.ref and a.regions == b.regions
               for a in targets[:len(moving)] for b in targets[len(moving):]):
            raise WorldError("the same cell selection cannot be both moving and static")
        return context, targets

    def _cell_sweep(self, algorithm, moving, obstacles, max_nodes, max_pairs, branch, step, options):
        if type(max_pairs) is not int or not 1 <= max_pairs <= 65536:
            raise WorldError("max_pairs must be an integer from 1 through 65536 for the complete group")
        context, targets = self._motion_selections(moving, obstacles, branch, step)

        def query():
            inputs, receipts = [], []
            proofs = self._separated_motion_pairs(targets, len(moving), **options)
            for target in targets:
                walk, receipt = _motion_walk(target, max_nodes, bool(proofs))
                inputs.append((target.tree, walk, target.pose))
                receipts.append(receipt)

            # Settle small accessories first so a large component can use their
            # unspent budget. Preserve input order in the published results.
            sizes = [len(walk["cells"]) + len(walk["frontier"]) for _, walk, _ in inputs]
            n = len(moving)
            schedule = sorted(((i, j) for i in range(n) for j in range(len(obstacles))),
                              key=lambda ij: sizes[ij[0]] * sizes[n + ij[1]])
            pairs = []
            tests = 0
            for i, j in schedule:
                remaining = len(schedule) - len(pairs)
                budget = (max_pairs - tests + remaining - 1) // remaining
                if budget:
                    result = algorithm(*inputs[i], *inputs[n + j], max_pairs=budget,
                                       separation_proof=proofs.get((i, j)), **options)
                    tests += result["pair_tests"]
                else:
                    result = {"status": "unresolved", "stop_reason": "group_pair_budget_reached", "pair_tests": 0}
                    result.update(end_status="unresolved", unexamined_parameter_interval=[0, 1])
                pairs.append({"moving_index": i, "obstacle_index": j, **result})
            pairs.sort(key=lambda pair: (pair["moving_index"], pair["obstacle_index"]))
            result = {**context, "coordinate_space": "world", **options,
                      "status": _group_status({p["status"] for p in pairs}), "pairs": pairs,
                      "pair_tests": tests, "max_pairs": max_pairs, "moving": receipts[:n], "obstacles": receipts[n:]}
            if "delta_m" in options:
                result["end_status"] = _group_status({p["end_status"] for p in pairs})
            return result

        return query

    def _check_cell_rotation(self, *, moving=_OMITTED, obstacles=_OMITTED, pivot_m=_OMITTED, axis=_OMITTED,
                             angle_range_deg=_OMITTED, angular_tolerance_deg=_OMITTED, max_nodes=_OMITTED,
                             max_intervals=64, max_pairs=256, focus_angle_deg=None, continuation_ref=_OMITTED,
                             branch=_OMITTED, step=_OMITTED):
        from ...geometry.motion.cell_rotation import RotationSweep, page_budgets, rotation_cover, rotation_parameters

        name = "motion-check-cell-rotation"
        page_budgets(max_pairs, max_intervals, focus_angle_deg)
        page = dict(max_pairs=max_pairs, max_intervals=max_intervals, focus_angle_deg=focus_angle_deg)
        geometry = (moving, obstacles, axis, pivot_m, angle_range_deg)
        if continuation_ref is not _OMITTED:
            if any(x is not _OMITTED for x in (*geometry, max_nodes, angular_tolerance_deg)):
                raise WorldError("resume the saved selections and geometry with only page budgets and focus_angle_deg")
            return self._resume_cell_query(name, continuation_ref, branch, step, **page)
        if any(x is _OMITTED for x in geometry):
            raise WorldError("a new rotation requires moving, obstacles, axis, pivot_m and angle_range_deg")
        max_nodes = 4096 if max_nodes is _OMITTED else max_nodes
        tolerance = 1 if angular_tolerance_deg is _OMITTED else angular_tolerance_deg
        options = rotation_parameters(axis, pivot_m, angle_range_deg, tolerance)
        context, targets = self._motion_selections(moving, obstacles, branch, step)
        n = len(moving)
        sweeps, receipts = [], []
        previous_pages = {}

        def advance(max_pairs, max_intervals, focus_angle_deg):
            if not sweeps:
                covers, sizes = [], []
                proofs = self._separated_motion_pairs(targets, n, axis=options["axis"])
                for target in targets:
                    walk, receipt = _motion_walk(target, max_nodes, bool(proofs))
                    covers.append(rotation_cover(target.tree, walk, target.pose, pivot_m))
                    sizes.append(len(walk["cells"]) + len(walk["frontier"]))
                    receipts.append(receipt)
                order = sorted(((i, j) for i in range(n) for j in range(len(obstacles))),
                               key=lambda ij: sizes[ij[0]] * sizes[n + ij[1]])
                for i, j in order:
                    sweeps.append((i, j, RotationSweep(covers[i], covers[n+j],
                                                        separation_proof=proofs.get((i, j)), **options)))

            tests = 0
            remaining = sum(bool(s.pending) for _, _, s in sweeps)
            pairs = []
            stalled = []
            for i, j, sweep in sorted(sweeps, key=lambda item: item[2].total_tests):
                budget = 0
                if sweep.pending:
                    budget = (max_pairs - tests + remaining - 1) // remaining
                    remaining -= 1
                result = sweep.advance(budget, max_intervals, focus_angle_deg)
                pairs.append({"moving_index": i, "obstacle_index": j, **result})
                tests += result["pair_tests"]
                windows = tuple(map(tuple, result["unresolved_intervals_deg"]))
                witness_count = len(result["overlap_witnesses"])
                limits = result["resolution_limit_count"]
                previous = previous_pages.get((i, j))
                if (windows and result["pair_tests"] and previous and previous[:2] == (windows, witness_count)
                        and 0 < previous[2] < limits):
                    whole_parts = targets[i].regions is None and targets[n+j].regions is None
                    stalled.append({"moving_index": i, "obstacle_index": j,
                                    "additional_pair_tests": result["pair_tests"],
                                    "new_resolution_limits": limits - previous[2],
                                    "next_action": ("consider_indexed_part_sweep" if whole_parts
                                                    else "inspect_resolution_examples_in_selected_regions")})
                previous_pages[i, j] = (windows, witness_count, limits)
            pairs.sort(key=lambda pair: (pair["moving_index"], pair["obstacle_index"]))
            return ({**context, "coordinate_space": "world", "axis": axis, "pivot_m": pivot_m,
                     "angle_range_deg": angle_range_deg, "angular_tolerance_deg": tolerance,
                     "max_intervals": max_intervals, "max_pairs": max_pairs, "focus_angle_deg": focus_angle_deg,
                     "status": _group_status({p["status"] for p in pairs}), "pairs": pairs,
                     **({"followup_hint": {"reason": "unchanged_intervals_and_witnesses_at_resolution_limit",
                                           "pairs": stalled}} if stalled else {}),
                     "moving": receipts[:n], "obstacles": receipts[n:], "pair_tests": tests,
                     "pair_tests_total": sum(s.total_tests for _, _, s in sweeps)},
                    any(s.pending for _, _, s in sweeps))

        return self._cell_query_page(name, context, advance, **page)

    def _check_cell_translation(self, *, moving, obstacles, delta_m, max_nodes=4096, max_pairs=4096,
                                branch=_OMITTED, step=_OMITTED):
        from ...geometry.motion.cell_translation import check_cell_translation

        return self._cell_sweep(check_cell_translation, moving, obstacles, max_nodes, max_pairs, branch, step,
                                {"delta_m": delta_m})

    def _match_cell_features(self, *, moving, fixed, axis="z", tolerance_m=.001, max_nodes=4096,
                             branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_mating import match_cell_features

        if (not isinstance(moving, list) or not isinstance(fixed, list)
                or not 2 <= len(moving) == len(fixed) <= 6):
            raise WorldError("moving and fixed each require the same count of 2 to 6 features")
        features = moving + fixed
        for feature in features:
            if (not isinstance(feature, dict) or set(feature) != {"selection", "occupancy"}
                    or feature["occupancy"] not in ("solid", "empty") or not isinstance(feature["selection"], dict)):
                raise WorldError("each feature requires a cell selection and solid or empty occupancy")
            if feature["occupancy"] == "empty" and feature["selection"].get("regions") is None:
                raise WorldError("an empty feature requires explicit local regions around the intended cavity")
        context, targets = self._cell_inputs(branch, step, *(f["selection"] for f in features))

        def query():
            inputs, receipts = [], []
            for target, feature in zip(targets, features):
                walk = target.walk(max_nodes)
                inputs.append((target.tree, walk, target.pose, feature["occupancy"]))
                receipts.append({**target.receipt(walk), "occupancy": feature["occupancy"]})
            n = len(moving)
            result = match_cell_features(inputs[:n], inputs[n:], axis=axis, tolerance_m=tolerance_m)
            return {**context, **result, "measurement_target": "projected_feature_centers",
                    "coordinate_space": "world", "moving": receipts[:n], "fixed": receipts[n:]}

        return query
