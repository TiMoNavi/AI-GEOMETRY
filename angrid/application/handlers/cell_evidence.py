"""Compose local occupancy predicates, geometric datums and versioned rechecks."""

import math

from ...core.errors import WorldError
from ...core.operation_events import operation_event_buffer
from ...geometry.assets.voxel_assets import MAX_OCTREE_DEPTH, _cell_bounds
from ..sentinels import _OMITTED


def _recheck(context, target, walk, candidates):
    """Translate ranked evidence addresses into replayable local reads and optional source refinement."""
    addresses = []
    for region in candidates:
        address = {"depth": region["depth"], "morton": region["morton"]}
        if address not in addresses:
            addresses.append(address)
        if len(addresses) == 8:
            break
    if not addresses:
        return None
    selection = {**target.ref, "regions": addresses}
    result = {"selection": selection, "read": {"name": "geometry-select-cells",
              "arguments": {"selection": selection, "depth": MAX_OCTREE_DEPTH,
                            "branch": context["branch"], "step": context["step"]}}}
    if target.has_surface_candidates:
        boundary = {(c["depth"], c["morton"]) for c in walk["cells"] if c["state"] == "boundary"}
        refinements = []
        for address in addresses:
            depth, morton = address["depth"], address["morton"]
            if (depth, morton) in boundary and depth < MAX_OCTREE_DEPTH:
                refinements.append({"name": "geometry-refine-region", "include_diagnostics": True,
                                    "arguments": {**target.ref, "base_version": context["world_version"],
                                                  "region_m": _cell_bounds(target.tree, depth, morton),
                                                  "target_cell_size_m": math.ldexp(target.tree["root_size_m"], -depth-1)}})
        if refinements:
            result["source_refinement_options"] = refinements
            result["source_refinement_envelope"] = {"request_branch": context["branch"],
                                                    "expected_revision_from": "state.revision"}
    return result


