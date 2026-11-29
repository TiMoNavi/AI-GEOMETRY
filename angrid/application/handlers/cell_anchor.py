"""World-space reference points defined by the directional supports of named cell selections."""

from fractions import Fraction

from ...core.errors import WorldError
from ...core.validation import finite_number
from ...core.world import geometry_world
from ...geometry.assets.source_surfaces import source_surface
from ...geometry.editing.operations import rotate
from ...geometry.queries.cell_alignment import directional_world_support, support_anchor_interval
from ...geometry.queries.queries import distance_interval
from ...geometry.queries.projected_support import projected_axis_interval
from ...geometry.queries.indexed_support import indexed_axis_interval
from ...geometry.queries.cell_selection import normalize_regions
from ..sentinels import _OMITTED


class CellAnchorHandlers:
    def _locate_cell_anchor(self, *, axes, tolerance_m, max_nodes=4096, branch=_OMITTED, step=_OMITTED):
        if not isinstance(axes, dict) or set(axes) != set("xyz"):
            raise WorldError("axes must define a part selection and support side for each world axis x, y and z")
        if not finite_number(tolerance_m) or tolerance_m < 0:
            raise WorldError("tolerance_m must be a finite nonnegative position error in metres")
        if type(max_nodes) is not int or not 1 <= max_nodes <= 65536:
            raise WorldError("max_nodes must be an integer from 1 through 65536")
        selections = []
        axis_targets = {}
        for axis in "xyz":
            spec = axes[axis]
            if (not isinstance(spec, dict) or not {"selection", "side"} <= set(spec) <= {"selection", "side", "basis"}
                    or spec["side"] not in ("min", "max", "center")
                    or spec.get("basis", "octree") not in ("octree", "projection_grids", "indexed_surface")):
                raise WorldError("each anchor axis requires a selection and side min, max or center")
            if spec["selection"] not in selections:
                selections.append(spec["selection"])
            axis_targets[axis] = selections.index(spec["selection"])
        context, targets = self._cell_inputs(branch, step, *selections)
        surfaces = {}
        for axis, index in axis_targets.items():
            if axes[axis].get("basis") != "indexed_surface" or index in surfaces:
                continue
            target = targets[index]
            if normalize_regions(target.regions, target.tree["max_depth"]) != [{"depth": 0, "morton": 0}]:
                raise WorldError("indexed surface support requires a complete part selection")
            ref = target.ref["asset_ref"]
            part = target.ref["part_id"]
            asset = self._store.indexed_asset(ref, self._lock, part_ids=[part], include_surface=True)
            _, _, world, _ = self._snapshot(context["branch"], context["step"])
            world = geometry_world(world)
            entity = next(item for item in world["entities"] if item["id"] == target.ref["entity_id"])
            surfaces[index] = source_surface(world, entity, part, {ref: asset}, None, indexed_only=True)

        def query():
            octree_indices = {i for axis, i in axis_targets.items() if axes[axis].get("basis", "octree") == "octree"}
            walks = {i: targets[i].walk(max_nodes) for i in octree_indices}
            receipts = [target.receipt(walks[i]) if i in walks else
                        {"selection": target.ref, "geometry_version": target.geometry_version,
                         "rotation_axes": list(target.pose[0]), "translation_m": list(target.pose[1])}
                        for i, target in enumerate(targets)]
            intervals = {}
            bound_axes = {}
            grid_witnesses = {}
            surface_witnesses = {}
            for axis, index in axis_targets.items():
                target = targets[index]
                side = axes[axis]["side"]
                if axes[axis].get("basis") == "projection_grids":
                    if target.regions is not None:
                        raise WorldError("projected support requires a complete part selection")
                    intervals[axis], grid_witnesses[axis] = projected_axis_interval(
                        target.projection_grids, target.pose, axis, side)
                    bound_axes[axis] = {"side": side, "basis": "projection_grids", "selection": target.ref}
                elif axes[axis].get("basis") == "indexed_surface":
                    intervals[axis], surface_witnesses[axis] = indexed_axis_interval(*surfaces[index], axis, side, max_nodes)
                    bound_axes[axis] = {"side": side, "basis": "indexed_surface", "selection": target.ref}
                else:
                    support = directional_world_support(target.tree, walks[index], target.pose, axis)
                    intervals[axis] = support_anchor_interval(support, side) if support else None
                    bound_axes[axis] = {"side": side, "selection": receipts[index]["selection"]}
            point = None
            error_m = None
            status = ("unresolved_projected_support" if any(intervals[axis] is None for axis in grid_witnesses)
                      else "unresolved_no_solid_witness")
            if any(intervals[axis] is None for axis in surface_witnesses):
                status = "unresolved_indexed_surface_support"
            if all(interval is not None for interval in intervals.values()):
                bounds = [tuple(map(Fraction, intervals[axis])) for axis in "xyz"]
                point = [float((lo + hi) / 2) for lo, hi in bounds]
                # Include midpoint rounding in the farthest corner of the uncertainty box.
                squared_error = sum(max(Fraction(p) - lo, hi - Fraction(p)) ** 2
                                    for p, (lo, hi) in zip(point, bounds))
                error_m = distance_interval(squared_error)[1]
                status = "within_tolerance" if error_m <= tolerance_m else "outside_tolerance"
                if not all(targets[i].material_bounds_certified for i in octree_indices):
                    status = "unresolved_material_bounds"
            evidence = {"axes": bound_axes, "branch": context["branch"], "step": context["step"],
                        "world_version": context["world_version"], "max_nodes": max_nodes, "tolerance_m": tolerance_m}
            basis = (context["geometry_basis"] if not grid_witnesses else "imported_projected_square_cells"
                     if not walks else "octree_and_projected_square_cells")
            if surface_witnesses:
                basis = "indexed_triangle_surfaces" if len(surface_witnesses) == 3 else "mixed_axis_support_evidence"
            return {**context, "geometry_basis": basis, "projected_support_evidence": grid_witnesses,
                    **({"indexed_support_evidence": surface_witnesses} if surface_witnesses else {}),
                    "measurement_target": "world_support_plane_intersection", "coordinate_space": "world",
                    "axis_intervals_m": intervals, "point_world_m": point, "position_error_upper_m": error_m,
                    "status": status, "inputs": receipts, "pivot_evidence": evidence}

        return query

    def _rotate(self, world, selection, *, base_version, ids, pivot_m, axis, angle_deg, pivot_evidence=_OMITTED):
        params = dict(base_version=base_version, ids=ids, pivot_m=pivot_m, axis=axis, angle_deg=angle_deg)
        if pivot_evidence is _OMITTED:
            return rotate(world, **params), selection, ids
        if (not isinstance(pivot_evidence, dict)
                or set(pivot_evidence) != {"axes", "branch", "step", "world_version", "max_nodes", "tolerance_m"}):
            raise WorldError("provide the pivot_evidence returned by geometry-locate-cell-anchor")
        if (pivot_evidence["branch"] != self.branch or type(pivot_evidence["step"]) is not int
                or pivot_evidence["step"] != self.head or type(pivot_evidence["world_version"]) is not int
                or pivot_evidence["world_version"] != world["version"]):
            raise WorldError("cell pivot evidence belongs to a different snapshot; locate the anchor at the active step")
        ref = pivot_evidence
        measured = self._locate_cell_anchor(axes=ref["axes"], tolerance_m=ref["tolerance_m"],
                                            max_nodes=ref["max_nodes"], branch=ref["branch"], step=ref["step"])()
        if measured["status"] != "within_tolerance":
            raise WorldError(f"cell pivot is {measured['status']}; position error bound {measured['position_error_upper_m']} m")
        if pivot_m != measured["point_world_m"]:
            raise WorldError("pivot_m differs from the measured world-space anchor on this snapshot")
        receipt = {k: measured[k] for k in ("coordinate_space", "axis_intervals_m", "point_world_m",
                                             "position_error_upper_m", "pivot_evidence")}
        return rotate(world, **params), selection, ids, {"cell_pivot": receipt}
