"""Immutable voxel asset format, octree construction, addressing and validation."""

from hashlib import sha256
import json
import math

from .native_shapes import NATIVE_EVIDENCE, validate_native_part, validate_recipe_parameters
from ...core.errors import WorldError
from ...core.validation import finite_number


MAX_PART_GRID_CELLS = 2_000_000
MAX_TOTAL_VOXELS = 250_000
MAX_TRIANGLES = 1_000_000
MAX_SURFACE_REFS_PER_ASSET = 2_000_000
# 3 bits per level. All persisted Morton keys must round-trip through JS Number.
MAX_OCTREE_DEPTH = 17


def is_cell_derived_asset(manifest):
    return manifest.get("source", {}).get("format") in ("angrid_cell_extrusion", "angrid_cell_clip")


def _coverage(part, count):
    evidence = part.get("surface_evidence") or {}
    if not count:
        return "candidate_refs_unavailable" if evidence else "unavailable_legacy"
    if evidence.get("candidate_coverage") != "conservative":
        return "unverified_candidate_subset"
    return "conservative_complete" if count == part["triangle_count"] else "conservative_incomplete"


def _morton_path(coordinate, depth):
    code = 0
    for bit in range(depth - 1, -1, -1):
        octant = ((coordinate[0] >> bit) & 1) | (((coordinate[1] >> bit) & 1) << 1) | (
            ((coordinate[2] >> bit) & 1) << 2
        )
        code = (code << 3) | octant
    return code


def _make_octree(indices, pitch, origin, *, closed):
    if not indices:
        raise WorldError("mesh voxelization produced no occupied cells")
    minimum = tuple(min(index[axis] for index in indices) for axis in range(3))
    maximum = tuple(max(index[axis] for index in indices) + 1 for axis in range(3))
    dimensions = tuple(maximum[axis] - minimum[axis] for axis in range(3))
    root_size_cells = 1 << max(0, (max(dimensions) - 1).bit_length())
    depth_limit = root_size_cells.bit_length() - 1
    if depth_limit > MAX_OCTREE_DEPTH:
        raise WorldError(f"octree exceeds maximum depth {MAX_OCTREE_DEPTH}")
    root_origin = tuple(origin[axis] + minimum[axis] * pitch for axis in range(3))
    relative = {tuple(index[axis] - minimum[axis] for axis in range(3)) for index in indices}
    if closed:
        boundary = {tuple(index[axis] - minimum[axis] for axis in range(3)) for index in indices.boundary}
        occupied = set(relative)
        default_state = "empty"
    else:
        boundary = relative
        occupied = relative
        default_state = "unknown"

    nodes = []

    def descend(cells, depth, coordinate):
        width = 1 << (depth_limit - depth)
        morton = _morton_path(coordinate, depth)
        volume = width ** 3
        if closed and len(cells) == volume and not any(cell in boundary for cell in cells):
            nodes.append({"depth": depth, "morton": morton, "state": "solid"})
            return
        if depth == depth_limit:
            state = "boundary" if coordinate in boundary else "solid"
            node = {"depth": depth, "morton": morton, "state": state}
            if state == "boundary" and indices.surface_refs is not None:
                cell = tuple(coordinate[axis] + minimum[axis] for axis in range(3))
                face_ids = sorted(indices.surface_refs.get(cell, ()))
                if not face_ids:
                    raise WorldError("boundary voxel has no source triangle candidates")
                node["surface_refs"] = face_ids
            nodes.append(node)
            return
        child_groups = {}
        for cell in cells:
            octant = ((cell[0] >> (depth_limit - depth - 1)) & 1) | (
                ((cell[1] >> (depth_limit - depth - 1)) & 1) << 1
            ) | (((cell[2] >> (depth_limit - depth - 1)) & 1) << 2)
            child_groups.setdefault(octant, set()).add(cell)
        mask = sum(1 << octant for octant in child_groups)
        nodes.append({"depth": depth, "morton": morton, "child_mask": mask})
        for octant, child_cells in sorted(child_groups.items()):
            child_coordinate = (
                coordinate[0] * 2 + (octant & 1),
                coordinate[1] * 2 + ((octant >> 1) & 1),
                coordinate[2] * 2 + ((octant >> 2) & 1),
            )
            descend(child_cells, depth + 1, child_coordinate)

    descend(occupied, 0, (0, 0, 0))
    nodes.sort(key=lambda item: (item["depth"], item["morton"]))
    return {
        "origin_m": list(root_origin),
        "cell_size_m": pitch,
        "finest_cell_size_m": pitch,
        "summary_resolution_m": pitch,
        "max_depth": depth_limit,
        "root_size_m": root_size_cells * pitch,
        "dimensions_cells": list(dimensions),
        "default_leaf_state": default_state,
        "nodes": nodes,
        "occupied_cells": len(relative),
        "solid_cells": len(relative - boundary),
        "boundary_cells": len(boundary),
    }


