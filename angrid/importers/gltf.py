"""Import glTF 2.0 binary scenes into immutable, recursively indexed voxel assets."""

from hashlib import sha256
from io import BytesIO
import json
import math
from pathlib import Path
import re
import struct

from ..world import WorldError, finite_number


MAX_SOURCE_BYTES = 50 * 1024 * 1024
MAX_PART_GRID_CELLS = 2_000_000
MAX_TOTAL_VOXELS = 250_000
MAX_TRIANGLES = 1_000_000
MAX_SUBDIVIDED_TRIANGLES = 2_000_000
# 3 bits per level. All persisted Morton keys must round-trip through JS Number.
MAX_OCTREE_DEPTH = 17
MODEL_ROOT = Path(__file__).resolve().parents[2] / "competition" / "AI-Geometry-Models"

_Y_UP_TO_Z_UP = (
    (1.0, 0.0, 0.0, 0.0),
    (0.0, 0.0, -1.0, 0.0),
    (0.0, 1.0, 0.0, 0.0),
    (0.0, 0.0, 0.0, 1.0),
)

GLB_IMPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "source_path": {
            "type": "string",
            "minLength": 1,
            "description": "Model-root-relative, repository-relative, or absolute .glb path under competition/AI-Geometry-Models.",
        },
        "voxel_size_m": {
            "type": "number",
            "exclusiveMinimum": 0,
            "default": 0.2,
            "description": "Uniform local voxel width in metres.",
        },
        "part_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
            "description": "Optional glTF node names to import. Omit to import all mesh nodes.",
        },
    },
    "required": ["source_path"],
    "additionalProperties": False,
}


def prepare_importer_runtime():
    """Load native geometry dependencies before HTTP worker threads receive requests."""
    try:
        import numpy  # noqa: F401
        import scipy.ndimage  # noqa: F401
        import trimesh  # noqa: F401
    except ImportError as exc:
        raise WorldError(
            "GLB import requires trimesh, numpy, and scipy. Install project dependencies from requirements.txt"
        ) from exc


def _source_file(source_path):
    if not isinstance(source_path, str) or not source_path.strip():
        raise WorldError("source_path must be a non-empty path")
    path = Path(source_path)
    if not path.is_absolute():
        if path.parts[:2] == ("competition", "AI-Geometry-Models"):
            path = Path(*path.parts[2:])
        path = MODEL_ROOT / path
    try:
        path = path.resolve(strict=True)
        root = MODEL_ROOT.resolve(strict=True)
        path.relative_to(root)
    except (OSError, ValueError) as exc:
        raise WorldError("source_path must resolve to a file under competition/AI-Geometry-Models") from exc
    if not path.is_file() or path.suffix.lower() != ".glb":
        raise WorldError("the first importer accepts one .glb file")
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise WorldError(f"GLB exceeds the {MAX_SOURCE_BYTES} byte import limit")
    return path


def _part_id(name, used):
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_.-") or "part"
    candidate = normalized
    suffix = 2
    while candidate in used:
        candidate = f"{normalized}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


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
            nodes.append({"depth": depth, "morton": morton, "state": state})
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
        "max_depth": depth_limit,
        "root_size_m": root_size_cells * pitch,
        "dimensions_cells": list(dimensions),
        "default_leaf_state": default_state,
        "nodes": nodes,
        "occupied_cells": len(relative),
        "solid_cells": len(relative - boundary),
        "boundary_cells": len(boundary),
    }