class CellEvidenceHandlers:
    def _check_cell_passage(self, *, selection, region, axis, max_contacts=100000, max_nodes=4096,
                            branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_passage import check_cell_passage
        from ...geometry.queries.cell_sets import combine_regions

        context, (target,) = self._cell_inputs(branch, step, selection)
        regions = combine_regions(target.regions, [region], target.tree["max_depth"], "intersection")

        def query():
            events = operation_event_buffer({**context, "operation": "geometry-check-cell-passage",
                "targets": [target.progress_target()]})
            walk = target.walk(max_nodes, regions=regions, events=events)
            search_start = len(events)
            result = check_cell_passage(target.tree, walk, axis=axis, region=region,
                                        max_contacts=max_contacts, events=events)
            path_length = len(result["witness_path"])
            path_start = len(events) - path_length
            atoms = [{"operation": "geometry-select-cells", "label": "遍历限定选区", "start": 0, "count": search_start},
                     {"operation": "search-void", "label": "搜索相邻空域", "start": search_start,
                      "count": path_start - search_start},
                     {"operation": "passage-path", "label": "查看贯通路径", "start": path_start, "count": path_length}]
            trace = target.operation_trace("geometry-check-cell-passage", context, walk, events, atoms)
            trace["passage"] = {key: result[key] for key in (
                "axis", "region", "status", "witness_kind", "stop_reason", "adjacency_search_complete")}
            return {**context, **target.receipt(walk), **result, "coordinate_space": "asset_local",
                    "measurement_target": "bounded_face_connected_void",
                    "operation_trace": trace,
                    "recheck": _recheck(context, target, walk, result["recheck_regions"])}

        return query

    def _track_cell_layers(self, *, selection, axis, positions_m, state="solid", max_nodes=4096, max_contacts=100000,
                           detail="regions", local_box_m=None, scan_scope=_OMITTED,
                           branch=_OMITTED, step=_OMITTED):
        from ...core.validation import finite_number
        from ...geometry.queries.cell_layer_tracking import broad_layer_footprint, track_cell_layers

        if (not isinstance(positions_m, list) or not 2 <= len(positions_m) <= 32
                or not all(map(finite_number, positions_m)) or any(a >= b for a, b in zip(positions_m, positions_m[1:]))):
            raise WorldError("positions_m requires 2 through 32 strictly increasing finite local coordinates")
        if detail not in ("regions", "summary"):
            raise WorldError("detail must be regions or summary")
        if scan_scope is not _OMITTED and scan_scope not in ("local", "whole_layer_sections"):
            raise WorldError("scan_scope for geometry-track-cell-layers must be local or whole_layer_sections")
        context, (target,) = self._cell_inputs(branch, step, selection)
        if scan_scope == "local":
            bounds, _, _ = self._store.part_location_box(target.ref["asset_ref"], target.ref["part_id"],
                                                        target.entity_bounds)
            footprint = broad_layer_footprint(target.tree, bounds, local_box_m, axis, positions_m, target.regions)
            if footprint > 4096:
                raise WorldError(f"These planes span almost the entire part ({footprint} finest grid positions "
                                 "across the sampled sections). Use a candidate's local_box_m or selection.regions. "
                                 "For an overview start with geometry-select-cells at depth 2 or 3. "
                                 "For complete sections across the part, use scan_scope=whole_layer_sections.")

        def query():
            walk = target.walk(max_nodes, slice_axis=axis, positions_m=positions_m, local_box_m=local_box_m)
            result = track_cell_layers(target.tree, walk, axis=axis, positions_m=positions_m, state=state,
                                       max_contacts=max_contacts)
            for layer in result["layers"]:
                for component in layer["components"]:
                    regions = component.pop("regions")
                    if detail == "regions":
                        component["selection"] = {**target.ref, "regions": regions}
                    else:
                        boxes = [_cell_bounds(target.tree, r["depth"], r["morton"]) for r in regions]
                        component["bounds_m"] = [list(map(min, zip(*(b[0] for b in boxes)))),
                                                 list(map(max, zip(*(b[1] for b in boxes))))]
                        component["witness_region"] = regions[0]
            recheck = _recheck(context, target, walk, result["recheck_regions"])
            receipt = target.receipt(walk)
            if local_box_m is not None:
                receipt.update(local_box_m=local_box_m, finest_index_window=walk["finest_index_window"],
                               box_policy="finest_cells_with_positive_volume_in_box")
            if detail == "summary":
                for key in ("recheck_regions", "refinement_regions", "unread_regions"):
                    result[key + "_count"] = len(result[key])
                    result[key] = result[key][:8]
                receipt["remaining_region_count"] = len(receipt["remaining_regions"])
                receipt["remaining_regions"] = receipt["remaining_regions"][:8]
            return {**context, **receipt, **result, "coordinate_space": "asset_local", "detail": detail,
                    "measurement_target": "section_component_correspondences",
                    "recheck": recheck}

        return query

    def _compare_cell_material(self, *, left, right, measure="volumes", max_nodes=4096, max_pairs=4096,
                               branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.cell_material_relation import compare_cell_material, disjoint_material_volume

        if measure not in ("intersection", "volumes"):
            raise WorldError("measure must be intersection or volumes")
        if type(max_pairs) is not int or not 1 <= max_pairs <= 65536:
            raise WorldError("max_pairs must be an integer from 1 through 65536")

        context, (a, b) = self._cell_inputs(branch, step, left, right)

        def query():
            proof = None
            if measure == "intersection" or (a.material_cell_counts is not None and b.material_cell_counts is not None):
                proof = self._separated_motion_pairs([a, b], 1).get((0, 0))
            if proof:
                first, second = a.walk(max_nodes, stop_depth=0), b.walk(max_nodes, stop_depth=0)
                measured = {"status": "separated", "intersection_dimension_interval": [-1, -1],
                            "overlap_volume_interval_m3": [0., 0.], "contact_witness": None,
                            "pair_tests": 0, "max_pairs": max_pairs, "unexamined_pair_count": 0,
                            "pair_retry_action": None, "recheck_pairs": [], "recheck_pair_count": 0,
                            "stop_reason": "disjoint_occupied_envelopes", "separation_proof": proof}
                if measure == "volumes":
                    measured["a_minus_b_volume_interval_m3"] = disjoint_material_volume(a.tree, a.material_cell_counts, a.pose)
                    measured["b_minus_a_volume_interval_m3"] = disjoint_material_volume(b.tree, b.material_cell_counts, b.pose)
            else:
                first, second = a.walk(max_nodes), b.walk(max_nodes)
                measured = compare_cell_material(a.tree, first, a.pose, b.tree, second, b.pose, max_pairs=max_pairs)
                if measure == "intersection":
                    del measured["a_minus_b_volume_interval_m3"], measured["b_minus_a_volume_interval_m3"]
            pairs = measured["recheck_pairs"]
            return {**context, **measured, "measure": measure, "coordinate_space": "world",
                    "left": a.receipt(first), "right": b.receipt(second),
                    "recheck": {"left": _recheck(context, a, first, (p["a"] for p in pairs if "a" in p["recheck_sides"])),
                                "right": _recheck(context, b, second, (p["b"] for p in pairs if "b" in p["recheck_sides"]))}}

        return query

    @staticmethod
    def _local_datum(context, target, kind, max_nodes):
        from ...geometry.queries.cell_datum import fit_cell_datum

        walk = target.walk(max_nodes)
        model = fit_cell_datum(target.tree, walk, kind=kind)
        return {**target.receipt(walk), **model, "coordinate_space": "asset_local",
                "recheck": _recheck(context, target, walk, model["recheck_regions"])}

    def _fit_cell_datum(self, *, selection, kind, max_nodes=4096, branch=_OMITTED, step=_OMITTED):
        context, (target,) = self._cell_inputs(branch, step, selection)
        return lambda: {**context, **self._local_datum(context, target, kind, max_nodes),
                        "measurement_target": "selected_boundary_cell_model"}

    def _measure_cell_datum_angle(self, *, left, right, left_kind="plane", right_kind="plane", max_nodes=4096,
                                  branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.datum_constraints import measure_constraint

        if left_kind not in ("axis", "plane") or right_kind not in ("axis", "plane"):
            raise WorldError("angle measurement requires axis or plane datums")
        context, (a, b) = self._cell_inputs(branch, step, left, right)

        def query():
            first = self._local_datum(context, a, left_kind, max_nodes)
            second = self._local_datum(context, b, right_kind, max_nodes)
            answer = {**context, "coordinate_space": "world", "measurement_target": "fitted_datum_angle",
                      "source_geometry_certified": False,
                      "model_assumptions": {"left": first["model_assumption"], "right": second["model_assumption"]},
                      "left": first, "right": second, "status": "unresolved", "nominal_angle_deg": None,
                      "conditional_angle_interval_deg": None}
            if not first["datum"] or not second["datum"]:
                return answer
            # measure_constraint expresses both directions in the second instance frame.
            def pose(target):
                return {"rotation_axes": target.pose[0], "translation_m": target.pose[1]}
            nominal = measure_constraint(first["datum"], second["datum"], "parallel",
                                         first_pose=pose(a), second_pose=pose(b))["angle_residual_deg"]
            answer["nominal_angle_deg"] = nominal
            errors = [item["direction_error_upper_deg"] for item in (first, second)]
            if all(e is not None for e in errors):
                # Include normalisation and conversion to degrees for the stored rigid matrices.
                radius = math.fsum([*errors, 1e-9])
                answer.update(status="model_conditional",
                              conditional_angle_interval_deg=[max(0., nominal-radius), min(90., nominal+radius)])
            return answer

        return query
