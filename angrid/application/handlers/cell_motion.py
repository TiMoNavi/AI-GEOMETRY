"""Apply one proposed rigid motion to selected parts of an immutable snapshot."""

from ...core.errors import WorldError
from ..sentinels import _OMITTED


def _members(value, name):
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise WorldError(f"{name} requires 1 through 16 cell selections")


def _group_status(statuses):
    if "blocked" in statuses:
        return "blocked"
    return "clear" if statuses == {"clear"} else "unresolved"


class CellMotionHandlers:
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
            for target in targets:
                walk = target.walk(max_nodes)
                inputs.append((target.tree, walk, target.pose))
                receipts.append(target.receipt(walk))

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
                    result = algorithm(*inputs[i], *inputs[n + j], max_pairs=budget, **options)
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

        def advance(max_pairs, max_intervals, focus_angle_deg):
            if not sweeps:
                covers, sizes = [], []
                for target in targets:
                    walk = target.walk(max_nodes)
                    covers.append(rotation_cover(target.tree, walk, target.pose, pivot_m))
                    sizes.append(len(walk["cells"]) + len(walk["frontier"]))
                    receipts.append(target.receipt(walk))
                order = sorted(((i, j) for i in range(n) for j in range(len(obstacles))),
                               key=lambda ij: sizes[ij[0]] * sizes[n + ij[1]])
                for i, j in order:
                    sweeps.append((i, j, RotationSweep(covers[i], covers[n+j], **options)))

            tests = 0
            remaining = sum(bool(s.pending) for _, _, s in sweeps)
            pairs = []
            for i, j, sweep in sorted(sweeps, key=lambda item: item[2].total_tests):
                budget = 0
                if sweep.pending:
                    budget = (max_pairs - tests + remaining - 1) // remaining
                    remaining -= 1
                result = sweep.advance(budget, max_intervals, focus_angle_deg)
                pairs.append({"moving_index": i, "obstacle_index": j, **result})
                tests += result["pair_tests"]
            pairs.sort(key=lambda pair: (pair["moving_index"], pair["obstacle_index"]))
            return ({**context, "coordinate_space": "world", "axis": axis, "pivot_m": pivot_m,
                     "angle_range_deg": angle_range_deg, "angular_tolerance_deg": tolerance,
                     "max_intervals": max_intervals, "max_pairs": max_pairs, "focus_angle_deg": focus_angle_deg,
                     "status": _group_status({p["status"] for p in pairs}), "pairs": pairs,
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
