"""Lossless storage of octree blocks whose rows repeat along two axes."""

from ...core.errors import WorldError
from .voxel_assets import MAX_OCTREE_DEPTH, MAX_TOTAL_VOXELS, MAX_TRIANGLES, MAX_SURFACE_REFS_PER_ASSET


# On each side of a plane through a cube centre, four octants have the
# same coordinate along the normal axis. They can share a subtree only
# if their full logical structure, including every candidate face ID, agrees.
_HALVES = tuple((tuple(i for i in range(8) if not i & (1 << axis)),
                 tuple(i for i in range(8) if i & (1 << axis))) for axis in range(3))
_HALF_MASKS = tuple(tuple(sum(1 << i for i in half) for half in halves) for halves in _HALVES)
_MISSING = (None, None, None)  # An implicit default child, distinct from an explicit empty leaf.
_IRREGULAR = object()


def _branch_profile(children, axis):
    result = []
    for half in _HALVES[axis]:
        first = children[half[0]][axis]
        if first is _IRREGULAR or any(children[i][axis] != first for i in half[1:]):
            return _IRREGULAR
        result.append(first)
    return result


def encode_tree(tree):
    """Return a compact internal encoding, preserving the canonical public v2 node sequence."""
    nodes = tree["nodes"]
    if len(nodes) < 5 or "planar_blocks" in tree:
        return tree
    profiles = {}
    candidates = {}
    next_key = None
    for node in reversed(nodes):
        depth, morton = key = node["depth"], node["morton"]
        if next_key is not None and key >= next_key:
            # The original sequence itself participates in the asset digest.
            return tree
        next_key = key
        if "state" in node:
            if node.keys() - {"depth", "morton", "state", "surface_refs"}:
                profiles[key] = (_IRREGULAR,) * 3
                continue
            leaf = {k: v for k, v in node.items() if k not in ("depth", "morton")}
            profiles[key] = (leaf, leaf, leaf)
            continue
        children = [profiles.pop((depth + 1, morton * 8 + i), _MISSING) for i in range(8)]
        if len(node) != 3 or node["child_mask"].bit_count() < 4:
            profiles[key] = (_IRREGULAR,) * 3
            continue
        profile = tuple(_branch_profile(children, axis) for axis in range(3))
        profiles[key] = profile
        for axis, layers in enumerate(profile):
            if layers is not _IRREGULAR:
                candidates[key] = (axis, layers)
                break
    if not candidates:
        return tree

    kept, blocks, covered = [], [], set()
    for node in nodes:
        depth, morton = key = node["depth"], node["morton"]
        if (depth - 1, morton >> 3) in covered:
            covered.add(key)
            continue
        kept.append(node)
        if key in candidates:
            axis, profile = candidates[key]
            blocks.append({"depth": depth, "morton": morton, "axis": axis, "profile": profile})
            covered.add(key)
    return {**tree, "nodes": kept, "planar_blocks": blocks}


def _node(profile, axis, depth, morton, include_surface):
    if profile is None:
        return None
    if isinstance(profile, list):
        lower, upper = _HALF_MASKS[axis]
        mask = (lower if profile[0] is not None else 0) | (upper if profile[1] is not None else 0)
        return {"depth": depth, "morton": morton, "child_mask": mask}
    node = {"depth": depth, "morton": morton, **profile}
    if include_surface and "surface_refs" in node:
        node["surface_refs"] = list(node["surface_refs"])
    elif not include_surface:
        node.pop("surface_refs", None)
    return node


def block_node(block, depth, morton, *, include_surface=True):
    """Read one logical address inside a block without expanding its siblings."""
    levels = depth - block["depth"]
    if levels < 0 or morton >> (3 * levels) != block["morton"]:
        return None
    profile, axis = block["profile"], block["axis"]
    for level in range(levels - 1, -1, -1):
        if not isinstance(profile, list):
            return None
        profile = profile[(morton >> (3 * level + axis)) & 1]
    return _node(profile, axis, depth, morton, include_surface)


