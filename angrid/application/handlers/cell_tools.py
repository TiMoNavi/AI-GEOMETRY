"""Compose geometry queries from immutable, part-local occupancy selections."""

import json
from math import prod

from ...core.errors import WorldError
from ...core.operation_events import operation_event_buffer
from ...core.validation import finite_number
from ...core.world import world_poses
from ...geometry.assets.adaptive import octree_parts
from ...geometry.assets.voxel_assets import is_cell_derived_asset
from ...geometry.assets.volume import part_volume_status
from ...geometry.queries.cell_alignment import align_support_intervals, directional_world_support
from ...geometry.queries.cell_measurements import measure_pruned_section, measure_selection
from ...geometry.queries.cell_selection import WHOLE_CELL_SCAN_SCOPES, normalize_regions, walk_selection
from ..sentinels import _OMITTED
from .cell_motion import CellMotionHandlers
from .cell_anchor import CellAnchorHandlers
from .cell_openings import CellOpeningHandlers
from .cell_evidence import CellEvidenceHandlers
from .cell_priority import CellPriorityHandlers, priority_hint


def _check_scan_scope(tool, scope, tree, regions, *, bounded, alternative):
    if scope is _OMITTED:
        return
    whole_scopes = WHOLE_CELL_SCAN_SCOPES[tool]
    if scope not in ("local", *whole_scopes):
        raise WorldError(f"scan_scope for {tool} must be one of {', '.join(('local', *whole_scopes))}")
    if scope == "local" and not bounded:
        normalized = normalize_regions(regions, tree["max_depth"])
        if normalized and normalized[0]["depth"] == 0:
            raise WorldError(f"{tool} would traverse the whole part. {alternative} "
                             f"For a required whole-part result, set scan_scope to {' or '.join(whole_scopes)}.")


def _part_selection(selection, part_fields):
    if selection is _OMITTED:
        return part_fields
    if part_fields:
        raise WorldError("Pass the part fields inside selection or at the top level, not both.")
    return selection


def _available_parts(store, entity):
    ref = entity["geometry_ref"]
    page = store.inventory_page(ref, 0, 6)
    names = ", ".join(repr(item["part_id"]) for item in page["parts"])
    message = f"entity_id={entity['id']!r} has part_id values {names}"
    if page["next_offset"] is not None:
        message += f" (first {len(page['parts'])} of {page['part_count']}, see list_geometry_parts(asset_ref={ref!r}))"
    return message + "."


def _encode_cell_measurement(cached):
    # The measurement and its exact ordered events have already consumed the selected cells.
    walk = cached["walk"]
    summary = {key: walk[key] for key in
               ("regions", "node_reads", "visited_nodes", "complete", "stop_reason", "frontier")}
    return json.dumps({**cached, "walk": summary}, separators=(",", ":"), allow_nan=False).encode("utf-8")


