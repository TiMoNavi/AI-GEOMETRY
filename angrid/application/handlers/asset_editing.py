"""Asset editing handlers that stage geometry changes for Session transactions."""

from ...core.errors import WorldError
from ...core.rotation import rotate_vector
from ...core.world import validate_world, world_poses
from ...geometry.editing.operations import WorldVersionConflict


class AssetEditingHandlers:
    def _editable_part_asset(self, world, entity_id, *, indexed=False):
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify an entity with geometry parts")
        if indexed:
            return entity, self._store.indexed_asset(entity["geometry_ref"], self._lock, include_surface=True)
        return entity, self._store.get_asset(entity["geometry_ref"])

    def _refine_region(self, world, selection, *, base_version, entity_id, part_id, region_m,
                       target_cell_size_m, max_child_tests=128, max_triangle_tests=100000, asset_ref=None):
        from ...geometry.editing.refinement import refine_region
        from ...geometry.assets.source_mesh import load_source_part_meshes

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, asset = self._editable_part_asset(world, entity_id)
        if asset_ref is not None and asset_ref != entity["geometry_ref"]:
            raise WorldError("asset_ref must match the asset selected for refinement")
        source = b"" if asset["source"].get("format") == "angrid_native" else self._store.surface_bytes(asset)
        selected = next((part for part in asset["parts"] if part["part_id"] == part_id), None)
        if selected is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        # Changing leaf coverage retains the normalized face order and positions.
        # Reuse the decoded scene, reading other parts only if a new asset is published.
        ordered = [selected, *(part for part in asset["parts"] if part is not selected)]
        meshes = load_source_part_meshes(source, asset, ordered)
        selected_mesh = next(meshes)
        updated_asset, report = refine_region(asset, source, part_id, region_m, source_mesh=selected_mesh,
                                              target_cell_size_m=target_cell_size_m, max_child_tests=max_child_tests,
                                              max_triangle_tests=max_triangle_tests)
        if updated_asset["asset_ref"] == asset["asset_ref"]:
            return world, selection, [entity_id], report
        revised = {**entity, "geometry_version": entity["geometry_version"] + 1,
                   "geometry_ref": updated_asset["asset_ref"], "local_bounds_m": updated_asset["voxel_bounds_m"]}
        updated = {**world, "version": base_version + 1, "parent_version": base_version,
                   "entities": [revised if e["id"] == entity_id else e for e in world["entities"]]}
        validate_world(updated)
        faces = {part_id: selected_mesh.triangles}
        faces.update((part["part_id"], mesh.triangles) for part, mesh in zip(ordered[1:], meshes, strict=True))
        self._store.put_asset(updated_asset["asset_ref"], updated_asset, surface_faces=faces)
        return updated, selection, [entity_id], report

    def _offset_planar_patch(self, world, selection, *, base_version, entity_id, part_id, asset_ref,
                             seed_face_id, offset_m, surface_policy="source_mesh", **options):
        from ...geometry.editing.planar_patch import offset_planar_patch

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        if surface_policy not in ("indexed_only", "source_mesh"):
            raise WorldError("surface_policy must be indexed_only or source_mesh")
        entity, asset = self._editable_part_asset(world, entity_id, indexed=surface_policy == "indexed_only")
        if asset_ref != asset["asset_ref"]:
            raise WorldError("asset_ref must match the source asset used to select seed_face_id")
        source = None if surface_policy == "indexed_only" else self._store.surface_bytes(asset)
        output_faces = {}
        after, blob, receipt = offset_planar_patch(asset, source, part_id, seed_face_id, offset_m,
                                                   output_faces=output_faces, **options)
        revised = {**entity, "geometry_ref": after["asset_ref"], "local_bounds_m": after["voxel_bounds_m"],
                   "geometry_version": entity["geometry_version"] + 1}
        updated = {**world, "version": base_version + 1, "parent_version": base_version,
                   "entities": [revised if e["id"] == entity_id else e for e in world["entities"]]}
        validate_world(updated)
        self._store.put_geometry_blob(after["source_blob_ref"], blob)
        self._store.put_asset(after["asset_ref"], after, surface_faces=output_faces)
        return updated, selection, [entity_id], {**receipt, "entity_id": entity_id, "surface_policy": surface_policy}

    def _edit_linked_profiles(self, world, selection, *, base_version, **options):
        from ...geometry.editing.linked_profiles import edit_linked_profiles

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        return edit_linked_profiles(world, selection, self._store, self._lock, **options)

    def _edit_parametric_parts(self, world, selection, *, base_version, entity_id, binding=None,
                               width_m=None, profile_mode=None):
        from ...geometry.editing.parametric_parts import build_parametric_parts

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, current = self._editable_part_asset(world, entity_id)
        record = current.get("parametric_parts")
        if binding is not None:
            base = current
            default_width = binding.get("reference_width_m") if isinstance(binding, dict) else None
            default_mode = "source"
        elif record:
            base = self._store.get_asset(record["base_asset_ref"])
            if (record["output_source_sha256"] != current["source"].get("sha256") or
                    {p["part_id"] for p in base["parts"]} != {p["part_id"] for p in current["parts"]}):
                raise WorldError("source parts have changed; bind against the current geometry")
            binding, default_width, default_mode = record["binding"], record["width_m"], record["profile_mode"]
        else:
            raise WorldError("the first parametric edit requires a binding")
        width_m = default_width if width_m is None else width_m
        profile_mode = default_mode if profile_mode is None else profile_mode
        after, blob, receipt = build_parametric_parts(base, self._store.surface_bytes(base),
                                                      binding, width_m, profile_mode)
        revised = {**entity, "geometry_ref": after["asset_ref"], "local_bounds_m": after["voxel_bounds_m"],
                   "geometry_version": entity["geometry_version"] + 1}
        updated = {**world, "version": base_version + 1, "parent_version": base_version,
                   "entities": [revised if e["id"] == entity_id else e for e in world["entities"]]}
        validate_world(updated)
        self._store.put_geometry_blob(after["source_blob_ref"], blob)
        self._store.put_asset(after["asset_ref"], after)
        return updated, selection, [entity_id], {**receipt, "before_ref": current["asset_ref"], "entity_id": entity_id}

    def _extract_part(self, world, selection, *, base_version, entity_id, part_id, new_entity_id):
        return self._change_parts(world, base_version, entity_id, part_id, new_entity_id, None)

    def _preview_split_components(self, *, asset_ref, part_id):
        from ...geometry.editing.component_split import preview_split_components

        asset = self._store.get_asset(asset_ref)
        source = self._store.surface_bytes(asset)
        return lambda: preview_split_components(asset, source, part_id)

    def _split_components(self, world, selection, *, base_version, entity_id, part_id, asset_ref):
        from ...geometry.editing.component_split import split_components

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, asset = self._editable_part_asset(world, entity_id)
        if asset_ref != entity["geometry_ref"]:
            raise WorldError("asset_ref must match the source asset selected for splitting")
        pieces, remainder = split_components(asset, self._store.surface_bytes(asset), part_id)
        assembly = {k: v for k, v in entity.items() if k not in ("geometry_ref", "local_bounds_m")}
        assembly.update(kind="assembly", geometry_version=entity["geometry_version"] + 1)
        entities = [assembly if e["id"] == entity_id else e for e in world["entities"]]
        used = {e["id"] for e in entities}

        def add_child(label, manifest):
            base = f"{entity_id}-{label}"
            name = base
            suffix = 2
            while name in used:
                name = f"{base}-{suffix}"
                suffix += 1
            used.add(name)
            entities.append({"id": name, "parent_id": entity_id, "translation_m": [0, 0, 0],
                             "local_cell": [0, 0, 0], "geometry_version": 0, "geometry_ref": manifest["asset_ref"],
                             "local_bounds_m": manifest["voxel_bounds_m"]})
            return name

        components = [{**summary, "entity_id": add_child(f"component-{i}", manifest)}
                      for i, (summary, manifest, _) in enumerate(pieces, start=1)]
        original_grid = next(part["octree"] for part in asset["parts"] if part["part_id"] == part_id)
        details = {"operation": "split_components", "entity_id": entity_id, "part_id": part_id,
                   "before_ref": asset_ref, "coordinate_space": "asset_local", "components": components,
                   "connectivity": "shared_source_edge", "closed_body_grouping": "even_odd_shell_nesting",
                   "voxel_basis": "revoxelized_at_source_import_pitch",
                   "prior_finest_cell_size_m": original_grid.get("finest_cell_size_m", original_grid["cell_size_m"]),
                   "voxel_size_m": asset["voxel_size_m"]}
        hits = [entity_id, *(part["entity_id"] for part in components)]
        if remainder:
            remainder_id = add_child("remaining", remainder)
            details.update(remaining_entity_id=remainder_id, remaining_ref=remainder["asset_ref"])
            hits.append(remainder_id)
        updated = {**world, "format_version": max(3, world["format_version"]), "entities": entities,
                   "parent_version": base_version, "version": base_version + 1}
        validate_world(updated)
        entries = [(manifest, {part_id: triangles}) for _, manifest, triangles in pieces]
        if remainder:
            entries.append((remainder, None))
        self._store.put_asset_group(entries)
        return updated, [entity_id], hits, details

    def _split_part(self, world, selection, *, base_version, entity_id, part_id, positive_entity_id=None,
                    plane_point_m, plane_normal, keep_side="both", surface_policy="source_mesh", triangle_budget=None):
        if keep_side not in ("both", "positive", "negative"):
            raise WorldError("keep_side must be both, positive, or negative")
        if keep_side != "both" and positive_entity_id is not None:
            raise WorldError("positive_entity_id is only used when keeping both sides")
        if surface_policy not in ("source_mesh", "indexed_only"):
            raise WorldError("surface_policy must be source_mesh or indexed_only")
        if triangle_budget is not None and (type(triangle_budget) is not int or not 1 <= triangle_budget <= 1_000_000):
            raise WorldError("triangle_budget must be an integer from 1 to 1000000")
        return self._change_parts(world, base_version, entity_id, part_id, positive_entity_id,
                                  (plane_point_m, plane_normal), keep_side, surface_policy, triangle_budget)

    def _detach_surface_region(self, world, selection, *, base_version, entity_id, part_id,
                               asset_ref, new_entity_id, face_ids, interface_triangles=None):
        from ...geometry.editing.region_detachment import detach_region

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, asset = self._editable_part_asset(world, entity_id)
        if asset["asset_ref"] != asset_ref:
            raise WorldError("asset_ref must match the source asset used to select the region")
        self._check_new_entity_id(world, new_entity_id)
        pieces = detach_region(asset, self._store.surface_bytes(asset), part_id, face_ids,
                               interface_triangles=interface_triangles)
        return self._store_part_edit(world, entity, asset, part_id, new_entity_id, pieces)

    @staticmethod
    def _check_new_entity_id(world, new_id):
        if not isinstance(new_id, str) or not new_id.strip() or any(e["id"] == new_id for e in world["entities"]):
            raise WorldError("the new entity requires an unused, non-empty ID")

    def _change_parts(self, world, base_version, entity_id, part_id, new_id, plane, keep_side="both",
                      surface_policy="source_mesh", triangle_budget=None):
        from ...geometry.editing.part_editing import edit_part

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        if keep_side == "both":
            self._check_new_entity_id(world, new_id)
        entity = next((e for e in world["entities"] if e["id"] == entity_id), None)
        if not entity or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify an entity with geometry parts")
        ref = entity["geometry_ref"]
        if surface_policy == "indexed_only":
            indexed = self._store.indexed_asset(ref, self._lock, include_surface=True)
            count = sum(p["triangle_count"] for p in indexed["parts"])
            budget = 100000 if triangle_budget is None else triangle_budget
            if count > budget:
                raise WorldError(f"retaining the cut part and siblings requires {count} indexed faces; triangle_budget={budget}")
            # Single parts need only the immutable header and the candidate branches.
            # A multi-part remainder also keeps the siblings' stored trees verbatim.
            asset = indexed if len(indexed["parts"]) == 1 else self._store.get_asset(ref)
            indexes = {}
            pieces = edit_part(asset, None, part_id, plane, keep_side, indexed_asset=indexed, output_indexes=indexes)
            if pieces[2]:
                remainder = pieces[2][0]
                indexes[remainder["asset_ref"]] = {p["part_id"]: indexed.read_surface_faces(p["part_id"])
                                                   for p in remainder["parts"]}
            pieces[3].update(surface_policy=surface_policy, indexed_input_faces=count, triangle_budget=budget)
            return self._store_part_edit(world, entity, asset, part_id, new_id, pieces, indexes)
        asset = self._store.get_asset(ref)
        if triangle_budget is not None and sum(p["triangle_count"] for p in asset["parts"]) > triangle_budget:
            raise WorldError("part edit exceeds triangle_budget")
        pieces = edit_part(asset, self._store.surface_bytes(asset), part_id, plane, keep_side)
        return self._store_part_edit(world, entity, asset, part_id, new_id, pieces)

    def _store_part_edit(self, world, entity, asset, part_id, new_id, pieces, indexes=None):
        retained, separated, untouched, details = pieces
        entity_id, base_version = entity["id"], world["version"]
        additions = []
        if separated:
            new = {**entity, "id": new_id, "geometry_version": 0, "geometry_ref": separated[0]["asset_ref"],
                   "local_bounds_m": separated[0]["voxel_bounds_m"]}
            additions.append(new)
            details.update(separated_ref=new["geometry_ref"], new_entity_id=new_id)
        original = {**entity, "geometry_version": entity["geometry_version"] + 1}
        version = world["format_version"]
        if retained:
            original.update(geometry_ref=retained[0]["asset_ref"], local_bounds_m=retained[0]["voxel_bounds_m"])
        else:
            original.pop("geometry_ref")
            original.pop("local_bounds_m")
            original["kind"] = "assembly"
            new.update(parent_id=entity_id, translation_m=[0, 0, 0])
            new.pop("rotation_axes", None)  # the former instance is now the child's oriented parent
            version = max(3, version)
        if untouched:
            used = {e["id"] for e in world["entities"]} | {new_id}
            remainder_id = f"{entity_id}-remaining"
            suffix = 2
            while remainder_id in used:
                remainder_id = f"{entity_id}-remaining-{suffix}"
                suffix += 1
            additions.append({**entity, "id": remainder_id, "geometry_version": 0,
                              "geometry_ref": untouched[0]["asset_ref"], "local_bounds_m": untouched[0]["voxel_bounds_m"]})
            details.update(remaining_entity_id=remainder_id, remaining_ref=untouched[0]["asset_ref"])
        entities = [original if e["id"] == entity_id else e for e in world["entities"]]
        updated = {**world, "format_version": version, "version": base_version + 1,
                   "parent_version": base_version, "entities": [*entities, *additions]}
        validate_world(updated)
        for built in (retained, separated, untouched):
            if built is not None:
                manifest, blob, errors = built
                if blob is not None:
                    self._store.put_geometry_blob(manifest["source_blob_ref"], blob)
                faces = None if indexes is None else indexes[manifest["asset_ref"]]
                self._store.put_asset(manifest["asset_ref"], manifest, surface_faces=faces)
        details.update(before_ref=asset["asset_ref"], retained_ref=original.get("geometry_ref"),
                       entity_id=entity_id, part_id=part_id, coordinate_space="asset_local")
        contours = details.pop("seam_contours_m", None)
        if contours is not None:
            axes, shift = world_poses(world)[entity_id]
            details["seam_contours_world_m"] = [
                [[a + b for a, b in zip(shift, rotate_vector(axes, point))] for point in ring] for ring in contours]
        return updated, [new_id if separated else entity_id], [entity_id, *(item["id"] for item in additions)], details
