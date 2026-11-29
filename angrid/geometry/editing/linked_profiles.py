"""Apply a saved profile binding across independently positioned mesh instances."""

from copy import deepcopy

import numpy as np

from ...core.errors import WorldError
from ...core.rotation import IDENTITY, rotation_matrix
from ...core.validation import finite_number
from ...core.world import world_poses
from ..assets.source_mesh import indexed_part_mesh
from .parametric_parts import BINDING_SCHEMA, _basis, _validate, reshape_profile_meshes
from .part_editing import _rebuilt_asset


def _signature(entity, pose):
    return {"asset_ref": entity.get("geometry_ref"), "parent_id": entity.get("parent_id"),
            "rotation": [list(row) for row in rotation_matrix(pose[0])], "position": list(pose[1])}


def _translation_factors(binding, mode):
    """Factor out rigid motion shared by every ring of a profile."""
    factors = {item["part_id"]: item["factor"] for item in binding.get("translations", [])}
    rings = {item["id"]: item for item in binding.get("rings", [])}
    for item in binding.get("extrusions", []):
        roles = [item["outer"], *item.get("holes", [])]
        if not all(role in rings for role in roles):
            raise WorldError("extrusion refers to an unknown profile ring")
        effective = [rings[role] for role in roles]
        if mode == "circle":
            refs = [ring.get("circle_source", ring["id"]) for ring in effective]
            if not all(ref in rings for ref in refs):
                raise WorldError("unknown circle source ring")
            effective = [rings[ref] for ref in refs]
        moves = {ring.get("move_factor", 0) for ring in effective}
        if len(moves) == 1 and all(not ring.get("stretch_factor", 0) for ring in effective):
            factors[item["part_id"]] = moves.pop()
    return factors


