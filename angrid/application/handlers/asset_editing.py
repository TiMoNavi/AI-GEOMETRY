"""Asset editing handlers that stage geometry changes for Session transactions."""

from ...core.errors import WorldError
from ...core.world import validate_world
from ...geometry.editing.operations import WorldVersionConflict


class AssetEditingHandlers:
    def _editable_part_asset(self, world, entity_id):
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify an entity with geometry parts")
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
                             seed_face_id, offset_m, **options):
        from ...geometry.editing.planar_patch import offset_planar_patch

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        entity, asset = self._editable_part_asset(world, entity_id)
        if asset_ref != asset["asset_ref"]:
            raise WorldError("asset_ref must match the source asset used to select seed_face_id")
        after, blob, receipt = offset_planar_patch(asset, self._store.surface_bytes(asset), part_id,
                                                   seed_face_id, offset_m, **options)
        revised = {**entity, "geometry_ref": after["asset_ref"], "local_bounds_m": after["voxel_bounds_m"],
                   "geometry_version": entity["geometry_version"] + 1}
        updated = {**world, "version": base_version + 1, "parent_version": base_version,
                   "entities": [revised if e["id"] == entity_id else e for e in world["entities"]]}
        validate_world(updated)
        self._store.put_geometry_blob(after["source_blob_ref"], blob)
        self._store.put_asset(after["asset_ref"], after)
        return updated, selection, [entity_id], {**receipt, "entity_id": entity_id}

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

    def _split_part(self, world, selection, *, base_version, entity_id, part_id, positive_entity_id=None,
                    plane_point_m, plane_normal, keep_side="both"):
        if keep_side not in ("both", "positive", "negative"):
            raise WorldError("keep_side must be both, positive, or negative")
        if keep_side != "both" and positive_entity_id is not None:
            raise WorldError("positive_entity_id is only used when keeping both sides")
        return self._change_parts(world, base_version, entity_id, part_id, positive_entity_id,
                                  (plane_point_m, plane_normal), keep_side)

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

    def _change_parts(self, world, base_version, entity_id, part_id, new_id, plane, keep_side="both"):
        from ...geometry.editing.part_editing import edit_part

        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        if keep_side == "both":
            self._check_new_entity_id(world, new_id)
        entity, asset = self._editable_part_asset(world, entity_id)
        pieces = edit_part(asset, self._store.surface_bytes(asset), part_id, plane, keep_side)
        return self._store_part_edit(world, entity, asset, part_id, new_id, pieces)

    def _store_part_edit(self, world, entity, asset, part_id, new_id, pieces):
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
                self._store.put_asset(manifest["asset_ref"], manifest)
        details.update(before_ref=asset["asset_ref"], retained_ref=original.get("geometry_ref"),
                       entity_id=entity_id, part_id=part_id, coordinate_space="asset_local")
        return updated, [new_id if separated else entity_id], [entity_id, *(item["id"] for item in additions)], details