def _voxelize_mesh(mesh, pitch, part_id, remaining_voxels):
    try:
        import numpy as np
        # Absolute voxel indices must fit exactly in the floats used by trimesh.
        # Reject large translations that would lose cell coordinates on rounding.
        if not np.isfinite(mesh.vertices).all() or np.max(np.abs(mesh.vertices)) / pitch >= 2**51:
            raise WorldError(f"{part_id}: vertex coordinates exceed the supported voxel precision")
        dimensions = [math.ceil(float(length) / pitch) + 2 for length in mesh.extents]
        grid_cells = math.prod(dimensions)
        if grid_cells > MAX_PART_GRID_CELLS:
            raise WorldError(f"{part_id}: voxel grid exceeds the {MAX_PART_GRID_CELLS}-cell limit")
        # Subdivision cost is driven by edge lengths even for a very thin triangle.
        triangles = mesh.triangles
        lengths = np.max([np.linalg.norm(triangles[:, axis] - triangles[:, (axis + 1) % 3], axis=1)
                          for axis in range(3)], axis=0)
        levels = np.ceil(np.log2(np.maximum(1, lengths / pitch * 2)))
        if np.sum(4.0 ** levels) > MAX_SUBDIVIDED_TRIANGLES:
            raise WorldError(f"{part_id}: surface subdivision exceeds the triangle budget; increase voxel_size_m")
        surface = mesh.voxelized(pitch, max_iter=int(levels.max()))
        boundary_indices = surface.sparse_indices
        if not len(boundary_indices) or len(boundary_indices) > remaining_voxels:
            raise WorldError(f"{part_id}: surface voxel count is empty or exceeds the voxel budget")
        closed = bool(mesh.is_watertight)
        boundary = {tuple(map(int, row)) for row in boundary_indices}
        if closed:
            # binary_fill_holes uses the exterior-connected empty component.
            # Nested sealed cavities are not distinguished by this discretization.
            from scipy.ndimage import binary_fill_holes
            filled = binary_fill_holes(surface.matrix)
            if np.count_nonzero(filled) > remaining_voxels:
                raise WorldError(f"{part_id}: filled voxel count exceeds the voxel budget")
            occupied = {tuple(map(int, row)) for row in np.argwhere(filled)}
        else:
            occupied = boundary
        indices = _CellSet(occupied, boundary)
        grid_origin = surface.transform[:3, 3] - pitch / 2
        return _make_octree(indices, pitch, grid_origin, closed=closed), closed
    except WorldError:
        raise
    except Exception as exc:
        raise WorldError(f"{part_id}: GLB mesh voxelization failed: {exc}") from exc


class _CellSet(set):
    def __init__(self, values, boundary):
        super().__init__(values)
        self.boundary = boundary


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


