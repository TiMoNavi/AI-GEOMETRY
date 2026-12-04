"""Entity-level geometric query handlers for a session."""

from ...geometry.queries.geometry_inspection import query_entity_bounds
from ...geometry.queries.geometry_point import query_point_to_part
from ...geometry.queries.geometry_relations import query_entity_relation
from ...geometry.queries.queries import query_cube_clearance
from ...geometry.queries.scene_distance import query_scene_distance
from ...core.rotation import IDENTITY, is_lattice_rotation, rotation_matrix
from ...core.errors import WorldError
from ...core.validation import finite_number
from ...core.world import cube_local_bounds_m, geometry_world, placed_bounds, world_poses
from ..sentinels import _OMITTED


class EntityQueryHandlers:
    def _geometry_locate_bounds(self, *, entity_id, part_id=None, branch=_OMITTED, step=_OMITTED, compare_to=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id: {entity_id}")
        if entity.get("kind") == "assembly":
            raise WorldError("select a geometry member of the assembly using geometry-list-children")
        if part_id is not None and (not isinstance(part_id, str) or not part_id.strip()):
            raise WorldError("part_id must be a non-empty string")
        ref = entity.get("geometry_ref")
        selected = None
        if part_id is not None:
            if ref is None:
                raise WorldError("part_id requires a geometry instance")
            bounds, basis, verified = self._store.part_location_box(ref, part_id, entity["local_bounds_m"])
            if verified:
                selected = {"entity_id": entity_id, "part_id": part_id, "asset_ref": ref}
        elif ref is not None:
            bounds, basis = entity["local_bounds_m"], "entity_voxel_envelope"
        else:
            bounds, basis = cube_local_bounds_m(world, entity), "grid_cube"
        axes, shift = world_poses(world)[entity_id]
        world_box = placed_bounds(bounds, axes, shift)
        if not all(finite_number(v) for corner in world_box.values() for v in corner):
            raise WorldError("location envelope exceeds finite world coordinates")
        result = {"branch": branch, "step": step, "world_version": world["version"],
                "geometry_version": entity["geometry_version"], "entity_id": entity_id, "asset_ref": ref,
                "part_id": selected["part_id"] if selected else None, "selection": selected,
                "unit": "m", "geometry_basis": basis, "measurement_target": "conservative_location_envelope",
                "local_bounds_m": bounds, "world_bounds_m": world_box,
                "translation_m": list(shift), "rotation_axes": list(axes)}
        if compare_to is not _OMITTED:
            if not isinstance(compare_to, dict) or set(compare_to) != {"branch", "step"}:
                raise WorldError("compare_to requires branch and step")
            previous_branch, previous_step, previous, _ = self._snapshot(compare_to["branch"], compare_to["step"])
            prior = next((item for item in previous["entities"] if item["id"] == entity_id), None)
            comparison = {"branch": previous_branch, "step": previous_step, "world_version": previous["version"],
                          "entity_id": entity_id, "exists": prior is not None}
            if prior is not None:
                old_axes, old_shift = world_poses(previous)[entity_id]
                old_ref = prior.get("geometry_ref")
                same_shape = old_ref == ref and prior.get("kind") != "assembly"
                if same_shape and ref is None:
                    same_shape = cube_local_bounds_m(previous, prior) == bounds
                comparison.update(asset_ref=old_ref, geometry_version=prior["geometry_version"],
                                  rotation_axes=list(old_axes), translation_m=list(old_shift),
                                  same_local_geometry=same_shape,
                                  same_world_pose=(rotation_matrix(old_axes) == rotation_matrix(axes)
                                                   and old_shift == shift))
            result["comparison_snapshot"] = comparison
        if selected:
            result["placement_measurement"] = {
                "tool": "geometry-locate-cell-anchor", "basis": "indexed_surface",
                "selection": selected,
                "usage": "For precision placement, measure the reference surface and moving part in world axes. "
                         "Use min/max for a support plane and center for the midpoint of two extrema. "
                         "Repeat the measurements at the edited step to verify the requested offsets.",
            }
        return result

    def _prepare_query_cube_clearance(self, *, entity_id, point_m, query_options=None,
                                      branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)

        def query():
            result = query_cube_clearance(world, entity_id, point_m, query_options)
            return {"branch": branch, "step": step, **result}

        return query

    def _prepare_query_scene_distance(self, *, point_m, query_options=None,
                                      branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        assets = self._world_assets(world)

        def query():
            result = query_scene_distance(world, point_m, query_options, geometry_assets=assets)
            return {"branch": branch, "step": step, **result}

        return query

    def _prepare_query_entity_relation(self, *, entity_a_id, entity_b_id, part_a_id=None,
                                       part_b_id=None, query_options=None,
                                       branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        targets = ((entity_a_id, part_a_id), (entity_b_id, part_b_id))
        requested_parts = {}
        for entity in world["entities"]:
            ref = entity.get("geometry_ref")
            for target, part_id in targets:
                if ref and entity["id"] == target:
                    if part_id is not None and (not isinstance(part_id, str) or not part_id):
                        raise WorldError("part_id must be a non-empty string")
                    requested_parts.setdefault(ref, set()).add(part_id)
        policy = query_options.get("source_policy") if isinstance(query_options, dict) else None
        if policy is None and requested_parts and (query_options is None or isinstance(query_options, dict)):
            query_options = {**(query_options or {}), "source_policy": "adaptive_cells"}
            policy = "adaptive_cells"
        assets = {ref: self._store.indexed_asset(ref, self._lock, part_ids=None if None in names else names,
                                                 include_surface=policy in ("adaptive_cells", "source_surface",
                                                                            "source_topology"))
                  for ref, names in requested_parts.items()}

        def source_loader(asset_ref):
            with self._lock:
                return self._store.surface_bytes(assets[asset_ref])

        def query(suspend):
            if policy in ("source_topology", "source_surface"):
                from ...geometry.queries.surface_clearance import query_surface_clearance
                if policy == "source_topology":
                    from ...geometry.queries.surface_topology import query_surface_topology
                    query_source = query_surface_topology
                else:
                    query_source = query_surface_clearance
                return query_source(
                    world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
                    query_options=query_options, geometry_assets=assets, source_loader=source_loader,
                    _suspend=suspend,
                )
            return query_entity_relation(
                world, entity_a_id, entity_b_id, part_a_id=part_a_id, part_b_id=part_b_id,
                query_options=query_options, geometry_assets=assets,
                source_loader=source_loader if policy == "adaptive_cells" else None,
                _suspend=suspend,
            )

        return self._adaptive_query({"branch": branch, "step": step}, query)

    def _prepare_query_entity_bounds(self, *, entity_id, part_id=None,
                                     branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        assets = self._world_assets(world)

        def query():
            def source_loader(asset):
                with self._lock:
                    return self._store.surface_bytes(asset)
            result = query_entity_bounds(world, entity_id, part_id=part_id, geometry_assets=assets,
                                         source_loader=source_loader)
            return {"branch": branch, "step": step, **result}

        return query

    def _prepare_query_point_to_part(self, *, entity_id, part_id, point_m,
                                     triangle_budget=1_000_000, max_cells=1_000_000, threshold_m=None,
                                     branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        world = geometry_world(world)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("query_point_to_part requires an entity with a geometry asset")
        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")
        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id], include_surface=True)
        source_ref = asset.get("source_blob_ref")
        translation = entity["translation_m"]
        axes = entity.get("rotation_axes", IDENTITY)
        key = (asset_ref, part_id, tuple(translation), tuple(axes)) if is_lattice_rotation(axes) else None

        def save_bound(point, squared_lower):
            with self._lock:
                self._point_distance_bounds[key] = (point, squared_lower)
                self._point_distance_bounds.move_to_end(key)
                if len(self._point_distance_bounds) > 64:
                    self._point_distance_bounds.popitem(last=False)

        def source_bytes():
            with self._lock:
                return self._store.get_geometry_blob(source_ref) if source_ref else b""

        def query(suspend):
            with self._lock:
                prior = self._point_distance_bounds.get(key) if key is not None and threshold_m is not None else None
            return query_point_to_part(
                asset, source_bytes, part_id, point_m,
                translation_m=translation, rotation_axes=axes,
                triangle_budget=triangle_budget,
                max_cells=max_cells, threshold_m=threshold_m, _suspend=suspend,
                _prior_point_bound=prior, _save_point_bound=save_bound if key is not None else None,
            )

        return self._adaptive_query({"branch": branch, "step": step, "entity_id": entity_id,
                                     "world_version": world["version"]}, query)
