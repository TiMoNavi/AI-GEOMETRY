"""Compose geometry queries from immutable, part-local occupancy selections."""

from copy import deepcopy

from ...core.errors import WorldError
from ...core.world import world_poses
from ...geometry.assets.adaptive import octree_parts
from ...geometry.assets.voxel_assets import is_cell_derived_asset
from ...geometry.assets.volume import part_volume_status
from ...geometry.queries.cell_alignment import align_support_intervals, directional_world_support
from ...geometry.queries.cell_measurements import measure_selection
from ...geometry.queries.cell_selection import walk_selection
from ..sentinels import _OMITTED
from .cell_motion import CellMotionHandlers
from .cell_anchor import CellAnchorHandlers
from .cell_openings import CellOpeningHandlers
from .cell_evidence import CellEvidenceHandlers


class _Selection:
    def __init__(self, store, lock, world, poses, selection):
        if not isinstance(selection, dict) or set(selection) - {"entity_id", "part_id", "regions", "asset_ref"}:
            raise WorldError("expected a part-local cell selection")
        entity_id = selection.get("entity_id")
        part_id = selection.get("part_id")
        if not all(isinstance(i, str) and i.strip() for i in (entity_id, part_id)):
            raise WorldError("selection requires entity_id and part_id")
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if not entity or not entity.get("geometry_ref"):
            raise WorldError(f"expected a geometry instance: {entity_id}")
        ref = entity["geometry_ref"]
        if "asset_ref" in selection and selection["asset_ref"] != ref:
            raise WorldError("cell selection belongs to a different geometry asset at this snapshot")
        asset = store.indexed_asset(ref, lock, part_ids=[part_id])
        part_entry = next(octree_parts(asset, part_id), None)
        if part_entry is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        _, self.tree, self.read_node = part_entry
        part = asset["parts"][0]
        self.projection_grids = part.get("projection_grids", [])
        self.regions = selection.get("regions")
        self.ref = {"entity_id": entity_id, "part_id": part_id, "asset_ref": ref}
        self.pose = poses[entity_id]
        self.volume_status = part_volume_status(part)
        self.has_surface_candidates = (part.get("surface_evidence") or {}).get("candidate_coverage") == "conservative"
        self.bounds_apply_to_source = self.volume_status == "solid_for_closed_meshes" and self.has_surface_candidates
        self.material_bounds_certified = self.bounds_apply_to_source or is_cell_derived_asset(asset)
        self.geometry_version = entity["geometry_version"]

    def walk(self, budget, *, regions=_OMITTED, **options):
        if type(budget) is not int or not 1 <= budget <= 65536:
            raise WorldError("max_nodes must be an integer from 1 through 65536 per selection")
        return walk_selection(self.tree, self.read_node, self.regions if regions is _OMITTED else regions,
                              budget, **options)

    def receipt(self, walk):
        axes, shift = self.pose
        return {"selection": {**self.ref, "regions": walk["regions"]},
                "geometry_version": self.geometry_version, "source_volume_status": self.volume_status,
                "source_material_bounds_certified": self.bounds_apply_to_source,
                "rotation_axes": list(axes), "translation_m": list(shift),
                "root_origin_m": self.tree["origin_m"], "root_size_m": self.tree["root_size_m"],
                "finest_cell_size_m": self.tree["root_size_m"] / (1 << self.tree["max_depth"]),
                "traversal": {k: walk[k] for k in ("node_reads", "visited_nodes", "complete", "stop_reason")},
                "remaining_regions": walk["frontier"]}

    def operation_trace(self, operation, context, walk, events, atoms):
        axes, shift = self.pose
        return {"schema_version": 1, "operation": operation, **self.ref,
                "branch": context["branch"], "step": context["step"], "world_version": context["world_version"],
                "geometry_version": self.geometry_version, "coordinate_space": "asset_local",
                "tree": {"origin_m": self.tree["origin_m"], "root_size_m": self.tree["root_size_m"],
                         "max_depth": self.tree["max_depth"]},
                "rotation_axes": list(axes), "translation_m": list(shift),
                "capture_complete": True, "traversal_complete": walk["complete"], "stop_reason": walk["stop_reason"],
                "visited_nodes": walk["visited_nodes"], "node_reads": walk["node_reads"],
                "selected_count": len(walk["cells"]), "event_count": len(events), "events": events, "atoms": atoms}


