"""Select a floor, a wall and a subject on one immutable snapshot."""

from ...core.errors import WorldError
from ...core.validation import finite_number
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

    def _measure_cell_opening_distance(self, *, wall=_OMITTED, floor=_OMITTED, subject=_OMITTED, normal_axis, side, axis="z",
                                       tolerance_m=.001, threshold_m=None, indexed_grid_pitch_m=None,
                                       max_indexed_faces=4096, branch=_OMITTED, step=_OMITTED):
        from ...geometry.io.projected_grid import build_projection_grid
        from ...geometry.queries.cell_opening_distance import opening_footprint_distances

        if axis not in ("x", "y", "z"):
            raise WorldError("axis must be x, y or z")
        if indexed_grid_pitch_m is not None and (not finite_number(indexed_grid_pitch_m)
                                                  or not 1e-9 <= indexed_grid_pitch_m <= 1e3):
            raise WorldError("indexed_grid_pitch_m must be from 1 nm through 1 km")
        if type(max_indexed_faces) is not int or not 1 <= max_indexed_faces <= 65536:
            raise WorldError("max_indexed_faces must be an integer from 1 through 65536")
        for name, selection in (("wall", wall), ("floor", floor), ("subject", subject)):
            if selection is _OMITTED or isinstance(selection, dict) and selection.get("regions") is not None:
                raise WorldError(f"{name} requires a complete part selection with entity_id and part_id. "
                                 "Supply wall, floor and subject as separately addressable parts. "
                                 "For a combined mesh, use geometry-measure-section across the candidate host "
                                 "and an adjacent control.")
        context, targets = self._cell_inputs(branch, step, wall, floor, subject)
        roles = list(zip(targets, ("wall", "floor", "subject"), ("lower_support", "upper_support", "projection")))
        stored = {}
        required_faces = 0
        for target, name, kind in roles:
            grid = next((g for g in target.projection_grids if (g["kind"], g["axis"]) == (kind, axis)), None)
            if grid is not None:
                stored[name] = grid
            elif indexed_grid_pitch_m is None:
                raise WorldError(f"{name} requires a stored {kind} grid along local {axis}; supply "
                                 "indexed_grid_pitch_m to build missing grids from the selected parts' "
                                 "indexed faces, or request the grids with import_model.projection_grids")
            elif target.triangle_count == 0:
                raise WorldError(f"{name} has no indexed surface geometry for its {kind} grid")
            else:
                required_faces += target.triangle_count
        if required_faces > max_indexed_faces:
            raise WorldError(f"selected parts need {required_faces} indexed faces for missing grids, exceeding "
                             f"max_indexed_faces={max_indexed_faces}; check host-only sections or provide stored grids")

        def query():
            pairs = []
            selections = {}
            for target, name, kind in roles:
                grid = stored.get(name)
                if grid is None:
                    import trimesh

                    faces = target.read_surface_faces(target.ref["part_id"])
                    mesh = trimesh.Trimesh(**trimesh.triangles.to_kwargs(faces), process=False)
                    grid = build_projection_grid(mesh, {"kind": kind, "axis": axis, "pitch_m": indexed_grid_pitch_m})
                    if kind != "projection":
                        # Anchor the normal coordinate at the observed support plane. This leaves
                        # all projected cell addresses unchanged and preserves its indexed height.
                        dim = "xyz".index(axis)
                        level = faces[:, :, dim].min() if kind == "lower_support" else faces[:, :, dim].max()
                        grid["origin_m"][dim] = float(level)
                        grid["support_index"] = [0, 0]
                pairs.append((grid, target.pose))
                phases = [grid["blocks"], *grid.get("offset_blocks", [])]
                selections[name] = {**target.ref, "geometry_version": target.geometry_version, "grid_kind": kind,
                                    "grid_source": "stored" if name in stored else "indexed_part_faces",
                                    "indexed_faces_read": 0 if name in stored else target.triangle_count,
                                    "grid_pitch_m": grid["pitch_m"], "indexed_blocks": sum(map(len, phases)),
                                    "phase_count": len(phases), "grid_origin_local_m": grid["origin_m"],
                                    "rotation_axes": list(target.pose[0]), "translation_m": list(target.pose[1])}
            result = opening_footprint_distances(*pairs, normal_axis, side, tolerance_m, threshold_m)
            if required_faces:
                result["geometry_basis"] = "projected_square_cells_with_indexed_part_faces"
            return {**context, **result, "measurement_target": "wall_base_opening_to_footprint_boundary",
                    "inputs": selections}

        return query