class _CellSet(set):
    def __init__(self, values, boundary, surface_refs):
        super().__init__(values)
        self.boundary = boundary
        self.surface_refs = surface_refs


def _asset_digest(manifest):
    body = {key: value for key, value in manifest.items() if key != "asset_ref"}
    # Provenance paths do not change geometry. Identical bytes imported from two
    # allowlisted locations with identical options share one immutable asset.
    source = body.get("source")
    if isinstance(source, dict):
        body["source"] = {key: value for key, value in source.items() if key != "path"}
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                     allow_nan=False).encode("utf-8")
    return "sha256:" + sha256(raw).hexdigest()


def validate_native_recipe(asset):
    """Validate the native asset lattice and its saved shape parameters."""
    for part in asset["parts"]:
        tree = part["octree"]
        origin_cells = tree.get("origin_cells")
        if (not isinstance(origin_cells, list) or len(origin_cells) != 3
                or any(type(c) is not int or not 0 <= c < (1 << MAX_OCTREE_DEPTH) for c in origin_cells)):
            raise WorldError("native octree requires a valid common lattice origin")
        for c, actual in zip(origin_cells, tree["origin_m"]):
            expected = c * asset["voxel_size_m"]
            tolerance = 8 * max(math.ulp(actual), math.ulp(expected), math.ulp(asset["voxel_size_m"]))
            if not math.isclose(actual, expected, rel_tol=0, abs_tol=tolerance):
                raise WorldError("native octree lattice differs from its local origin")
    validate_recipe_parameters(asset)