class CellToolHandlers(CellMotionHandlers, CellEvidenceHandlers, CellAnchorHandlers, CellOpeningHandlers):
    def _cell_inputs(self, branch, step, *selections):
        branch, step, world, _ = self._snapshot(branch, step)
        poses = world_poses(world)
        context = {"branch": branch, "step": step, "world_version": world["version"],
                   "geometry_basis": "stored_octree_cells", "measurement_target": "stored_material_coverage"}
        return context, [_Selection(self._store, self._lock, world, poses, selection) for selection in selections]

    def _combine_cells(self, *, left, right, operation, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_sets import combine_regions

        context, (a, b) = self._cell_inputs(branch, step, left, right)
        if a.ref != b.ref:
            raise WorldError("region set operations require the same instance, part and asset")

        def query():
            regions = combine_regions(a.regions, b.regions, a.tree["max_depth"], operation)
            return {**context, "measurement_target": "spatial_region", "operation": operation,
                    "coordinate_space": "asset_local", "selection": {**a.ref, "regions": regions}}

        return query

    def _select_cells(self, *, selection, depth=1, states=None, max_nodes=4096, slice_axis="z", slice_m=None,
                      local_box_m=None,
                      branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_selection import regions_covering_local_box
        context, (target,) = self._cell_inputs(branch, step, selection)
        if type(depth) is not int or not 0 <= depth <= 17:
            raise WorldError("depth must be an integer from 0 through 17")
        coarse_regions = None
        if local_box_m is not None:
            coarse_regions = regions_covering_local_box(
                target.tree, local_box_m, min(depth, target.tree["max_depth"]))
            if target.regions is not None:
                from ...geometry.queries.cell_sets import combine_regions

                coarse_regions = combine_regions(target.regions, coarse_regions,
                                                 target.tree["max_depth"], "intersection")
        allowed = {"mixed", "solid", "boundary", "unknown", "empty"}
        if states is not None and (not isinstance(states, list) or not states
                                   or any(not isinstance(s, str) or s not in allowed for s in states)):
            raise WorldError("states must be a nonempty array of occupancy states")
        accepted = allowed if states is None else set(states)

        def query():
            events = []
            walk = target.walk(max_nodes, regions=coarse_regions if local_box_m is not None else _OMITTED,
                               stop_depth=min(depth, target.tree["max_depth"]),
                               slice_axis=slice_axis, slice_m=slice_m, accepted_states=accepted, events=events)
            cells = walk["cells"]
            addresses = [{"depth": cell["depth"], "morton": cell["morton"]} for cell in cells]
            atoms = [{"label": "遍历选区", "operation": "geometry-select-cells", "start": 0, "count": len(events)}]
            trace = target.operation_trace("geometry-select-cells", context, walk, events, atoms)
            result = {**context, **target.receipt(walk), "selection": {**target.ref, "regions": addresses},
                      "cells": cells, "coordinate_space": "asset_local", "slice_axis": slice_axis,
                      "slice_m": slice_m, "operation_trace": trace}
            if local_box_m is not None:
                result["selection_search"] = {"local_box_m": local_box_m,
                                              "coarse_depth": min(depth, target.tree["max_depth"]),
                                              "coverage": "outward_cell_cover"}
            return result

        return query

    def _group_cells(self, *, selection, state="solid", max_nodes=4096, max_contacts=100000, slice_axis="z", slice_m=None,
                     branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_connectivity import connected_cell_regions

        context, (target,) = self._cell_inputs(branch, step, selection)
        if type(max_contacts) is not int or not 0 <= max_contacts <= 1000000:
            raise WorldError("max_contacts must be an integer from 0 through 1000000")

        def query():
            walk = target.walk(max_nodes, slice_axis=slice_axis, slice_m=slice_m)
            result = connected_cell_regions(target.tree, walk, state=state, max_contacts=max_contacts)
            for component in result["components"]:
                component["selection"] = {**target.ref, "regions": component.pop("regions")}
            return {**context, **target.receipt(walk), **result, "coordinate_space": "asset_local",
                    "slice_axis": slice_axis, "slice_m": slice_m}

        return query

    def _bound_cell_volume(self, *, selection=None, tolerance_m3=None, max_nodes=4096, continuation_ref=None,
                           branch=_OMITTED, step=_OMITTED):
        from ...core.validation import finite_number
        from ...geometry.queries.cell_volume_bounds import CellVolumeBounds

        name = "geometry-bound-cell-volume"
        if type(max_nodes) is not int or not 1 <= max_nodes <= 65536:
            raise WorldError("max_nodes must be an integer from 1 through 65536")
        if continuation_ref is not None:
            if selection is not None or tolerance_m3 is not None:
                raise WorldError("resume with continuation_ref and max_nodes; selection and tolerance are already bound")
            return self._resume_cell_query(name, continuation_ref, branch, step, max_nodes=max_nodes)
        if not finite_number(tolerance_m3) or tolerance_m3 < 0:
            raise WorldError("tolerance_m3 must be a finite nonnegative interval width")
        context, (target,) = self._cell_inputs(branch, step, selection)
        search = CellVolumeBounds(target.tree, target.read_node, target.regions, tolerance_m3)
        context.update(selection={**target.ref, "regions": search.regions}, coordinate_space="asset_local",
                       geometry_version=target.geometry_version, source_volume_status=target.volume_status,
                       source_material_bounds_certified=target.bounds_apply_to_source)
        return self._cell_query_page(name, context, search.advance, max_nodes=max_nodes)

    def _measure_cells(self, *, selection, axis="z", slice_m=None, max_nodes=4096,
                       branch=_OMITTED, step=_OMITTED):
        from ...core.geometry_reads import current_geometry_reads
        from ...geometry.queries.cell_selection import normalize_regions
        context, (target,) = self._cell_inputs(branch, step, selection)
        normalized_regions = normalize_regions(target.regions, target.tree["max_depth"])
        cache_key = (target.ref["asset_ref"], target.ref["part_id"],
                     tuple((region["depth"], region["morton"]) for region in normalized_regions),
                     axis, slice_m, max_nodes)

        def query():
            with self._cell_measurement_cache_lock:
                stored = self._cell_measurement_cache.get(cache_key)
                if stored is not None:
                    self._cell_measurement_cache.move_to_end(cache_key)
            cached = deepcopy(stored) if stored is not None else None

            if cached is None:
                events = []
                walk = target.walk(max_nodes, events=events)
                boundary = len(events)
                measurement = measure_selection(target.tree, walk, axis=axis, slice_m=slice_m, events=events)
                cached = {"walk": walk, "measurement": measurement, "events": events,
                          "traversal_event_count": boundary}
                cache_events = len(events)
                if walk["complete"] and cache_events <= 100000:
                    stored = deepcopy(cached)
                    stored["event_count"] = cache_events
                    with self._cell_measurement_cache_lock:
                        previous = self._cell_measurement_cache.pop(cache_key, None)
                        if previous is not None:
                            self._cell_measurement_cache_events -= previous["event_count"]
                        self._cell_measurement_cache[cache_key] = stored
                        self._cell_measurement_cache_events += cache_events
                        while (len(self._cell_measurement_cache) > 8
                               or self._cell_measurement_cache_events > 100000):
                            _, removed = self._cell_measurement_cache.popitem(last=False)
                            self._cell_measurement_cache_events -= removed["event_count"]
            else:
                reads = current_geometry_reads.get()
                if reads is not None:
                    reads.cell_measurement_cache_hits += 1

            walk = cached["walk"]
            measurement = cached["measurement"]
            events = cached["events"]
            boundary = cached["traversal_event_count"]
            atoms = [{"label": "遍历选区", "operation": "geometry-select-cells", "start": 0, "count": boundary},
                     {"label": "逐格累加材料体积", "operation": "accumulate-cell-volume", "start": boundary,
                      "count": len(events) - boundary}]
            trace = target.operation_trace("geometry-measure-cells", context, walk, events, atoms)
            return {**context, **target.receipt(walk), **measurement, "coordinate_space": "asset_local",
                    "operation_trace": trace}

        return query

    def _find_cell_sections(self, *, selection, target_area_m2, axis="z", position_range_m=None,
                            max_nodes=4096, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_section_search import find_cell_sections

        context, (target,) = self._cell_inputs(branch, step, selection)

        def query():
            walk = target.walk(max_nodes, slice_axis=axis, position_range_m=position_range_m)
            result = find_cell_sections(target.tree, walk, axis=axis, target_area_m2=target_area_m2,
                                        position_range_m=position_range_m)
            return {**context, **target.receipt(walk), **result, "coordinate_space": "asset_local"}

        return query

    def _compare_cell_footprints(self, *, subject, container, axis="z", max_nodes=4096,
                                 branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_footprint_relation import compare_cell_footprints

        context, (a, b) = self._cell_inputs(branch, step, subject, container)

        def query():
            first = a.walk(max_nodes)
            second = b.walk(max_nodes)
            result = compare_cell_footprints(a.tree, first, a.pose, b.tree, second, b.pose, axis=axis)
            return {**context, **result, "subject": a.receipt(first), "container": b.receipt(second)}

        return query

    def _measure_cell_footprint_distance(self, *, selection, segment_uv_m, threshold_m=None, axis="z",
                                         max_nodes=4096, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_footprint_distance import measure_footprint_boundary_distance

        context, (target,) = self._cell_inputs(branch, step, selection)

        def query():
            walk = target.walk(max_nodes)
            distance = measure_footprint_boundary_distance(target.tree, walk, target.pose, axis=axis,
                                                           segment_uv_m=segment_uv_m, threshold_m=threshold_m)
            return {**context, **target.receipt(walk), **distance, "coordinate_space": "world"}

        return query

    def _align_cells(self, *, moving, fixed, axis, mode="center", max_nodes=4096,
                     branch=_OMITTED, step=_OMITTED):
        context, targets = self._cell_inputs(branch, step, moving, fixed)
        if axis not in ("x", "y", "z") or mode not in ("min", "center", "max"):
            raise WorldError("alignment requires an x/y/z world axis and a min/center/max mode")

        def query():
            supports = []
            result = {**context, "coordinate_space": "world", "axis": axis, "mode": mode}
            for name, target in zip(("moving", "fixed"), targets):
                walk = target.walk(max_nodes)
                support = directional_world_support(target.tree, walk, target.pose, axis)
                result[name] = {**target.receipt(walk), "support_world_m": support}
                supports.append(support)
            delta = None if None in supports else align_support_intervals(*supports, mode)
            return {**result, "translation_interval_m": delta,
                    "status": "bounded" if delta is not None else "unresolved_no_solid_witness"}

        return query

    def _measure_cell_clearance(self, *, moving=_OMITTED, fixed=_OMITTED, max_nodes=4096, max_pairs=4096,
                                continuation_ref=_OMITTED, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.indexed_clearance import IndexedClearance

        for label, value in (("max_nodes", max_nodes), ("max_pairs", max_pairs)):
            if type(value) is not int or not 1 <= value <= 65536:
                raise WorldError(f"{label} must be an integer from 1 through 65536")
        name = "geometry-measure-cell-clearance"
        budgets = {"max_nodes": max_nodes, "max_pairs": max_pairs}
        if continuation_ref is not _OMITTED:
            if moving is not _OMITTED or fixed is not _OMITTED:
                raise WorldError("a continuation uses its original moving and fixed selections")
            return self._resume_cell_query(name, continuation_ref, branch, step, **budgets)
        context, targets = self._cell_inputs(branch, step, moving, fixed)
        search = IndexedClearance(*targets)

        def advance(**limits):
            result, more = search.advance(**limits)
            for key, target, tree in zip(("moving", "fixed"), targets, (search.a, search.b)):
                result[key] = target.receipt({"regions": tree.regions, "node_reads": tree.reads,
                    "visited_nodes": tree.reads, "complete": not more, "stop_reason": result["stop_reason"],
                    "frontier": []})
                result[key]["traversal"]["scope"] = "distance_candidates_across_pages"
            return {**result, "coordinate_space": "world"}, more

        return self._cell_query_page(name, context, advance, **budgets)

    def _extrude_cells(self, *, selection, axis, start_m, end_m, max_nodes=4096, max_output_nodes=32768,
                       branch=_OMITTED, step=_OMITTED):
        from ...geometry.editing.cell_extrusion import build_cell_extrusion

        context, (target,) = self._cell_inputs(branch, step, selection)
        if type(max_output_nodes) is not int or not 1 <= max_output_nodes <= 65536:
            raise WorldError("max_output_nodes must be an integer from 1 through 65536")
        walk = target.walk(max_nodes)
        asset = build_cell_extrusion(target.tree, walk, axis=axis, start_m=start_m, end_m=end_m,
                                     source_asset_ref=target.ref["asset_ref"], source_part_id=target.ref["part_id"],
                                     max_output_nodes=max_output_nodes)
        return {**self._publish_cell_asset(context, target, walk, asset),
                "axis": axis, "start_m": start_m, "end_m": end_m}

    def _clip_cells(self, *, selection, plane_point_m, plane_normal, keep_side="positive", extra_levels=0,
                    max_nodes=4096, max_output_nodes=32768, branch=_OMITTED, step=_OMITTED):
        from ...geometry.editing.cell_clip import build_cell_clip

        context, (target,) = self._cell_inputs(branch, step, selection)
        if type(max_output_nodes) is not int or not 1 <= max_output_nodes <= 65536:
            raise WorldError("max_output_nodes must be an integer from 1 through 65536")
        walk = target.walk(max_nodes)
        asset = build_cell_clip(target.tree, walk, plane_point_m=plane_point_m, plane_normal=plane_normal,
                                keep_side=keep_side, extra_levels=extra_levels, source_asset_ref=target.ref["asset_ref"],
                                source_part_id=target.ref["part_id"], max_output_nodes=max_output_nodes)
        return {**self._publish_cell_asset(context, target, walk, asset),
                "plane_point_m": plane_point_m, "plane_normal": plane_normal, "keep_side": keep_side,
                "extra_levels": extra_levels}

    def _publish_cell_asset(self, context, target, walk, asset):
        if self._store.put_asset(asset["asset_ref"], asset):
            self.revision += 1
        return {**context, "input": target.receipt(walk), "asset_ref": asset["asset_ref"],
                "part_id": asset["parts"][0]["part_id"], "coordinate_space": "asset_local",
                "bounds_m": asset["voxel_bounds_m"]}
