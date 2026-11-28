"""Place shared geometry assets in a scene snapshot."""

from ...core.errors import WorldError
from ...core.rotation import IDENTITY, axis_angle_rotation, is_lattice_rotation, stored_axes
from ...core.validation import finite_number
from ...core.world import validate_world, world_poses
from ...geometry.editing.operations import MAX_BATCH_INSTANCES, WorldVersionConflict, parent_local_pose


def _instance(parent_poses, asset_header, *, entity_id, asset_ref, translation_m, pose_space,
              rotation=None, parent_id=None):
    if not isinstance(entity_id, str) or not entity_id.strip():
        raise WorldError("entity_id must be a non-empty string")
    if not isinstance(asset_ref, str) or not asset_ref:
        raise WorldError("asset_ref must be a non-empty string")
    if (not isinstance(translation_m, list) or len(translation_m) != 3
            or not all(map(finite_number, translation_m))):
        raise WorldError("translation_m must contain three finite coordinates")
    axes = IDENTITY
    if rotation is not None:
        if not isinstance(rotation, dict) or set(rotation) != {"axis", "angle_deg"}:
            raise WorldError("rotation requires axis and angle_deg")
        axes = axis_angle_rotation(rotation["axis"], rotation["angle_deg"])
    translation = list(translation_m)
    if parent_id is not None:
        if not isinstance(parent_id, str) or parent_id not in parent_poses:
            raise WorldError(f"parent_id must identify an existing assembly: {parent_id!r}")
        if pose_space == "world":
            axes, translation = parent_local_pose(axes, translation, parent_poses[parent_id])
    reference, bounds = asset_header(asset_ref)
    entity = {"id": entity_id, "geometry_version": 0, "local_cell": [0, 0, 0],
              "translation_m": translation, "geometry_ref": reference, "local_bounds_m": bounds}
    if parent_id is not None:
        entity["parent_id"] = parent_id
    if axes != IDENTITY:
        entity["rotation_axes"] = stored_axes(axes)
    return entity


class InstanceHandlers:
    def _instantiate_geometry_asset(self, world, selection, *, base_version, asset_ref, entity_id, translation_m):
        instance = {"asset_ref": asset_ref, "entity_id": entity_id, "translation_m": translation_m}
        return self._instantiate_geometry_assets(world, selection, base_version=base_version, instances=[instance])

    def _instantiate_geometry_assets(self, world, selection, *, base_version, instances, pose_space="parent"):
        if type(base_version) is not int or base_version != world["version"]:
            raise WorldVersionConflict("base_version does not match the current version")
        if not isinstance(instances, list) or not 1 <= len(instances) <= MAX_BATCH_INSTANCES:
            raise WorldError(f"instances must contain 1 to {MAX_BATCH_INSTANCES} placements")
        if pose_space not in ("parent", "world"):
            raise WorldError("pose_space must be parent or world")
        headers = {}
        converted = {}

        def asset_header(ref):
            if ref not in headers:
                asset = self._store.get_asset(ref)
                if asset.get("asset_format") == 1 and asset.get("generator", {}).get("name") == "angrid.generators.chair":
                    from ...geometry.assets.native_geometry import chair_to_voxel_asset
                    asset = chair_to_voxel_asset(asset)
                    converted[asset["asset_ref"]] = asset
                if asset.get("kind") != "voxel_octree" or asset.get("asset_format") != 2:
                    raise WorldError("placement requires a v2 voxel_octree asset")
                headers[ref] = asset["asset_ref"], asset["voxel_bounds_m"]
            return headers[ref]

        poses = world_poses(world)
        parents = {e["id"]: poses[e["id"]] for e in world["entities"] if e.get("kind") == "assembly"}
        known = set(poses)
        added = []
        version = max(2, world["format_version"])
        for spec in instances:
            if not isinstance(spec, dict):
                raise WorldError("each instance must be an object")
            entity = _instance(parents, asset_header, pose_space=pose_space, **spec)
            if entity["id"] in known:
                raise WorldError(f"entity ID already exists: {entity['id']}")
            known.add(entity["id"])
            added.append(entity)
            if "rotation_axes" in entity:
                version = max(version, 4 if is_lattice_rotation(entity["rotation_axes"]) else 5)
        updated = {**world, "format_version": version, "version": base_version + 1,
                   "parent_version": base_version, "entities": [*world["entities"], *added]}
        validate_world(updated)
        # A rejected placement must not publish legacy assets converted for earlier rows.
        for reference, asset in converted.items():
            self._store.put_asset(reference, asset)
        ids = [entity["id"] for entity in added]
        return updated, ids, ids
