"""Geometry measurement handlers for a versioned session snapshot."""

from ...geometry.queries.geometry_sections import measure_triangle_mesh_section
from ...geometry.queries.projected_distance import query_asset_projected_distance
from ...core.rotation import IDENTITY, is_lattice_rotation
from ...geometry.assets.volume import part_volume_status
from ...core.errors import WorldError
from ...core.geometry_reads import current_geometry_reads
from ...core.world import geometry_world
from ..sentinels import _OMITTED


class MeasurementHandlers:
    def _datum_snapshot(self, branch, step, first_entity_id, second_entity_id):
        from ...geometry.queries.datum_frames import datum_frame_poses

        branch, step, world, _ = self._snapshot(branch, step)
        poses = datum_frame_poses(world, first_entity_id, second_entity_id)
        return {"branch": branch, "step": step, "world_version": world["version"]}, poses

    def _transform_datum(self, *, datum, source_entity_id=None, target_entity_id=None,
                         branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.datum_frames import transform_datum

        context, poses = self._datum_snapshot(branch, step, source_entity_id, target_entity_id)
        return {**context, "source_entity_id": source_entity_id, "target_entity_id": target_entity_id,
                "evidence_basis": "declared_analytic_datums", "datum": transform_datum(datum, *poses)}

    def _measure_datum_constraint(self, *, first, second, relation, target_offset_m=0,
                                  first_entity_id=None, second_entity_id=None, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.datum_constraints import measure_constraint

        context, poses = self._datum_snapshot(branch, step, first_entity_id, second_entity_id)
        measurement = measure_constraint(first, second, relation, target_offset_m,
                                         first_pose=poses[0], second_pose=poses[1])
        return {**context, "first_entity_id": first_entity_id, "second_entity_id": second_entity_id,
                **measurement}

    def _prepare_solve_translation(self, *, moving_entity_id, constraints, direction_world, tolerance_m,
                                   fixed_entity_id=None, travel_range_m=None, branch=_OMITTED, step=_OMITTED):
        from ...core.world import subtree_entity_ids
        from ...geometry.queries.datum_frames import datum_frame_poses
        from ...geometry.queries.datum_translation import solve_translation
        from ...geometry.queries.translation_preview import verify_translation

        branch, step, world, _ = self._snapshot(branch, step)
        version = world["version"]
        write_guard = {"session_id": self.session_id, "request_branch": branch, "expected_revision": self.revision}

        def query():
            moving_pose, fixed_pose = datum_frame_poses(world, moving_entity_id, fixed_entity_id)
            if moving_entity_id is None:
                raise WorldError("moving_entity_id must name a movable entity or assembly")
            if fixed_entity_id in subtree_entity_ids(world, [moving_entity_id]):
                raise WorldError("the fixed frame would move with the selected entity")
            fixed_world_pose = datum_frame_poses(world, None, fixed_entity_id)[1] if fixed_entity_id else None

            def verify_candidate(delta):
                return verify_translation(world, moving_entity_id, fixed_entity_id, constraints, delta, tolerance_m,
                                          direction_world=direction_world, travel_range_m=travel_range_m)

            result = solve_translation(constraints, direction_world, moving_pose=moving_pose, fixed_pose=fixed_pose,
                                       fixed_world_pose=fixed_world_pose, tolerance_m=tolerance_m,
                                       travel_range_m=travel_range_m, verify_candidate=verify_candidate)
            result.update(branch=branch, step=step, world_version=version, moving_entity_id=moving_entity_id,
                          fixed_entity_id=fixed_entity_id, evidence_basis="declared_analytic_datums",
                          translate_args=None)
            if result["solution_status"] == "feasible":
                result["translate_args"] = {"ids": [moving_entity_id], "base_version": version,
                                            "delta": result["translation_world_m"], "unit": "m"}
                result["translate_envelope"] = write_guard
            return result

        return query

    def _measurement_target(self, entity_id, branch, step):
        branch, step, world, _ = self._snapshot(branch, step)
        resolved = geometry_world(world)
        entity = next((item for item in resolved["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"expected a geometry entity in {branch} step {step}: {entity_id}")
        context = {"branch": branch, "step": step, "world_version": world["version"],
                   "entity_id": entity_id, "translation_m": list(entity["translation_m"])}
        return world, entity, context

    def _prepare_geometry_measure_projection(self, *, entity_id, part_ids=None, component_ids=None, face_ids=None,
                                             plane_point_m=(0, 0, 0),
                                             plane_normal=(0, 0, 1), clip_polygon_uv_m=None,
                                             branch=_OMITTED, step=_OMITTED, surface_policy="source_mesh"):
        from ...geometry.queries.geometry_footprint import measure_projection

        if surface_policy not in ("indexed_only", "source_mesh"):
            raise WorldError("surface_policy must be indexed_only or source_mesh")
        indexed_only = surface_policy == "indexed_only"
        _, entity, context = self._measurement_target(entity_id, branch, step)
        if not entity.get("geometry_ref"):
            raise WorldError("geometry-measure-projection requires an imported or native asset")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, include_surface=True)

        def query():
            source = None
            if not indexed_only:
                with self._lock:
                    source = self._store.surface_bytes(asset)
            measurement = measure_projection(asset, source, part_ids=part_ids, plane_point_m=plane_point_m,
                                             indexed_only=indexed_only,
                                             component_ids=component_ids, face_ids=face_ids,
                                             plane_normal=plane_normal, clip_polygon_uv_m=clip_polygon_uv_m,
                                             translation_m=entity["translation_m"],
                                             rotation_axes=entity.get("rotation_axes", (1, 2, 3)))
            return {**context, **measurement, "surface_policy": surface_policy}

        return query

    def _derive_equal_area_profile(self, **args):
        from ...geometry.editing.planar_profile import derive_equal_area_profile
        return derive_equal_area_profile(**args)

    def _prepare_geometry_query_projection_containment(
            self, *, entity_id, container_entity_id, part_ids=None, container_part_ids=None,
            plane_point_m=(0, 0, 0), plane_normal=(0, 0, 1), branch=_OMITTED, step=_OMITTED,
            surface_policy="source_mesh"):
        from ...geometry.queries.geometry_footprint import project_surface, projection_containment

        if surface_policy not in ("indexed_only", "source_mesh"):
            raise WorldError("surface_policy must be indexed_only or source_mesh")
        indexed_only = surface_policy == "indexed_only"
        _, entity, context = self._measurement_target(entity_id, branch, step)
        _, container, _ = self._measurement_target(container_entity_id, context["branch"], context["step"])
        inputs = []
        for item, selection in ((entity, part_ids), (container, container_part_ids)):
            if not item.get("geometry_ref"):
                raise WorldError("projection containment requires imported or native assets")
            asset = self._store.indexed_asset(item["geometry_ref"], self._lock, include_surface=True)
            inputs.append((asset, item, selection))

        def query():
            projected = []
            sources = {}
            for asset, item, selection in inputs:
                ref = asset["asset_ref"]
                if not indexed_only and ref not in sources:
                    with self._lock:
                        sources[ref] = self._store.surface_bytes(asset)
                # Only container faces whose projections may meet the subject
                # can change containment. Preserve the full subject, including lines.
                window = projected[0][0].bounds if projected and not projected[0][0].is_empty else None
                shape, _, evidence = project_surface(
                    asset, sources.get(ref), part_ids=selection, plane_point_m=plane_point_m,
                    indexed_only=indexed_only,
                    plane_normal=plane_normal, translation_m=item["translation_m"],
                    rotation_axes=item.get("rotation_axes", (1, 2, 3)), candidate_bounds_uv_m=window)
                projected.append((shape, evidence))
            (subject_shape, subject), (container_shape, support) = projected
            return {**context, "container_entity_id": container_entity_id, "subject": subject,
                    "container": support, **projection_containment(subject_shape, container_shape)}

        return query

    def _compute_indexed_volume(self, asset_ref, part_id):
        from ...geometry.queries.geometry_volume import measure_asset_volume

        with self._lock:
            asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id] if part_id else None)
        return measure_asset_volume(asset, part_id=part_id, indexed_only=True)

    def _prepare_geometry_measure_volume(self, *, entity_id, part_id=None, method="source_mesh",
                                         surface_policy="source_mesh", triangle_budget=100_000,
                                         branch=_OMITTED, step=_OMITTED, plane_point_m=None, plane_normal=None):
        from ...geometry.queries.geometry_volume import measure_asset_volume, measure_cube_volume

        world, entity, context = self._measurement_target(entity_id, branch, step)
        if method not in ("source_mesh", "octree_bounds"):
            raise WorldError("method must be source_mesh or octree_bounds")
        if surface_policy not in ("source_mesh", "indexed_only"):
            raise WorldError("unknown volume surface_policy")
        if type(triangle_budget) is not int or not 1 <= triangle_budget <= 1_000_000:
            raise WorldError("triangle_budget must be a positive integer up to 1000000")
        plane = plane_point_m is not None or plane_normal is not None
        if plane and (not part_id or method != "source_mesh"):
            raise WorldError("plane volumes require one part_id and method=source_mesh")
        if not entity.get("geometry_ref"):
            if part_id is not None:
                raise WorldError("a lattice cube has no part_id")
            return {**context, **measure_cube_volume(world["cell_size_m"], method=method)}
        if part_id is not None and (not isinstance(part_id, str) or not part_id):
            raise WorldError("part_id must be a non-empty string")
        if method == "source_mesh":
            asset = self._store.indexed_asset(entity["geometry_ref"], self._lock,
                                              part_ids=None if part_id is None else [part_id])
            if surface_policy == "indexed_only":
                count = sum(part["triangle_count"] for part in asset["parts"])
                if count > triangle_budget:
                    raise WorldError(f"indexed mesh volume requires {count} triangles, exceeding triangle_budget")

                def indexed_volume():
                    from copy import deepcopy

                    if plane:
                        return {**context, **measure_asset_volume(asset, part_id=part_id, indexed_only=True,
                                plane_point_m=plane_point_m, plane_normal=plane_normal), "surface_policy": surface_policy}
                    with self._volume_lock:
                        hits = self._cached_indexed_volume.cache_info().hits
                        result = self._cached_indexed_volume(entity["geometry_ref"], part_id)
                        reads = current_geometry_reads.get()
                        if reads is not None:
                            reads.volume_cache_hit = self._cached_indexed_volume.cache_info().hits > hits
                    return {**context, **deepcopy(result), "surface_policy": surface_policy}

                return indexed_volume
        else:
            asset = self._store.get_asset(entity["geometry_ref"])

        def query():
            source = None
            if method == "source_mesh" and asset.get("source_blob_ref"):
                with self._lock:
                    source = self._store.surface_bytes(asset)
            return {**context, **measure_asset_volume(asset, source, part_id=part_id, method=method,
                                                      plane_point_m=plane_point_m, plane_normal=plane_normal)}

        return query

    def _prepare_geometry_measure_projection_distance(
            self, *, entity_id, gate_segment_m, threshold_m, part_id=None,
            part_ids=None, triangle_budget=100_000, projection_target="region", branch=_OMITTED, step=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        world = geometry_world(world)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("geometry-measure-projection-distance requires imported source geometry or a native asset")
        if part_ids is not None:
            if (part_id is not None or not isinstance(part_ids, list) or not part_ids
                    or not all(isinstance(name, str) and name.strip() for name in part_ids)
                    or len(set(part_ids)) != len(part_ids)):
                raise WorldError("part_ids must be a nonempty list of distinct IDs used without part_id")
        selected = part_ids if part_ids is not None else [part_id] if part_id is not None else None
        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=selected, include_surface=True)
        translation = list(entity["translation_m"])
        rotation_axes = entity.get("rotation_axes", (1, 2, 3))
        world_version = world["version"]

        def query():
            with self._lock:
                source_bytes = self._store.surface_bytes(asset)
            result = query_asset_projected_distance(
                asset, source_bytes, part_ids if part_ids is not None else part_id, gate_segment_m, threshold_m,
                translation_m=translation, triangle_budget=triangle_budget, rotation_axes=rotation_axes,
                projection_target=projection_target,
            )
            return {"branch": branch, "step": step, "world_version": world_version,
                    "entity_id": entity_id, **result}

        return query

    def _prepare_geometry_measure_section(
            self, *, entity_id, part_id, plane_point_m, plane_normal,
            coordinate_space="world", tolerance_m=1e-9, triangle_budget=100_000,
            branch=_OMITTED, step=_OMITTED, surface_policy="source_mesh"):
        measure, _ = self._section_evaluator(entity_id, part_id, plane_normal, coordinate_space,
                                             tolerance_m, triangle_budget, branch, step, surface_policy)
        return lambda: measure(plane_point_m)

    def _prepare_geometry_find_section(self, *, entity_id, part_id, plane_point_m, plane_normal,
                                       target_area_m2, offset_range_m, area_tolerance_m2=1e-6,
                                       max_iterations=32, coordinate_space="world", tolerance_m=1e-9,
                                       triangle_budget=100_000, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.section_search import find_section

        measure, context = self._section_evaluator(entity_id, part_id, plane_normal, coordinate_space,
                                                   tolerance_m, triangle_budget, branch, step, repeated_planes=True)
        return lambda: {**context, **find_section(measure, plane_point_m, plane_normal, offset_range_m,
                                                  target_area_m2, area_tolerance_m2, max_iterations)}

    def _section_evaluator(self, entity_id, part_id, plane_normal, coordinate_space,
                           tolerance_m, triangle_budget, branch, step, surface_policy="source_mesh",
                           *, repeated_planes=False):
        from functools import cache

        if surface_policy not in ("source_mesh", "indexed_only"):
            raise WorldError("unknown section surface_policy")
        if type(triangle_budget) is not int or not 1 <= triangle_budget <= 1_000_000:
            raise WorldError("triangle_budget must be a positive integer up to 1000000")
        if coordinate_space not in ("asset_local", "world"):
            raise WorldError("coordinate_space must be asset_local or world")
        branch, step, world, _ = self._snapshot(branch, step)
        world = geometry_world(world)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None:
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("geometry-measure-section requires imported source geometry or a native asset")
        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id], include_surface=True)
        native = asset.get("source", {}).get("format") == "angrid_native"
        if surface_policy == "source_mesh" and not native and not asset.get("source_blob_ref"):
            raise WorldError("geometry-measure-section requires a hash-verified source mesh")
        part = next((item for item in asset["parts"] if item["part_id"] == part_id), None)
        if part is None:
            raise WorldError(f"unknown part_id: {part_id}")
        translation = list(entity["translation_m"])
        shift = translation if coordinate_space == "world" else (0, 0, 0)
        axes = entity.get("rotation_axes", IDENTITY) if coordinate_space == "world" else IDENTITY
        world_version = world["version"]
        source_triangle_count = part["triangle_count"]
        closed_mesh = part.get("closed_mesh")
        volume_classifiable = part_volume_status(part) == "solid_for_closed_meshes"
        completeness_basis = "native_analytic_boundary_all_faces" if native else "hash_verified_source_mesh_all_faces"

        context = {"branch": branch, "step": step, "world_version": world_version, "entity_id": entity_id,
                   "part_id": part_id, "asset_ref": asset_ref, "coordinate_space": coordinate_space}

        @cache
        def source_mesh():
            from ...geometry.assets.source_mesh import load_source_part_mesh

            with self._lock:
                source_bytes = self._store.surface_bytes(asset)
            return load_source_part_mesh(source_bytes, asset, part)

        @cache
        def axis_candidates():
            from ...geometry.queries.plane_candidates import prepare_axis_face_ranges

            nonzero_axes = [i for i, coefficient in enumerate(plane_normal) if coefficient]
            if len(nonzero_axes) == 1 and is_lattice_rotation(axes):
                return prepare_axis_face_ranges(source_mesh(), nonzero_axes[0], axes, shift)
            return None

        # If the budget could truncate a plane, retain the octree's candidate order
        # and the corresponding partial evidence.
        batch_source = repeated_planes and surface_policy == "source_mesh" and source_triangle_count <= triangle_budget
        sample_count = 0

        def measure(plane_point_m):
            from ...geometry.queries.plane_candidates import plane_face_candidates

            nonlocal sample_count
            sample_count += 1
            # Only a bracket that needs interior samples pays the preparation cost.
            ranges = axis_candidates() if batch_source and sample_count > 2 else None
            if ranges is None:
                face_ids, stats = plane_face_candidates(
                    asset, part, plane_point_m, plane_normal, tolerance_m=tolerance_m, translation_m=shift,
                    rotation_axes=axes, use_prismatic_profile=surface_policy == "indexed_only",
                    use_section_bvh=surface_policy == "indexed_only" and triangle_budget >= source_triangle_count)
            else:
                face_ids = ranges(plane_point_m, tolerance_m)
                stats = {"search_method": "axis_face_ranges", "section_coverage_basis": "source_triangle_axis_ranges",
                         "visited_nodes": 0, "axis_range_face_tests": source_triangle_count}
            indexed = face_ids is not None
            if surface_policy == "indexed_only":
                if not indexed:
                    raise WorldError("incomplete octree face coverage for indexed section")
                total_candidates = len(face_ids)
                face_ids = face_ids[:triangle_budget]
                triangles = asset.read_surface_faces(part_id, face_ids).tolist()
                # Keep the contour quantization frame stable across sections of this part.
                origin = part["octree"]["origin_m"]
            else:
                mesh = source_mesh()
                if not indexed:
                    face_ids = list(range(source_triangle_count))
                total_candidates = len(face_ids)
                triangles = mesh.vertices[mesh.faces[face_ids]].tolist()
                origin = mesh.vertices[mesh.faces[0, 0]].tolist()
            result = measure_triangle_mesh_section(
                triangles, face_ids, plane_point_m, plane_normal,
                source_complete=len(face_ids) == source_triangle_count,
                section_candidates_complete=indexed and len(face_ids) == total_candidates,
                closed_mesh=closed_mesh, volume_classifiable=volume_classifiable,
                coordinate_space=coordinate_space, tolerance_m=tolerance_m,
                translation_m=shift, rotation_axes=axes, triangle_budget=triangle_budget,
                mesh_origin=origin,
            )
            if surface_policy == "indexed_only":
                result.update(geometry_basis="indexed_surface_triangles", candidate_triangle_count=total_candidates)
                if total_candidates > triangle_budget:
                    result["stop_reason"] = "triangle_budget_reached"
            return {
                **context,
                "translation_m": translation,
                "source_triangle_count": source_triangle_count,
                **({"rotation_axes": entity["rotation_axes"]} if "rotation_axes" in entity else {}),
                "surface_policy": surface_policy,
                "source_completeness_basis": ("persisted_face_index" if surface_policy == "indexed_only"
                                              else completeness_basis),
                "section_coverage_basis": "conservative_octree_plane_slab" if indexed else "all_source_faces",
                **stats,
                **result,
            }

        return measure, context

    def _prepare_geometry_measure_surface_area(self, *, entity_id, part_id,
                                               branch=_OMITTED, step=_OMITTED):
        _, entity, context = self._measurement_target(entity_id, branch, step)
        asset_ref = entity.get("geometry_ref")
        if not asset_ref:
            raise WorldError("geometry-measure-surface-area requires imported source geometry or a native asset")
        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")

        def query():
            # Coalesce concurrent misses while leaving edits and other queries free to run.
            with self._surface_area_lock:
                hits = self._cached_surface_area.cache_info().hits
                result = self._cached_surface_area(asset_ref, part_id)
                reads = current_geometry_reads.get()
                if reads is not None:
                    reads.surface_area_cache_hit = self._cached_surface_area.cache_info().hits > hits
            return {**context, **result}

        return query
