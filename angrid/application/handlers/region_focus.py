"""Resolve geometric regions and persist a session's shared region focus."""

from ...core.errors import WorldError
from ...core.validation import finite_number
from ...core.world import cube_local_bounds_m, placed_bounds, world_poses
from ..sentinels import _OMITTED


class RegionFocusHandlers:
    def _resolve_region(self, entity_id, *, branch=_OMITTED, step=_OMITTED,
                        part_id=_OMITTED, depth=_OMITTED, morton=_OMITTED):
        branch, step, world, _ = self._snapshot(branch, step)
        entity = next((item for item in world["entities"] if item["id"] == entity_id), None)
        if entity is None or entity.get("kind") == "assembly":
            raise WorldError(f"unknown entity_id in {branch} step {step}: {entity_id}")
        axes, shift = world_poses(world)[entity_id]
        asset_ref = entity.get("geometry_ref")
        node, children, parts = None, [], []
        if part_id is _OMITTED:
            if depth is not _OMITTED or morton is not _OMITTED:
                raise WorldError("a node address requires part_id")
            if asset_ref:
                parts = self._store.region_parts(asset_ref)
                bounds = entity["local_bounds_m"]
            else:
                bounds = cube_local_bounds_m(world, entity)
        else:
            if not asset_ref:
                raise WorldError("this cube has no octree parts")
            address = self._store.read_octree_node(asset_ref, part_id, 0 if depth is _OMITTED else depth,
                                                   0 if morton is _OMITTED else morton,
                                                   include_surface=False)
            node, children = address["node"], address["children"]
            parts = self._store.region_parts(asset_ref, part_id)
            lower = node["origin_m"]
            bounds = {"min": lower, "max": [value + node["size_m"] for value in lower]}
        world_bounds = placed_bounds(bounds, axes, shift)
        if not all(finite_number(value) for corner in world_bounds.values() for value in corner):
            raise WorldError("region exceeds finite world coordinates")
        return {"kind": "node" if node else "entity", "branch": branch, "step": step,
                "entity_id": entity_id, "world_version": world["version"], "geometry_version": entity["geometry_version"],
                "asset_ref": asset_ref, "part_id": None if part_id is _OMITTED else part_id,
                "depth": node["depth"] if node else None, "morton": node["morton"] if node else None,
                "local_bounds_m": bounds, "world_bounds_m": world_bounds,
                "parts": parts, "node": node, "children": children}

    def _read_region_focus(self, *, branch=_OMITTED, step=_OMITTED):
        position = self._snapshot_position(branch, step)
        focus = self._store.region_focus()
        focus_position = (focus["branch"], focus["step"]) if focus else None
        return {"focus": focus, "is_current": focus_position == (self.branch, self.head),
                "matches_snapshot": focus_position == position}

    def _set_region_focus(self, *, branch, step, clear=False, entity_id=_OMITTED,
                          part_id=_OMITTED, depth=_OMITTED, morton=_OMITTED):
        if type(clear) is not bool:
            raise WorldError("clear must be a boolean")
        if clear:
            self._snapshot_position(branch, step)
            if any(value is not _OMITTED for value in (entity_id, part_id, depth, morton)):
                raise WorldError("clear cannot be combined with a region address")
            target = None
        else:
            if not isinstance(entity_id, str) or not entity_id.strip():
                raise WorldError("set_region_focus requires an entity_id or clear=true")
            target = self._resolve_region(entity_id, branch=branch, step=step, part_id=part_id,
                                          depth=depth, morton=morton)
        if self._store.region_focus() != target:
            self._store.set_region_focus(target)
            self.revision += 1
        return self._read_region_focus(branch=branch, step=step)