def validate_voxel_asset(asset):
    if not isinstance(asset, dict) or asset.get("asset_format") != 2 or asset.get("kind") != "voxel_octree":
        raise WorldError("expected a v2 voxel_octree geometry asset")
    if asset.get("unit") != "m" or asset.get("up_axis") != "Z":
        raise WorldError("geometry asset must use metres and Z up")
    if asset.get("asset_ref") != _asset_digest(asset):
        raise WorldError("geometry asset content hash does not match its manifest")
    if not isinstance(asset.get("parts"), list) or not asset["parts"]:
        raise WorldError("geometry asset must contain at least one part")
    if len(asset["parts"]) > 100_000:
        raise WorldError("geometry asset exceeds the part budget")
    native = isinstance(asset.get("source"), dict) and asset["source"].get("format") == "angrid_native"
    seen_parts = set()
    total_voxels = 0
    total_surface_refs = 0
    for part in asset["parts"]:
        if not isinstance(part, dict):
            raise WorldError("geometry part must be an object")
        if "projection_grids" in part:
            from ..io.projected_grid import validate_projection_grids
            validate_projection_grids(part["projection_grids"])
        if "prismatic_profile" in part:
            from ..io.prismatic_profile import validate_prismatic_profile

            validate_prismatic_profile(part["prismatic_profile"], part.get("triangle_count"))
        if "radial_bounds" in part:
            bounds = part["radial_bounds"]
            if (not isinstance(bounds, dict) or not isinstance(bounds.get("center_m"), list)
                    or len(bounds["center_m"]) != 3 or not all(map(finite_number, bounds["center_m"]))
                    or not finite_number(bounds.get("inner_radius_m"))
                    or not finite_number(bounds.get("outer_radius_m"))
                    or not 0 < bounds["inner_radius_m"] <= bounds["outer_radius_m"]
                    or not part.get("solid_topology", {}).get("volume_classifiable")
                    or part.get("solid_topology", {}).get("shell_count") != 1):
                raise WorldError("invalid concentric shell bounds")
        if not isinstance(part.get("part_id"), str) or not part["part_id"]:
            raise WorldError("geometry part requires a stable part_id")
        if part["part_id"] in seen_parts:
            raise WorldError("geometry part IDs must be unique")
        seen_parts.add(part["part_id"])
        if "component_source" in part:
            partition = part["component_source"]
            ids = partition.get("source_face_ids") if isinstance(partition, dict) else None
            if (native or not isinstance(ids, list) or not ids or len(ids) != part.get("triangle_count")
                    or any(type(i) is not int or not 0 <= i < MAX_TRIANGLES for i in ids)
                    or any(a >= b for a, b in zip(ids, ids[1:]))):
                raise WorldError("component source requires ordered face IDs in the archived GLB mesh")
        surface_evidence = part.get("surface_evidence")
        if native:
            validate_native_part(part)
            if surface_evidence != NATIVE_EVIDENCE:
                raise WorldError("native analytic geometry requires native boundary evidence")
        elif "native_geometry" in part:
            raise WorldError("native part geometry requires a native asset source")
        elif surface_evidence is not None:
            legacy_surface_evidence = {
                "representation": "source_triangle_candidates",
                "method": "voxel_subdivision_vertex_hits_v1",
                "face_index_space": "normalized_part_triangle_order",
                "coordinate_space": "asset_local",
            }
            current_surface_evidence = {
                "representation": "source_triangle_candidates",
                "method": "subtriangle_aabb_overlap_v2",
                "candidate_coverage": "conservative",
                "face_index_space": "normalized_part_triangle_order",
                "coordinate_space": "asset_local",
            }
            if (surface_evidence not in (legacy_surface_evidence, current_surface_evidence)
                    or type(part.get("triangle_count")) is not int or part["triangle_count"] <= 0):
                raise WorldError(f"{part['part_id']}: invalid source surface evidence descriptor")
        tree = part.get("octree")
        if not isinstance(tree, dict) or tree.get("default_leaf_state") not in ("empty", "unknown"):
            raise WorldError(f"{part.get('part_id')}: invalid octree root")
        if (not finite_number(tree.get("cell_size_m")) or tree["cell_size_m"] <= 0
                or not finite_number(tree.get("root_size_m")) or tree["root_size_m"] <= 0):
            raise WorldError(f"{part['part_id']}: invalid octree cell_size_m")
        depth = tree.get("max_depth")
        if type(depth) is not int or not 0 <= depth <= MAX_OCTREE_DEPTH:
            raise WorldError(f"{part['part_id']}: invalid octree depth")
        nodes = tree.get("nodes")
        if not isinstance(nodes, list) or not nodes or nodes[0].get("depth") != 0 or nodes[0].get("morton") != 0:
            raise WorldError(f"{part['part_id']}: octree must contain a root node")
        if not isinstance(tree.get("origin_m"), list) or len(tree["origin_m"]) != 3 or not all(
            finite_number(value) for value in tree["origin_m"]
        ):
            raise WorldError(f"{part['part_id']}: invalid octree origin")
        if len(nodes) > MAX_TOTAL_VOXELS * (MAX_OCTREE_DEPTH + 1):
            raise WorldError(f"{part['part_id']}: octree exceeds the node budget")
        by_key = {}
        for node in nodes:
            if (not isinstance(node, dict) or type(node.get("depth")) is not int
                    or not 0 <= node["depth"] <= depth or type(node.get("morton")) is not int
                    or node["morton"] < 0):
                raise WorldError(f"{part['part_id']}: malformed octree node")
            if node["morton"] >= (1 << (3 * node["depth"])):
                raise WorldError(f"{part['part_id']}: Morton code exceeds its node depth")
            key = (node["depth"], node["morton"])
            if key in by_key:
                raise WorldError(f"{part['part_id']}: duplicate octree node")
            if "state" in node:
                if node["state"] not in ("solid", "boundary", "empty", "unknown") or "child_mask" in node:
                    raise WorldError(f"{part['part_id']}: invalid octree leaf")
                surface_refs = node.get("surface_refs")
                if surface_refs is not None:
                    if node["state"] != "boundary" or not isinstance(surface_refs, list):
                        raise WorldError(f"{part['part_id']}: surface refs require a boundary leaf")
                    if (not surface_refs or len(surface_refs) > MAX_TRIANGLES
                            or any(type(face_id) is not int or not 0 <= face_id < part.get("triangle_count", 0)
                                   for face_id in surface_refs)
                            or surface_refs != sorted(set(surface_refs))):
                        raise WorldError(f"{part['part_id']}: invalid boundary triangle candidates")
                    total_surface_refs += len(surface_refs)
                    if total_surface_refs > MAX_SURFACE_REFS_PER_ASSET:
                        raise WorldError("geometry asset exceeds the surface triangle reference budget")
                elif node["state"] == "boundary" and surface_evidence is not None:
                    raise WorldError(f"{part['part_id']}: boundary leaf is missing source triangle candidates")
            elif ("surface_refs" in node or node["depth"] >= depth or type(node.get("child_mask")) is not int
                  or not 0 < node["child_mask"] <= 255):
                raise WorldError(f"{part['part_id']}: invalid octree branch")
            by_key[key] = node
        for (node_depth, morton), node in by_key.items():
            if not node_depth:
                continue
            parent_depth, parent_morton = node_depth - 1, morton >> 3
            parent = by_key.get((parent_depth, parent_morton))
            octant = morton & 7
            if parent is None or not parent.get("child_mask", 0) & (1 << octant):
                raise WorldError(f"{part['part_id']}: octree node is detached from its parent")
        for (node_depth, morton), node in by_key.items():
            if "child_mask" not in node:
                continue
            for octant in range(8):
                if node["child_mask"] & (1 << octant):
                    if (node_depth + 1, (morton << 3) | octant) not in by_key:
                        raise WorldError(f"{part['part_id']}: octree child mask has a missing child")
        occupied = tree.get("occupied_cells")
        if type(occupied) is not int or occupied < 0:
            raise WorldError(f"{part['part_id']}: invalid occupied voxel count")
        finest_cell_size = tree.get("finest_cell_size_m", tree["cell_size_m"])
        if not finite_number(finest_cell_size) or finest_cell_size <= 0:
            raise WorldError(f"{part['part_id']}: invalid finest_cell_size_m")
        expected_finest_cell_size = tree["root_size_m"] / (2 ** depth)
        if not math.isclose(finest_cell_size, expected_finest_cell_size, rel_tol=1e-12, abs_tol=1e-15):
            raise WorldError(f"{part['part_id']}: finest_cell_size_m does not match octree depth")
        summary_resolution = tree.get("summary_resolution_m", tree["cell_size_m"])
        if not finite_number(summary_resolution) or summary_resolution <= 0:
            raise WorldError(f"{part['part_id']}: invalid summary_resolution_m")
        total_voxels += occupied
    if total_voxels > MAX_TOTAL_VOXELS:
        raise WorldError("geometry asset exceeds the total voxel budget")
    finest_cell_size = asset.get("finest_cell_size_m", asset["voxel_size_m"])
    if not finite_number(finest_cell_size) or finest_cell_size <= 0:
        raise WorldError("geometry asset has invalid finest_cell_size_m")
    expected_finest_cell_size = min(
        part["octree"].get("finest_cell_size_m", part["octree"]["cell_size_m"])
        for part in asset["parts"]
    )
    if not math.isclose(finest_cell_size, expected_finest_cell_size, rel_tol=1e-12, abs_tol=1e-15):
        raise WorldError("geometry asset finest_cell_size_m does not match its octrees")
    if native:
        validate_native_recipe(asset)
    return asset