class _Selection:
    def __init__(self, store, lock, world, poses, selection, *, material_pages=False):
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
        asset = store.indexed_asset(ref, lock, part_ids=[part_id], material_pages=material_pages)
        part_entry = next(octree_parts(asset, part_id), None)
        if part_entry is None:
            message = (f"unknown geometry part_id {part_id!r} for entity_id={entity_id!r}. "
                       "Select the placed instance with entity_id and a part of its asset with part_id. "
                       + _available_parts(store, entity))
            other = next((item for item in world["entities"] if item["id"] == part_id
                          and item is not entity and item.get("geometry_ref")), None)
            if other is not None:
                message += " The supplied part_id matches another instance. " + _available_parts(store, other)
            raise WorldError(message)
        _, self.tree, self.read_node = part_entry
        part = asset["parts"][0]
        self.projection_grids = part.get("projection_grids", [])
        self.material_cell_counts = part.get("indexed_material_cell_counts")
        self.root_volume_summary = part.get("indexed_root_volume")
        self.triangle_count = part.get("triangle_count", 0)
        self.read_surface_faces = asset.read_surface_faces
        self.store = store
        self.regions = selection.get("regions")
        self.ref = {"entity_id": entity_id, "part_id": part_id, "asset_ref": ref}
        self.pose = poses[entity_id]
        self.entity_bounds = entity["local_bounds_m"]
        self.volume_status = part_volume_status(part)
        self.has_surface_candidates = (part.get("surface_evidence") or {}).get("candidate_coverage") == "conservative"
        self.bounds_apply_to_source = self.volume_status == "solid_for_closed_meshes" and self.has_surface_candidates
        self.material_bounds_certified = self.bounds_apply_to_source or is_cell_derived_asset(asset)
        self.geometry_version = entity["geometry_version"]

    def query_region(self, depth, local_box_m, *, tool, scope, sliced):
        """Resolve a conservative local box and intersect it with the input selection before reading nodes."""
        from ...geometry.queries.cell_selection import broad_part_window, regions_covering_local_box, regions_fill_window
        from ...geometry.queries.cell_sets import combine_regions

        max_depth = self.tree["max_depth"]
        if depth is _OMITTED:
            depth = max_depth
        if type(depth) is not int or not 0 <= depth <= 17:
            raise WorldError("depth must be an integer from 0 through 17")
        depth = min(depth, max_depth)
        if scope == "local" and not sliced and depth > 3 and (local_box_m is not None or self.regions is not None):
            bounds, _, _ = self.store.part_location_box(self.ref["asset_ref"], self.ref["part_id"], self.entity_bounds)
            spans = broad_part_window(self.tree, bounds, local_box_m, depth)
            if (spans and prod(end - start for start, end in spans) > 512
                    and regions_fill_window(self.regions, max_depth, depth, spans)):
                scopes = " or ".join(WHOLE_CELL_SCAN_SCOPES[tool])
                raise WorldError(f"The selected area covers nearly the whole part at depth {depth}. "
                                 f"Use a feature-sized local_box_m, a single section, or locate candidate regions "
                                 f"at depth 3. For the complete part use scan_scope={scopes}.")
        if local_box_m is None:
            return depth, self.regions
        cover = regions_covering_local_box(self.tree, local_box_m, depth, canonical=True)
        if self.regions is None:
            return depth, cover
        return depth, combine_regions(self.regions, cover, max_depth, "intersection")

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

    def progress_target(self, role="subject"):
        axes, shift = self.pose
        return {"entity_id": self.ref["entity_id"], "part_id": self.ref["part_id"], "role": role,
                "tree": {"origin_m": self.tree["origin_m"], "root_size_m": self.tree["root_size_m"]},
                "world_pose": {"translation": list(shift), "axes": list(axes)}}

    def operation_trace(self, operation, context, walk, events, atoms, *, selected_count=None):
        flush = getattr(events, "flush", None)
        if flush:
            flush()
        axes, shift = self.pose
        return {"schema_version": 1, "operation": operation, **self.ref,
                "branch": context["branch"], "step": context["step"], "world_version": context["world_version"],
                "geometry_version": self.geometry_version, "coordinate_space": "asset_local",
                "tree": {"origin_m": self.tree["origin_m"], "root_size_m": self.tree["root_size_m"],
                         "max_depth": self.tree["max_depth"]},
                "rotation_axes": list(axes), "translation_m": list(shift),
                "capture_complete": True, "traversal_complete": walk["complete"], "stop_reason": walk["stop_reason"],
                "visited_nodes": walk["visited_nodes"], "node_reads": walk["node_reads"],
                "selected_count": len(walk["cells"]) if selected_count is None else selected_count,
                "event_count": len(events), "events": events, "atoms": atoms}