def edit_linked_profiles(world, selection, store, lock, *, owner_id, members=None, binding=None,
                         width_m=None, profile_mode=None, triangle_budget=100000, surface_policy="indexed_only",
                         output_tolerance_m=.001):
    """Construct all outputs before publishing one scene step. Inputs use complete indexed faces."""
    entities = {item["id"]: item for item in world["entities"]}
    poses = world_poses(world)
    owner = entities.get(owner_id)
    if owner is None:
        raise WorldError("owner_id must identify an existing bound geometry instance")
    if surface_policy != "indexed_only" or not finite_number(output_tolerance_m) or output_tolerance_m <= 0:
        raise WorldError("linked edits require indexed_only and a positive encoding error tolerance")
    if type(triangle_budget) is not int or not 1 <= triangle_budget <= 1000000:
        raise WorldError("triangle_budget must be an integer from 1 to 1000000")
    first = binding is not None
    if first:
        _validate(binding, BINDING_SCHEMA, "binding")
        binding = deepcopy(binding)
        if not isinstance(members, list) or not 1 <= len(members) <= 4096:
            raise WorldError("provide the member roles and their snapshot asset_refs with the first binding")
        sources = {}
        for member in members:
            if not isinstance(member, dict) or set(member) - {"role", "entity_id", "asset_ref"}:
                raise WorldError("invalid member fields")
            role, name = member.get("role"), member.get("entity_id")
            if not isinstance(role, str) or not role.strip() or role in sources or name not in entities:
                raise WorldError("each role must identify a bound entity exactly once")
            entity = entities[name]
            signature = _signature(entity, poses[name])
            if not signature["asset_ref"] or signature["asset_ref"] != member.get("asset_ref"):
                raise WorldError("member asset_ref must match the selected entity at the current version")
            sources[role] = {"entity_id": name, **signature}
        names = {source["entity_id"] for source in sources.values()}
        if len(names) != len(sources) or owner_id not in names:
            raise WorldError("members must identify distinct instances including the owner")
        for name in names:
            ancestor = entities[name].get("parent_id")
            while ancestor is not None:
                if ancestor in names:
                    raise WorldError("choose non-overlapping member instances for simultaneous edits")
                ancestor = entities[ancestor].get("parent_id")
        previous_width, previous_mode = binding["reference_width_m"], "source"
    else:
        saved = owner.get("linked_profiles")
        if not saved or members is not None:
            raise WorldError("supply binding and members together, then reuse the owner_id")
        binding, sources = saved["binding"], saved["sources"]
        previous_width, previous_mode = saved["width_m"], saved["profile_mode"]
        for name, expected in saved["dependent_states"].items():
            if name not in entities or _signature(entities[name], poses[name]) != expected:
                raise WorldError(f"{name}: bound geometry or world pose changed; rebind at the current snapshot")
    width = previous_width if width_m is None else width_m
    mode = previous_mode if profile_mode is None else profile_mode
    if not finite_number(width) or width <= 0 or mode not in ("source", "circle"):
        raise WorldError("expected a positive width_m and source or circle profile_mode")

    frame = _basis(binding)
    delta = width - binding["reference_width_m"]
    translations = {item["part_id"] for item in binding.get("translations", [])}
    extrusions = {item["part_id"] for item in binding.get("extrusions", [])}
    stretches = set(binding.get("stretches", []))
    ring_sources = {ring["part_id"] for ring in binding.get("rings", [])}
    if translations & (stretches | extrusions) or sources.keys() != translations | stretches | extrusions | ring_sources:
        raise WorldError("member roles must cover precisely the sources and targets of the binding")
    if len(translations) != len(binding.get("translations", [])):
        raise WorldError("duplicate translation target")
    factors = _translation_factors(binding, mode)
    resized = stretches if width != previous_width else set()
    reshaped = {role for role in extrusions if mode != previous_mode or role not in factors and width != previous_width}
    active_extrusions = [entry for entry in binding.get("extrusions", []) if first or entry["part_id"] in reshaped]
    ring_ids = {key for entry in active_extrusions for key in [entry["outer"], *entry.get("holes", [])]}
    # Source-mode validation also checks the circle references on the participating roles.
    ring_by_id = {entry["id"]: entry for entry in binding.get("rings", [])}
    while True:
        refs = {ring_by_id[key]["circle_source"] for key in ring_ids if "circle_source" in ring_by_id[key]}
        if not refs - ring_ids:
            break
        ring_ids.update(refs)
    active_rings = [entry for entry in binding.get("rings", []) if first or entry["id"] in ring_ids]
    active_stretches = binding.get("stretches", []) if first else sorted(resized)
    geometry_binding = {**binding, "translations": [], "stretches": active_stretches,
                        "extrusions": active_extrusions, "rings": active_rings}
    read_roles = (set(active_stretches) | {entry["part_id"] for entry in active_rings}
                  | {entry["part_id"] for entry in active_extrusions})
    indices, part_ids, meshes, parts = {}, {}, {}, {}
    count = 0
    for role in sorted(read_roles):
        source = sources[role]
        index = store.indexed_asset(source["asset_ref"], lock, include_surface=True)
        if len(index["parts"]) != 1:
            raise WorldError(f"{role}: profile reshaping requires a separately bound single-part instance")
        part, = index["parts"]
        count += part["triangle_count"]
        if count > triangle_budget:
            raise WorldError("linked profile input exceeds triangle_budget")
        indices[role], parts[role], part_ids[role] = index, part, part["part_id"]
        mesh = indexed_part_mesh(index, part["part_id"])
        mesh.vertices = mesh.vertices @ np.array(source["rotation"]).T + source["position"]
        meshes[role] = mesh
    if active_extrusions or active_stretches:
        reshape_profile_meshes(meshes, parts, geometry_binding, width, mode)

    updated, staged, rebuilt, moved = dict(entities), [], [], []
    for role, source in sources.items():
        name = source["entity_id"]
        entity = dict(entities[name])
        amount = factors.get(role, 0) * delta
        displacement = frame[0] * amount
        if role in factors or role in extrusions:
            parent = entity.get("parent_id")
            parent_axes, parent_pos = poses.get(parent, (IDENTITY, (0, 0, 0)))
            desired = np.array(source["position"]) + displacement
            if not np.array_equal(desired, poses[name][1]):
                entity["translation_m"] = ((desired - parent_pos) @ rotation_matrix(parent_axes)).tolist()
                moved.append(name)
        if role in resized or role in reshaped:
            mesh = meshes[role]
            mesh.vertices = (mesh.vertices - source["position"] - displacement) @ np.asarray(source["rotation"])
            faces = {}
            part_id = part_ids[role]
            (asset, blob, errors), _ = _rebuilt_asset(part_id, mesh, indices[role]["voxel_size_m"],
                                                     mesh.bounds.mean(axis=0), surface_faces=faces)
            if errors[part_id] > output_tolerance_m:
                raise WorldError(f"{name}: encoded surface exceeds output tolerance")
            if asset["asset_ref"] != entity["geometry_ref"]:
                staged.append((asset, blob, faces))
                entity.update(geometry_ref=asset["asset_ref"], local_bounds_m=asset["voxel_bounds_m"],
                              geometry_version=entity["geometry_version"] + 1)
                rebuilt.append(name)
        updated[name] = entity
    result = {**world, "version": world["version"] + 1, "parent_version": world["version"],
              "entities": list(updated.values())}
    after_poses = world_poses(result)
    dependent = {s["entity_id"]: _signature(updated[s["entity_id"]], after_poses[s["entity_id"]])
                 for s in sources.values()}
    updated[owner_id]["linked_profiles"] = {"binding": binding, "sources": sources, "dependent_states": dependent,
                                            "width_m": width, "profile_mode": mode}
    store.put_geometry_group(staged)
    touched = sorted(set(rebuilt + moved + [owner_id]))
    return result, selection, touched, {"owner_id": owner_id, "width_m": width, "profile_mode": mode,
                                         "rebuilt_entities": rebuilt, "translated_entities": moved,
                                         "indexed_input_faces": count, "surface_policy": "indexed_only"}
