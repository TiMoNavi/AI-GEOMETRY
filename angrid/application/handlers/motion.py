"""Motion-check tool handlers for versioned source geometry."""

from ..sentinels import _OMITTED
from ...core.errors import WorldError
from ...core.world import geometry_world


class MotionHandlers:
    def _prepare_match_section_contours(self, *, moving_entity_id, moving_part_id, moving_section_z_m,
                                        fixed_entity_id, fixed_part_id, fixed_section_z_m, rms_tolerance_m=.001,
                                        min_clearance_m=0., permutation_budget=720, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.section_mating import match_section_contours

        if (moving_entity_id, moving_part_id) == (fixed_entity_id, fixed_part_id):
            raise WorldError("moving and fixed sections must refer to distinct parts")
        measurements = []
        for entity, part, height in ((moving_entity_id, moving_part_id, moving_section_z_m),
                                     (fixed_entity_id, fixed_part_id, fixed_section_z_m)):
            measure, context = self._section_evaluator(entity, part, [0, 0, 1], "world", 1e-9, 100_000,
                                                       branch, step, surface_policy="indexed_only")
            measurements.append((measure, height, context))

        def query():
            sections = [measure([0, 0, z]) for measure, z, _ in measurements]
            result = match_section_contours(*sections, rms_tolerance_m, min_clearance_m, permutation_budget)
            evidence = [{**context, "world_z_m": z, "visited_nodes": section["visited_nodes"],
                         "triangles_tested": section["triangles_tested"]}
                        for (_, z, context), section in zip(measurements, sections)]
            return {**result, "sections": evidence}

        return query

    def _prepare_motion_check_rotation(self, *, moving, obstacles, pivot_m, axis, angle_range_deg,
                                       reference_angle_deg=0, feature_budget=512, cell_pair_budget=4096,
                                       min_interval_deg=0.25, surface_policy="source_mesh", max_faces=100_000,
                                       branch=_OMITTED, step=_OMITTED, followup_strategy=_OMITTED):
        from ...geometry.motion.rotation_sweep import check_rotation, part_selection

        movers = part_selection(moving, "moving")
        fixed = part_selection(obstacles, "obstacles")
        if set(movers).intersection(fixed):
            raise WorldError("a part cannot be both moving and static")
        if surface_policy not in ("source_mesh", "indexed_only"):
            raise WorldError("surface_policy must be source_mesh or indexed_only")
        if followup_strategy is not _OMITTED:
            if followup_strategy not in ("local", "jev"):
                raise WorldError("followup_strategy must be local or jev")
            if surface_policy != "indexed_only":
                raise WorldError("rotation follow-up observations require surface_policy=indexed_only")
        branch, step, world, _ = self._snapshot(branch, step)
        entities = {e["id"]: e for e in geometry_world(world)["entities"]}
        assets, sources, entries = {}, {}, {}
        for key in movers + fixed:
            entity_id, part_id = key
            entity = entities.get(entity_id)
            ref = entity.get("geometry_ref") if entity else None
            if not ref:
                raise WorldError(f"expected an imported or native geometry entity: {entity_id}")
            if ref not in assets:
                assets[ref] = self._store.indexed_asset(ref, self._lock, include_surface=True)
                sources[ref] = self._store.surface_bytes(assets[ref]) if surface_policy == "source_mesh" else None
            asset = assets[ref]
            part = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
            if part is None:
                raise WorldError(f"unknown geometry part: {part_id}")
            entries[key] = entity, asset, part, sources[ref]

        def query():
            result = check_rotation([entries[key] for key in movers], [entries[key] for key in fixed],
                                    pivot_m=pivot_m, axis=axis, angle_range_deg=angle_range_deg,
                                    reference_angle_deg=reference_angle_deg, feature_budget=feature_budget,
                                    cell_pair_budget=cell_pair_budget, min_interval_deg=min_interval_deg,
                                    surface_policy=surface_policy, max_faces=max_faces)
            if followup_strategy is not _OMITTED:
                from .rotation_followup import rotation_followup

                result["followup"] = rotation_followup(result, entities, branch, step, followup_strategy)
            return {"branch": branch, "step": step, "world_version": world["version"], **result}

        return query

    def _prepare_translation_sweep(self, *, moving_entity_id, fixed_entity_id, displacement_m,
                                   moving_part_id=None, fixed_part_id=None, start_offset_m=(0, 0, 0),
                                   max_cells=100_000, triangle_budget=100_000, surface_policy="source_mesh",
                                   branch=_OMITTED, step=_OMITTED):
        from ...geometry.motion.translation_sweep import query_translation_sweep

        branch, step, world, _ = self._snapshot(branch, step)
        targets = {moving_entity_id, fixed_entity_id}
        refs = {e["geometry_ref"] for e in world["entities"] if e["id"] in targets and e.get("geometry_ref")}
        assets = {ref: self._store.indexed_asset(ref, self._lock, include_surface=True) for ref in refs}

        def source_loader(ref):
            with self._lock:
                return self._store.surface_bytes(assets[ref])

        def query():
            result = query_translation_sweep(world, moving_entity_id, fixed_entity_id, displacement_m,
                                             moving_part_id=moving_part_id, fixed_part_id=fixed_part_id,
                                             start_offset_m=start_offset_m, max_cells=max_cells,
                                             triangle_budget=triangle_budget, geometry_assets=assets,
                                             source_loader=source_loader if surface_policy == "source_mesh" else None,
                                             surface_policy=surface_policy)
            return {"branch": branch, "step": step, **result}

        return query