class CellToolHandlers(CellMotionHandlers, CellEvidenceHandlers, CellAnchorHandlers, CellOpeningHandlers, CellPriorityHandlers):
    def _cell_inputs(self, branch, step, *selections, material_walk_budget=None):
        branch, step, world, _ = self._snapshot(branch, step)
        poses = world_poses(world)
        use_pages = type(material_walk_budget) is int and material_walk_budget >= 64
        context = {"branch": branch, "step": step, "world_version": world["version"],
                   "geometry_basis": "stored_octree_cells", "measurement_target": "stored_material_coverage"}
        return context, [_Selection(self._store, self._lock, world, poses, selection, material_pages=use_pages)
                         for selection in selections]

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

    def _select_cells(self, *, selection=_OMITTED, depth=1, states=None, max_nodes=4096, slice_axis="z", slice_m=None,
                      local_box_m=None, scan_scope=_OMITTED, format="cells",
                      branch=_OMITTED, step=_OMITTED, **part_fields):
        from ...geometry.queries.cell_ascii_slice import ascii_cell_slice
        context, (target,) = self._cell_inputs(branch, step, _part_selection(selection, part_fields),
                                              material_walk_budget=max_nodes)
        if format not in ("cells", "ascii") or (format == "ascii" and slice_m is None):
            raise WorldError("format must be cells or ascii. An ASCII slice requires slice_m in asset-local metres.")
        depth, regions = target.query_region(depth, local_box_m, tool="geometry-select-cells",
                                             scope=scan_scope, sliced=slice_m is not None)
        allowed = {"mixed", "solid", "boundary", "unknown", "empty"}
        if states is not None and (not isinstance(states, list) or not states
                                   or any(not isinstance(s, str) or s not in allowed for s in states)):
            raise WorldError("states must be a nonempty array of occupancy states")
        _check_scan_scope("geometry-select-cells", scan_scope, target.tree, regions,
                          bounded=depth <= 3 or slice_m is not None,
                          alternative="Start with depth <= 3, a smaller local_box_m, slice_m, or candidate regions.")
        accepted = allowed if states is None else set(states)

        def query():
            events = operation_event_buffer({**context, "operation": "geometry-select-cells",
                "targets": [target.progress_target()]})
            walk = target.walk(max_nodes, regions=regions, stop_depth=depth,
                               slice_axis=slice_axis, slice_m=slice_m, accepted_states=accepted, events=events)
            cells = walk["cells"]
            atoms = [{"label": "遍历选区", "operation": "geometry-select-cells", "start": 0, "count": len(events)}]
            trace = target.operation_trace("geometry-select-cells", context, walk, events, atoms)
            result = {**context, **target.receipt(walk), "coordinate_space": "asset_local", "slice_axis": slice_axis,
                      "slice_m": slice_m, "operation_trace": trace,
                      "state_filter": {"accepted_states": sorted(accepted),
                                       "excluded_counts_by_state": walk["state_filter_counts"]}}
            if format == "ascii":
                result["ascii_slice"] = ascii_cell_slice(target.tree, walk, depth)
                result["subject"] = target.ref
                del result["selection"]  # The input region cover can include unvisited or filtered cells.
            else:
                result["cells"] = cells
                result["selection"]["regions"] = [{"depth": cell["depth"], "morton": cell["morton"]} for cell in cells]
                if slice_m is None and walk["complete"] and scan_scope in (_OMITTED, "local"):
                    hint = priority_hint(cells, target.tree["max_depth"])
                    if hint:
                        result["followup_hint"] = hint
            if local_box_m is not None:
                result["selection_search"] = {"local_box_m": local_box_m,
                                              "coarse_depth": depth,
                                              "coverage": "outward_cell_cover"}
            return result

        return query

    def _group_cells(self, *, selection, state="solid", max_nodes=4096, max_contacts=100000, slice_axis="z", slice_m=None,
                     scan_scope=_OMITTED, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_connectivity import connected_cell_regions

        context, (target,) = self._cell_inputs(branch, step, selection)
        if type(max_contacts) is not int or not 0 <= max_contacts <= 1000000:
            raise WorldError("max_contacts must be an integer from 0 through 1000000")
        _check_scan_scope("geometry-group-cells", scan_scope, target.tree, target.regions,
                          bounded=slice_m is not None,
                          alternative="Pass candidate regions from geometry-select-cells or group one slice_m.")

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
        search = CellVolumeBounds(target.tree, target.read_node, target.regions, tolerance_m3,
                                  root_summary=target.root_volume_summary)
        context.update(selection={**target.ref, "regions": search.regions}, coordinate_space="asset_local",
                       geometry_version=target.geometry_version, source_volume_status=target.volume_status,
                       source_material_bounds_certified=target.bounds_apply_to_source)
        return self._cell_query_page(name, context, search.advance, max_nodes=max_nodes)

    def _measure_cells(self, *, selection=_OMITTED, axis="z", slice_m=None, measure="all", max_nodes=4096,
                       local_box_m=None, depth=_OMITTED, scan_scope=_OMITTED, branch=_OMITTED,
                       step=_OMITTED, **part_fields):
        from ...core.geometry_reads import current_geometry_reads
        from ...core.validation import finite_number
        if measure not in ("all", "section"):
            raise WorldError("measure must be all or section")
        if axis not in ("x", "y", "z"):
            raise WorldError("cell measurement requires a local x/y/z axis")
        if (measure == "section" or slice_m is not None) and not finite_number(slice_m):
            raise WorldError("a section measurement requires a finite local slice_m")
        if type(max_nodes) is not int or not 1 <= max_nodes <= 65536:
            raise WorldError("max_nodes must be an integer from 1 through 65536 per selection")
        context, (target,) = self._cell_inputs(branch, step, _part_selection(selection, part_fields),
                                              material_walk_budget=max_nodes)
        depth, regions = target.query_region(depth, local_box_m, tool="geometry-measure-cells",
                                             scope=scan_scope, sliced=measure == "section")
        normalized_regions = normalize_regions(regions, target.tree["max_depth"])
        _check_scan_scope("geometry-measure-cells", scan_scope, target.tree, normalized_regions,
                          bounded=measure == "section",
                          alternative="Use geometry-locate-bounds for localization, pass candidate regions, "
                                      "or request measure=section with slice_m for one cross-section.")
        cache_key = (target.ref["asset_ref"], target.ref["part_id"],
                     tuple((region["depth"], region["morton"]) for region in normalized_regions),
                     measure, axis, slice_m, max_nodes, depth)

        def query():
            with self._cell_measurement_cache_lock:
                stored = self._cell_measurement_cache.get(cache_key)
                if stored is not None:
                    self._cell_measurement_cache.move_to_end(cache_key)
            if stored is None:
                events = operation_event_buffer({**context, "operation": "geometry-measure-cells",
                    "targets": [target.progress_target()]})
                walk = target.walk(max_nodes, regions=normalized_regions, stop_depth=depth, events=events,
                                   slice_axis=axis, slice_m=slice_m if measure == "section" else None)
                boundary = len(events)
                if measure == "section":
                    measurement = measure_pruned_section(target.tree, walk, events=events)
                else:
                    measurement = measure_selection(target.tree, walk, axis=axis, slice_m=slice_m, events=events)
                cached = {"walk": walk, "selected_count": len(walk["cells"]), "measurement": measurement, "events": events,
                          "traversal_event_count": boundary}
                cache_events = len(events)
                if walk["complete"] and cache_events <= 100000:
                    stored = {"payload": _encode_cell_measurement(cached), "event_count": cache_events}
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
                cached = json.loads(stored["payload"])
                reads = current_geometry_reads.get()
                if reads is not None:
                    reads.cell_measurement_cache_hits += 1

            walk = cached["walk"]
            measurement = cached["measurement"]
            events = cached["events"]
            boundary = cached["traversal_event_count"]
            label, operation = ("逐格累加截面积", "accumulate-cell-section") if measure == "section" else (
                "逐格累加材料体积", "accumulate-cell-volume")
            atoms = [{"label": "遍历选区", "operation": "geometry-select-cells", "start": 0, "count": boundary},
                     {"label": label, "operation": operation, "start": boundary,
                      "count": len(events) - boundary}]
            trace = target.operation_trace("geometry-measure-cells", context, walk, events, atoms,
                                           selected_count=cached["selected_count"])
            result = {**context, **target.receipt(walk), **measurement, "coordinate_space": "asset_local",
                      "depth": depth, "operation_trace": trace}
            if local_box_m is not None:
                result["selection_search"] = {"local_box_m": local_box_m, "coarse_depth": depth,
                                              "coverage": "outward_cell_cover"}
            return result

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
                                continuation_ref=_OMITTED, branch=_OMITTED, step=_OMITTED, metric=_OMITTED,
                                threshold_m=_OMITTED):
        from ...geometry.queries.indexed_clearance import IndexedClearance

        for label, value in (("max_nodes", max_nodes), ("max_pairs", max_pairs)):
            if type(value) is not int or not 1 <= value <= 65536:
                raise WorldError(f"{label} must be an integer from 1 through 65536")
        name = "geometry-measure-cell-clearance"
        budgets = {"max_nodes": max_nodes, "max_pairs": max_pairs}
        if continuation_ref is not _OMITTED:
            if any(value is not _OMITTED for value in (moving, fixed, metric, threshold_m)):
                raise WorldError("a continuation uses its original selections, metric and threshold")
            return self._resume_cell_query(name, continuation_ref, branch, step, **budgets)
        if threshold_m is not _OMITTED and (
                metric != "indexed_surface" or not finite_number(threshold_m) or threshold_m < 0):
            raise WorldError("threshold_m requires metric=indexed_surface and a finite non-negative distance")
        context, targets = self._cell_inputs(branch, step, moving, fixed)
        if metric == "indexed_surface":
            from ...geometry.queries.surface_clearance import prepare_surface_clearance

            parts = {}
            for target in targets:
                if normalize_regions(target.regions, target.tree["max_depth"]) != [{"depth": 0, "morton": 0}]:
                    raise WorldError("indexed_surface measures whole part surfaces; use a complete part selection")
                parts.setdefault(target.ref["asset_ref"], set()).add(target.ref["part_id"])
            assets = {ref: self._store.indexed_asset(ref, self._lock, part_ids=names, include_surface=True)
                      for ref, names in parts.items()}
            _, _, world, _ = self._snapshot(context["branch"], context["step"])
            a, b = (target.ref for target in targets)
            pair_key = tuple((ref["entity_id"], ref["asset_ref"], ref["part_id"]) for ref in (a, b))
            poses = tuple(target.pose for target in targets)
            previous = self._clearance_face_pairs.get(pair_key)
            seed = previous[1] if previous and previous[0] != poses and threshold_m is not _OMITTED else None
            context.update(measurement_target="unsigned_minimum_surface_to_surface_distance", moving=a, fixed=b)

            def begin():
                query_surface = prepare_surface_clearance(
                    world, a["entity_id"], b["entity_id"], part_a_id=a["part_id"], part_b_id=b["part_id"],
                    geometry_assets=assets, indexed_only=True, initial_faces=seed,
                    query_options={} if threshold_m is _OMITTED else {"threshold_m": threshold_m})

                def surface_page(max_nodes, max_pairs):
                    measured = query_surface(max_nodes, max_pairs)
                    witness = measured["evidence"]
                    if witness is not None:
                        with self._lock:
                            self._clearance_face_pairs[pair_key] = (poses, (witness["face_a"], witness["face_b"]))
                            self._clearance_face_pairs.move_to_end(pair_key)
                            if len(self._clearance_face_pairs) > 64:
                                self._clearance_face_pairs.popitem(last=False)
                    return {**measured, "coordinate_space": "world", "distance_kind": "indexed_surface"}, bool(measured["remaining_pairs"])

                return self._cell_query_page(name, context, surface_page, **budgets)()

            return begin
        if metric is not _OMITTED and metric != "material":
            raise WorldError("metric must be material or indexed_surface")
        search = IndexedClearance(*targets)

        def advance(**limits):
            events = operation_event_buffer({**context, "operation": name, "targets": [
                targets[0].progress_target("moving"), targets[1].progress_target("obstacle")]}, retain=False)
            result, more = search.advance(**limits, events=events)
            if events is not None:
                events.flush()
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