# Nine interleaved Morton bits contain three consecutive bits of each axis.
_MORTON_XYZ = tuple(
    tuple(sum(((code >> (3 * level + axis)) & 1) << level for level in range(3))
          for axis in range(3))
    for code in range(512)
)


def _decode_morton(morton, depth):
    if depth <= 0:
        return [0, 0, 0]
    code = morton & ((1 << (3 * depth)) - 1)
    x, y, z = _MORTON_XYZ[code & 511]
    code >>= 9
    shift = 3
    while code:
        dx, dy, dz = _MORTON_XYZ[code & 511]
        x |= dx << shift
        y |= dy << shift
        z |= dz << shift
        shift += 3
        code >>= 9
    return [x, y, z]


def _cell_bounds(tree, depth, morton):
    """Derive both endpoints from the root so coarse and fine neighbours share a face."""
    coordinate = _decode_morton(morton, depth)
    width = math.ldexp(tree["root_size_m"], -depth)
    return tuple(tuple(origin + (index + end) * width
                       for origin, index in zip(tree["origin_m"], coordinate))
                 for end in (0, 1))


def read_octree_node(asset, part_id, depth=0, morton=0):
    """Resolve an address to the deepest available evidence and at most one child level."""
    validate_voxel_asset(asset)
    part = next((part for part in asset["parts"] if part["part_id"] == part_id), None)
    if part is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    tree = part["octree"]
    nodes = {(node["depth"], node["morton"]): node for node in tree["nodes"]}
    return resolve_octree_address(asset["asset_ref"], part_id, tree, nodes.get, depth, morton)


