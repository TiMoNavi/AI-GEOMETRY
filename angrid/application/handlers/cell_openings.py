"""Select a floor, a wall and a subject on one immutable snapshot."""

from ...core.errors import WorldError
from ..sentinels import _OMITTED


class CellOpeningHandlers:
    def _measure_cell_support_contact(self, *, first, second, axis, first_side, second_side,
                                      branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_support_contact import support_contact

        context, targets = self._cell_inputs(branch, step, first, second)

        def query():
            grids = []
            receipts = {}
            for target, name, side in zip(targets, ("first", "second"), (first_side, second_side)):
                if target.regions is not None:
                    raise WorldError("support contact requires complete part selections")
                from ...geometry.queries.cell_support_contact import _local_support_axis
                local_index, direction = _local_support_axis(target.pose, axis)
                local_axis = "xyz"[local_index]
                local_side = side if direction > 0 else "max" if side == "min" else "min"
                support_kind = "lower_support" if local_side == "min" else "upper_support"
                support = next((g for g in target.projection_grids
                                if g["kind"] == support_kind and g["axis"] == local_axis), None)
                if support is None:
                    raise WorldError(f"{name} requires a {support_kind} grid along local {local_axis}")
                grids.append((target.projection_grids, target.pose))
                receipts[name] = {**target.ref, "geometry_version": target.geometry_version,
                                  "support_kind": support_kind, "support_pitch_m": support["pitch_m"],
                                  "phase_count": len([support["blocks"], *support.get("offset_blocks", [])]),
                                  "rotation_axes": list(target.pose[0]), "translation_m": list(target.pose[1])}
            result = support_contact(*grids, axis, first_side, second_side)
            return {**context, **result, "inputs": receipts}

        return query

    def _measure_cell_opening_distance(self, *, wall, floor, subject, normal_axis, side, axis="z",
                                       tolerance_m=.001, threshold_m=None, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_opening_distance import opening_footprint_distances

        context, targets = self._cell_inputs(branch, step, wall, floor, subject)

        def query():
            pairs = []
            selections = {}
            for target, name, kind in zip(targets, ("wall", "floor", "subject"),
                                          ("lower_support", "upper_support", "projection")):
                if target.regions is not None:
                    raise WorldError("opening distance requires complete part selections")
                grid = next((g for g in target.projection_grids if (g["kind"], g["axis"]) == (kind, axis)), None)
                if grid is None:
                    raise WorldError(f"{name} requires a stored {kind} grid along local {axis}; "
                                     "request it with import_model.projection_grids")
                pairs.append((grid, target.pose))
                phases = [grid["blocks"], *grid.get("offset_blocks", [])]
                selections[name] = {**target.ref, "geometry_version": target.geometry_version, "grid_kind": kind,
                                    "grid_pitch_m": grid["pitch_m"], "indexed_blocks": sum(map(len, phases)),
                                    "phase_count": len(phases), "grid_origin_local_m": grid["origin_m"],
                                    "rotation_axes": list(target.pose[0]), "translation_m": list(target.pose[1])}
            result = opening_footprint_distances(*pairs, normal_axis, side, tolerance_m, threshold_m)
            return {**context, **result, "measurement_target": "wall_base_opening_to_footprint_boundary",
                    "inputs": selections}

        return query
