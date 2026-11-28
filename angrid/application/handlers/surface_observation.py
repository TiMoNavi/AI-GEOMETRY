"""Inspect indexed cells and source-surface evidence for a session snapshot."""

from ...core.errors import WorldError
from ...core.world import world_poses
from ..sentinels import _OMITTED


class SurfaceObservationHandlers:
    def _observe_cells(self, *, entity_id, part_id, branch=_OMITTED, step=_OMITTED, **options):
        from ...geometry.queries.recursive_observation import observe_cells

        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify a geometry instance")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock, part_ids=[part_id])
        axes, translation = world_poses(world)[entity_id]

        def query():
            result = observe_cells(asset, part_id, **options)
            return {**result, "branch": branch, "step": step, "entity_id": entity_id,
                    "world_version": world["version"], "geometry_version": entity["geometry_version"],
                    "part_bounds_m": asset["parts"][0]["bounds_m"], "translation_m": list(translation),
                    "rotation_axes": list(axes)}

        return query

    def _inspect_cell_surface(self, *, entity_id, part_id, depth, morton, branch=_OMITTED, step=_OMITTED,
                              offset=0, limit=64, surface_policy="source_mesh"):
        from ...geometry.queries.leaf_surface import read_leaf_surface_patches

        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None or not entity.get("geometry_ref"):
            raise WorldError("entity_id must identify an entity with geometry parts")
        if not isinstance(part_id, str) or not part_id:
            raise WorldError("part_id must be a non-empty string")
        asset = self._store.indexed_asset(entity["geometry_ref"], self._lock,
                                          part_ids=[part_id], include_surface=True)
        if surface_policy not in ("source_mesh", "indexed_only"):
            raise WorldError("unknown leaf surface_policy")
        source = self._store.surface_bytes(asset) if surface_policy == "source_mesh" else None
        axes, shift = world_poses(world)[entity_id]
        return lambda: {"branch": branch, "step": step, "entity_id": entity_id,
                        "geometry_version": entity["geometry_version"], "world_version": world["version"],
                        "translation_m": list(shift), "rotation_axes": list(axes), "asset_ref": asset["asset_ref"],
                        **read_leaf_surface_patches(asset, source, part_id, depth, morton,
                                                    offset=offset, limit=limit, surface_policy=surface_policy)}

    def _measure_plane_angle(self, *, surface_a, surface_b, branch=_OMITTED, step=_OMITTED):
        from ...geometry.queries.leaf_surface import leaf_plane_witness, smaller_plane_angle_deg

        branch, step, world, _ = self._snapshot(branch, step)
        poses = world_poses(world)
        inputs = []
        for address in (surface_a, surface_b):
            if not isinstance(address, dict) or set(address) != {"entity_id", "part_id", "depth", "morton", "face_id"}:
                raise WorldError("a surface requires entity_id, part_id, depth, morton and face_id")
            if type(address["face_id"]) is not int or address["face_id"] < 0:
                raise WorldError("face_id must be a non-negative integer")
            entity = next((item for item in world["entities"] if item["id"] == address["entity_id"]), None)
            if not entity or not entity.get("geometry_ref") or not isinstance(address["part_id"], str):
                raise WorldError("a surface must identify a geometry instance and part")
            asset = self._store.indexed_asset(entity["geometry_ref"], self._lock,
                                              part_ids=[address["part_id"]], include_surface=True)
            inputs.append((asset, self._store.surface_bytes(asset), address, *poses[entity["id"]]))

        def query():
            a, b = [leaf_plane_witness(*arguments) for arguments in inputs]
            return {"branch": branch, "step": step, "world_version": world["version"],
                    "angle_deg": smaller_plane_angle_deg(a["normal_world"], b["normal_world"]),
                    "geometry_basis": "two_positive_area_clipped_leaf_patches",
                    "surface_a": a, "surface_b": b}

        return query

    def _inspect_surface_region(self, *, asset_ref, part_id, face_ids):
        from ...geometry.assets.source_mesh import load_source_part_mesh
        from ...geometry.queries.surface_region_boundary import inspect_surface_region_boundary

        asset = self._store.indexed_asset(asset_ref, self._lock, part_ids=[part_id], include_surface=True)
        part = next((item for item in asset["parts"] if item["part_id"] == part_id), None)
        if part is None:
            raise WorldError(f"unknown geometry part_id: {part_id}")
        source = self._store.surface_bytes(asset)

        def query():
            mesh = load_source_part_mesh(source, asset, part)
            return {"asset_ref": asset_ref, "part_id": part_id, "coordinate_space": "asset_local",
                    **inspect_surface_region_boundary(mesh, face_ids)}

        return query