def _read_glb_header(source):
    """Check the GLB container and embedded-only contract before passing bytes to trimesh."""
    if len(source) < 20:
        raise WorldError("GLB has an incomplete header")
    magic, version, length, json_size, chunk = struct.unpack_from("<4sIII4s", source)
    if (magic, version, length, chunk) != (b"glTF", 2, len(source), b"JSON") or not 0 < json_size <= length - 20:
        raise WorldError("invalid glTF 2.0 binary container")
    try:
        header = json.loads(source[20:20 + json_size])
        if header["asset"]["version"] != "2.0":
            raise WorldError("expected glTF asset.version 2.0")
        if header.get("extensionsRequired"):
            raise WorldError("GLB with required extensions is unsupported by this importer")
        geometry_extensions = {
            "KHR_draco_mesh_compression", "EXT_meshopt_compression", "EXT_mesh_gpu_instancing",
            "KHR_mesh_quantization", "EXT_mesh_primitive_restart", "KHR_animation_pointer",
        }
        used_geometry_extensions = geometry_extensions.intersection(header.get("extensionsUsed", []))
        if used_geometry_extensions:
            raise WorldError(f"unsupported geometry extensions: {sorted(used_geometry_extensions)}")
        if header.get("animations"):
            raise WorldError("animated GLB scenes are unsupported; export the desired pose as static geometry")
        for section in ("buffers", "images"):
            for item in header.get(section, []):
                if "uri" in item and not str(item["uri"]).startswith("data:"):
                    raise WorldError("external GLB resources are unsupported; embed resources in the GLB")
        # Some accessors can omit a bufferView and allocate zero-filled arrays.
        # Bound their expanded scalar count, independent of the compressed file size.
        widths = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
        count = 0
        for entry in header["accessors"]:
            if type(entry["count"]) is not int or entry["count"] <= 0:
                raise WorldError("invalid GLB accessor count")
            count += entry["count"] * widths[entry["type"]]
        if count > MAX_SOURCE_BYTES // 2:
            raise WorldError("GLB exceeds the decoded accessor budget")
        if header.get("skins") or any("targets" in p for m in header["meshes"] for p in m["primitives"]):
            raise WorldError("skinned and morph-target meshes are unsupported; export a static mesh")
        if any(p.get("mode", 4) not in (4, 5) for m in header["meshes"] for p in m["primitives"]):
            raise WorldError("only triangle and triangle-strip GLB primitives are supported")
    except (KeyError, TypeError, AttributeError, RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise WorldError("malformed glTF 2.0 JSON header") from exc


def import_glb(source_path, voxel_size_m=0.2, part_ids=None):
    """Return a content-addressed GLB-derived voxel asset and its immutable source bytes."""
    prepare_importer_runtime()
    if not finite_number(voxel_size_m) or voxel_size_m <= 0:
        raise WorldError("voxel_size_m must be a finite positive length in metres")
    if part_ids is None:
        part_ids = []
    if not isinstance(part_ids, (list, tuple)) or (
        part_ids and (not all(isinstance(value, str) and value for value in part_ids)
                      or len(part_ids) != len(set(part_ids)))
    ):
        raise WorldError("part_ids must be a list of distinct non-empty glTF node names")
    path = _source_file(source_path)
    with path.open("rb") as stream:
        raw_source = stream.read(MAX_SOURCE_BYTES + 1)
    if len(raw_source) > MAX_SOURCE_BYTES:
        raise WorldError(f"GLB exceeds the {MAX_SOURCE_BYTES} byte import limit")
    _read_glb_header(raw_source)
    source_hash = sha256(raw_source).hexdigest()
    import trimesh
    import numpy as np
    try:
        scene = trimesh.load_scene(BytesIO(raw_source), file_type="glb", resolver={},
                                   merge_primitives=True, skip_materials=True, process=False)
    except Exception as exc:
        raise WorldError(f"cannot parse glTF 2.0 binary scene: {exc}") from exc
    if not isinstance(scene, trimesh.Scene) or not scene.graph.nodes_geometry:
        raise WorldError("GLB contains no mesh nodes")
    selected_nodes = set(part_ids)
    available_nodes = set(scene.graph.nodes_geometry)
    if selected_nodes - available_nodes:
        raise WorldError(f"unknown glTF node names: {sorted(selected_nodes - available_nodes)}")
    nodes = sorted(available_nodes if not selected_nodes else selected_nodes)
    parts = []
    all_minimum = [math.inf, math.inf, math.inf]
    all_maximum = [-math.inf, -math.inf, -math.inf]
    used_ids = set()
    triangle_count = 0
    voxel_count = 0
    rotation = np.asarray(_Y_UP_TO_Z_UP)
    for node in nodes:
        transform, geometry_name = scene.graph[node]
        mesh = scene.geometry[geometry_name].copy()
        if not isinstance(mesh, trimesh.Trimesh) or not len(mesh.faces):
            continue
        mesh.apply_transform(transform)
        mesh.apply_transform(rotation)
        mesh.merge_vertices(merge_tex=True, merge_norm=True)
        face_count = int(len(mesh.faces))
        triangle_count += face_count
        if triangle_count > MAX_TRIANGLES:
            raise WorldError(f"GLB exceeds the {MAX_TRIANGLES}-triangle import limit")
        part_id = _part_id(str(node), used_ids)
        octree, closed = _voxelize_mesh(mesh, float(voxel_size_m), part_id, MAX_TOTAL_VOXELS - voxel_count)
        voxel_count += octree["occupied_cells"]
        if voxel_count > MAX_TOTAL_VOXELS:
            raise WorldError(f"GLB exceeds the {MAX_TOTAL_VOXELS}-voxel import limit")
        bounds = mesh.bounds
        for axis in range(3):
            all_minimum[axis] = min(all_minimum[axis], float(bounds[0, axis]))
            all_maximum[axis] = max(all_maximum[axis], float(bounds[1, axis]))
        parts.append({
            "part_id": part_id,
            "source_node": str(node),
            "source_mesh": str(geometry_name),
            "source_node_to_scene": transform.flatten().tolist(),
            "triangle_count": face_count,
            "closed_mesh": closed,
            "occupancy_semantics": "solid_volume" if closed else "observed_surface",
            "bounds_m": {"min": bounds[0].tolist(), "max": bounds[1].tolist()},
            "octree": octree,
        })
    if not parts:
        raise WorldError("the selected GLB nodes contain no triangle meshes")
    # Rebase all part-local trees into one asset-local frame without changing their cell addresses.
    asset_origin = all_minimum
    for part in parts:
        for key in ("min", "max"):
            part["bounds_m"][key] = [float(value - origin) for value, origin in zip(part["bounds_m"][key], asset_origin)]
        part["octree"]["origin_m"] = [
            float(value - origin) for value, origin in zip(part["octree"]["origin_m"], asset_origin)
        ]
    voxel_minimum = [math.inf, math.inf, math.inf]
    voxel_maximum = [-math.inf, -math.inf, -math.inf]
    for part in parts:
        tree = part["octree"]
        for node in tree["nodes"]:
            if node.get("state") not in ("solid", "boundary"):
                continue
            width = tree["root_size_m"] / (2 ** node["depth"])
            coordinate = _decode_morton(node["morton"], node["depth"])
            corner = [tree["origin_m"][axis] + coordinate[axis] * width for axis in range(3)]
            for axis in range(3):
                voxel_minimum[axis] = min(voxel_minimum[axis], corner[axis])
                voxel_maximum[axis] = max(voxel_maximum[axis], corner[axis] + width)
    bounds_size = [float(high - low) for low, high in zip(asset_origin, all_maximum)]
    source_uri = path.relative_to(MODEL_ROOT.resolve()).as_posix()
    manifest = {
        "asset_format": 2,
        "kind": "voxel_octree",
        "unit": "m",
        "up_axis": "Z",
        "source": {
            "format": "glTF 2.0 binary",
            "path": source_uri,
            "sha256": source_hash,
            "coordinate_system": "glTF Y-up converted to AnGrid Z-up by +90 degrees about X",
            "source_to_asset": [
                1, 0, 0, -asset_origin[0],
                0, 0, -1, -asset_origin[1],
                0, 1, 0, -asset_origin[2],
                0, 0, 0, 1,
            ],
        },
        "voxel_size_m": float(voxel_size_m),
        "bounds_m": {"min": [0.0, 0.0, 0.0], "max": bounds_size},
        "voxel_bounds_m": {
            "min": [float(value) for value in voxel_minimum],
            "max": [float(value) for value in voxel_maximum],
        },
        "parts": parts,
        "import_report": {
            "part_count": len(parts),
            "triangle_count": triangle_count,
            "voxel_count": voxel_count,
            "solid_part_count": sum(part["closed_mesh"] for part in parts),
            "surface_only_part_count": sum(not part["closed_mesh"] for part in parts),
        },
        "source_blob_ref": "sha256:" + source_hash,
    }
    manifest["asset_ref"] = _asset_digest(manifest)
    validate_voxel_asset(manifest)
    return manifest, raw_source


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
    seen_parts = set()
    total_voxels = 0
    for part in asset["parts"]:
        if not isinstance(part.get("part_id"), str) or not part["part_id"]:
            raise WorldError("geometry part requires a stable part_id")
        if part["part_id"] in seen_parts:
            raise WorldError("geometry part IDs must be unique")
        seen_parts.add(part["part_id"])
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
                if node["state"] not in ("solid", "boundary") or "child_mask" in node:
                    raise WorldError(f"{part['part_id']}: invalid octree leaf")
            elif (node["depth"] >= depth or type(node.get("child_mask")) is not int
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
        total_voxels += occupied
    if total_voxels > MAX_TOTAL_VOXELS:
        raise WorldError("geometry asset exceeds the total voxel budget")
    return asset


def _decode_morton(morton, depth):
    coordinate = [0, 0, 0]
    for level in range(depth):
        shift = (depth - level - 1) * 3
        octant = (morton >> shift) & 7
        coordinate[0] = coordinate[0] * 2 + (octant & 1)
        coordinate[1] = coordinate[1] * 2 + ((octant >> 1) & 1)
        coordinate[2] = coordinate[2] * 2 + ((octant >> 2) & 1)
    return coordinate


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
        return result

    for level in range(depth + 1):
        key = morton >> (3 * (depth - level))
        resolved = summary(level, key)
        if resolved["state"] != "branch":
            break
    children = []
    if resolved["state"] == "branch":
        children = [summary(level + 1, key * 8 + octant) for octant in range(8)]
    return {"asset_ref": asset_ref, "part_id": part_id,
            "requested": {"depth": depth, "morton": morton}, "node": resolved, "children": children}


def iter_asset_voxels(asset, *, include_unknown=False, include_address=False):
    """Yield local cube corners and widths by recursively visiting stored octree leaves."""
    validate_voxel_asset(asset)
    for part in asset["parts"]:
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