def resolve_octree_address(asset_ref, part_id, tree, lookup, depth, morton):
    """Resolve one address using either an in-memory tree or the disk's keyed node lookup."""
    if type(depth) is not int or not 0 <= depth <= tree["max_depth"]:
        raise WorldError(f"depth must be between 0 and {tree['max_depth']}")
    if type(morton) is not int or not 0 <= morton < (1 << (3 * depth)):
        raise WorldError("morton must be a non-negative integer address at the requested depth")

    def summary(level, key):
        record = lookup((level, key))
        width = tree["root_size_m"] / (1 << level)
        coordinate = _decode_morton(key, level)
        result = {"depth": level, "morton": key, "stored": record is not None,
                  "state": tree["default_leaf_state"] if record is None else record.get("state", "branch"),
                  "origin_m": [tree["origin_m"][axis] + coordinate[axis] * width for axis in range(3)],
                  "size_m": width}
        if record is not None and "child_mask" in record:
            result["child_mask"] = record["child_mask"]
        if record is not None and "surface_refs" in record:
            result["surface_refs_count"] = len(record["surface_refs"])
        return result

    for level in range(depth + 1):
        key = morton >> (3 * (depth - level))
        resolved = summary(level, key)
        if resolved["state"] != "branch":
            break
    if resolved["state"] == "boundary":
        record = lookup((resolved["depth"], resolved["morton"]))
        if record is not None and "surface_refs" in record:
            resolved["surface_refs"] = record["surface_refs"]
    children = []
    if resolved["state"] == "branch":
        children = [summary(level + 1, key * 8 + octant) for octant in range(8)]
    return {"asset_ref": asset_ref, "part_id": part_id,
            "requested": {"depth": depth, "morton": morton}, "node": resolved, "children": children}


def iter_asset_voxels(asset, *, include_unknown=False, include_address=False, part_id=None):
    """Yield local cube corners and widths by recursively visiting stored octree leaves."""
    validate_voxel_asset(asset)
    parts = asset["parts"]
    if part_id is not None:
        parts = [part for part in parts if part["part_id"] == part_id]
        if not parts:
            raise WorldError(f"unknown part_id: {part_id}")
    for part in parts:
        tree = part["octree"]
        nodes = {(item["depth"], item["morton"]): item for item in tree["nodes"]}
        stack = [(0, 0)]
        while stack:
            depth, morton = stack.pop()
            node = nodes.get((depth, morton))
            if node is None:
                continue
            state = node.get("state")
            if state in ("solid", "boundary") or (include_unknown and state == "unknown"):
                coordinate = _decode_morton(morton, depth)
                width = tree["root_size_m"] / (2 ** depth)
                corner = [tree["origin_m"][axis] + coordinate[axis] * width for axis in range(3)]
                if include_address:
                    yield part["part_id"], state, corner, width, depth, morton
                else:
                    yield part["part_id"], state, corner, width
                continue
            if "child_mask" not in node:
                if include_unknown and tree["default_leaf_state"] == "unknown":
                    coordinate = _decode_morton(morton, depth)
                    width = tree["root_size_m"] / (2 ** depth)
                    corner = [tree["origin_m"][axis] + coordinate[axis] * width for axis in range(3)]
                    if include_address:
                        yield part["part_id"], "unknown", corner, width, depth, morton
                    else:
                        yield part["part_id"], "unknown", corner, width
                continue
            mask = node["child_mask"]
            for octant in range(7, -1, -1):
                if mask & (1 << octant):
                    child_morton = (morton << 3) | octant
                    stack.append((depth + 1, child_morton))
                elif include_unknown and tree["default_leaf_state"] == "unknown":
                    child_coordinate = _decode_morton(morton, depth)
                    child_coordinate = [value * 2 + ((octant >> axis) & 1) for axis, value in enumerate(child_coordinate)]
                    width = tree["root_size_m"] / (2 ** (depth + 1))
                    corner = [tree["origin_m"][axis] + child_coordinate[axis] * width for axis in range(3)]
                    if include_address:
                        yield part["part_id"], "unknown", corner, width, depth + 1, (morton << 3) | octant
                    else:
                        yield part["part_id"], "unknown", corner, width