def _profile_cost(profile, levels):
    """Count logical nodes and face references without allocating any repeated subtree."""
    if profile is None:
        return 0, 0
    if isinstance(profile, list):
        if levels <= 0 or len(profile) != 2 or profile == [None, None]:
            raise WorldError("invalid layer in a compressed planar block")
        left, right = (_profile_cost(child, levels - 1) for child in profile)
        return 1 + 4 * (left[0] + right[0]), 4 * (left[1] + right[1])
    if (not isinstance(profile, dict) or profile.keys() - {"state", "surface_refs"}
            or profile.get("state") not in ("empty", "unknown", "solid", "boundary")):
        raise WorldError("invalid leaf in a compressed planar block")
    if "surface_refs" not in profile:
        return 1, 0
    refs = profile["surface_refs"]
    if (profile["state"] != "boundary" or not isinstance(refs, list) or not 0 < len(refs) <= MAX_TRIANGLES
            or any(type(ref) is not int or not 0 <= ref < MAX_TRIANGLES for ref in refs)
            or refs != sorted(set(refs))):
        raise WorldError("invalid face references in a compressed planar block")
    return 1, len(refs)


def _validate_blocks(tree):
    blocks, nodes, max_depth = tree["planar_blocks"], tree.get("nodes"), tree.get("max_depth")
    node_limit = MAX_TOTAL_VOXELS * (MAX_OCTREE_DEPTH + 1)
    if (type(max_depth) is not int or not 0 <= max_depth <= MAX_OCTREE_DEPTH
            or not isinstance(nodes, list) or not 0 < len(nodes) <= node_limit
            or not isinstance(blocks, list) or not 0 < len(blocks) <= len(nodes)):
        raise WorldError("invalid compressed planar block table")
    physical = {}
    logical_nodes, face_refs = len(nodes), 0
    for node in nodes:
        if not isinstance(node, dict):
            raise WorldError("invalid stored octree node")
        depth, morton = node.get("depth"), node.get("morton")
        if (type(depth) is not int or not 0 <= depth <= max_depth
                or type(morton) is not int or not 0 <= morton < 1 << (3 * depth)
                or (depth, morton) in physical):
            raise WorldError("invalid stored octree address")
        physical[depth, morton] = node
        if "surface_refs" in node:
            if not isinstance(node["surface_refs"], list):
                raise WorldError("invalid stored face references")
            face_refs += len(node["surface_refs"])

    roots = set()
    for block in blocks:
        if not isinstance(block, dict) or set(block) != {"depth", "morton", "axis", "profile"}:
            raise WorldError("invalid compressed planar block")
        depth, morton, axis, profile = block["depth"], block["morton"], block["axis"], block["profile"]
        if (type(depth) is not int or not 0 <= depth < max_depth or type(morton) is not int
                or type(axis) is not int or not 0 <= axis < 3 or not isinstance(profile, list)
                or (depth, morton) not in physical or (depth, morton) in roots):
            raise WorldError("invalid compressed planar block root")
        count, refs = _profile_cost(profile, max_depth - depth)
        logical_nodes += count - 1
        face_refs += refs
        if logical_nodes > node_limit or face_refs > MAX_SURFACE_REFS_PER_ASSET:
            raise WorldError("compressed planar block expansion exceeds the octree budget")
        if _node(profile, axis, depth, morton, False) != physical[depth, morton]:
            raise WorldError("compressed planar block differs from its stored root")
        roots.add((depth, morton))
    for depth, morton in physical:
        parent = depth - 1, morton >> 3
        if depth and (parent not in physical or parent in roots):
            raise WorldError("compressed planar blocks overlap or have detached nodes")


def expand_tree(tree):
    """Reconstruct the canonical node array for legacy consumers, edits and public exports."""
    if "planar_blocks" not in tree:
        return tree
    _validate_blocks(tree)
    blocks = tree["planar_blocks"]
    nodes = list(tree["nodes"])
    for block in blocks:
        axis = block["axis"]
        # The root branch of each block is already present in the physical node index.
        stack = [(block["depth"], block["morton"], block["profile"])]
        while stack:
            depth, morton, profile = stack.pop()
            for octant in range(8):
                child = profile[(octant >> axis) & 1]
                child_key = morton * 8 + octant
                node = _node(child, axis, depth + 1, child_key, True)
                if node is not None:
                    nodes.append(node)
                    if isinstance(child, list):
                        stack.append((depth + 1, child_key, child))
    expanded = dict(tree)
    del expanded["planar_blocks"]
    expanded["nodes"] = sorted(nodes, key=lambda node: (node["depth"], node["morton"]))
    return expanded
