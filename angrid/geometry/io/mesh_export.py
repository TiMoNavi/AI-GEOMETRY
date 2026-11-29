"""Export occupied boundaries or recorded source triangles from a versioned world."""

from base64 import b64encode
from collections import Counter, defaultdict
from hashlib import sha256
from io import BytesIO
import math
import re
from urllib.parse import quote

import numpy as np
import trimesh

from ..assets.adaptive import IndexedAsset
from ..assets.native_shapes import native_part_boxes, native_part_mesh
from ...core.rotation import IDENTITY, is_lattice_rotation, rotate_bounds, rotation_matrix
from ..assets.source_mesh import indexed_part_mesh, load_source_part_meshes
from ..assets.volume import part_volume_status
from ..assets.voxel_assets import _cell_bounds, _decode_morton, validate_voxel_asset
from ...core.errors import WorldError
from ...core.world import cube_local_bounds_m, geometry_entity_ids, geometry_world


MAX_CELLS = 2_000_000
MAX_TRIANGLES = 500_000


def _occupied_boxes(asset, part):
    tree = part["octree"]
    pitch = asset["voxel_size_m"]
    # Parts with explicit integer origins share one construction grid. Compute contacts
    # once as index*pitch instead of adding independently rounded local offsets.
    origin = tree.get("origin_cells")
    if origin is not None:
        root_width = round(tree["root_size_m"] / pitch)
    for node in tree["nodes"]:
        if node.get("state") not in ("solid", "boundary"):
            continue
        depth, morton = node["depth"], node["morton"]
        if origin is not None:
            coordinate = _decode_morton(morton, depth)
            width = math.ldexp(root_width, -depth)
            yield [tuple((start + (index + end) * width) * pitch
                         for start, index in zip(origin, coordinate)) for end in (0, 1)]
        else:
            yield _cell_bounds(tree, depth, morton)


def _selected_parts(world, geometry_assets, entity_ids, part_ids, *, source_export):
    selected = set(geometry_entity_ids(world, entity_ids))
    if part_ids is not None and (
        not isinstance(part_ids, list) or not part_ids
        or any(not isinstance(part_id, str) or not part_id for part_id in part_ids)
        or len(set(part_ids)) != len(part_ids)
    ):
        raise WorldError("part_ids must list distinct part IDs")
    parts = set(part_ids or ())
    matched = set()
    validated = set()
    load_asset = geometry_assets if callable(geometry_assets) else geometry_assets.get
    for entity in geometry_world(world)["entities"]:
        if entity["id"] not in selected:
            continue
        ref = entity.get("geometry_ref")
        asset = None
        if ref is not None:
            asset = load_asset(ref)
            if asset is None or asset.get("asset_ref") != ref:
                raise WorldError(f"missing geometry asset for {entity['id']}")
            if ref not in validated and not (source_export and isinstance(asset, IndexedAsset)):
                validate_voxel_asset(asset)
                validated.add(ref)
        asset_parts = asset["parts"] if asset else [None]
        for part in asset_parts:
            part_id = part["part_id"] if part else None
            if parts and part_id not in parts:
                continue
            if parts:
                if part_id in matched:
                    raise WorldError(f"ambiguous part_id {part_id!r} across selected entities; "
                                     "select one owning entity or omit part_ids to export the full assembly")
                matched.add(part_id)
            description = {"entity_id": entity["id"], "part_id": part_id, "asset_ref": ref,
                           "geometry_version": entity["geometry_version"]}
            yield entity, asset, part, description
    if parts - matched:
        raise WorldError(f"unknown part_ids in the selected geometry: {sorted(parts - matched)}")


def _geometry_boxes(world, selected, surface, max_cells):
    boxes_by_source = []
    frames = []
    total_boxes = 0
    for entity, asset, part, description in selected:
        shift = entity["translation_m"]
        axes = entity.get("rotation_axes", IDENTITY)
        if part is None:
            bounds = cube_local_bounds_m(world, entity)
            local_bounds = [(bounds["min"], bounds["max"])]
            description["geometry_basis"] = "exact_cube"
        elif surface != "voxel" and part.get("native_geometry"):
            local_bounds = ((box["min"], box["max"]) for box in native_part_boxes(part))
            description["geometry_basis"] = "native_analytic"
        else:
            if surface == "exact":
                raise WorldError(f"exact export requires native analytic geometry for {part['part_id']}")
            tree = part["octree"]
            local_bounds = _occupied_boxes(asset, part)
            description.update(geometry_basis="occupied_octree",
                               included_leaf_states=["solid", "boundary"],
                               triangle_fidelity="boundary_of_included_occupancy_cells",
                               finest_cell_size_m=tree["root_size_m"] / (1 << tree["max_depth"]),
                               unknown_policy="omit_unknown",
                               source_volume_classification=part_volume_status(part),
                               default_leaf_state=tree["default_leaf_state"],
                               occupancy_semantics=part.get("occupancy_semantics"))
        boxes = []
        lattice = is_lattice_rotation(axes)
        frames.append(None if lattice else (tuple(map(tuple, rotation_matrix(axes))), tuple(shift)))
        for low, high in local_bounds:
            total_boxes += 1
            if total_boxes > max_cells:
                raise WorldError("mesh export input exceeds max_cells")
            bounds = (low, high)
            if lattice:
                bounds = tuple(tuple(float(value + delta) for value, delta in zip(endpoint, shift))
                               for endpoint in rotate_bounds(axes, low, high))
            if any(not (math.isfinite(a) and math.isfinite(b) and a < b)
                   for a, b in zip(*bounds)):
                raise WorldError("mesh box bounds are not representable at this world position")
            boxes.append(bounds)
        boxes_by_source.append(boxes)
    return boxes_by_source, frames


def _fill_grid(boxes_by_source, indices, cell_budget):
    # Coordinate compression partitions on actual box endpoints. All touching faces use
    # the same edges, including partial contacts between coarse and fine octree leaves.
    axes = [sorted({point[axis] for index in indices for box in boxes_by_source[index]
                    for point in box}) for axis in range(3)]
    shape = tuple(len(axis) - 1 for axis in axes)
    if min(shape) < 1:
        raise WorldError("selected geometry has no occupied surface")
    cell_count = math.prod(shape)
    if cell_count > cell_budget:
        raise WorldError("mesh export coordinate grid exceeds max_cells")
    lookup = [{value: i for i, value in enumerate(axis)} for axis in axes]
    grid = np.zeros(shape, dtype=np.int32)
    writes = 0
    # In an overlap the first source in the snapshot owns the exposed triangles.
    for index in reversed(indices):
        for low, high in boxes_by_source[index]:
            block = tuple(slice(lookup[a][low[a]], lookup[a][high[a]]) for a in range(3))
            writes += math.prod(s.stop - s.start for s in block)
            if writes > cell_budget:
                raise WorldError("mesh export overlapping boxes exceed max_cells")
            grid[block] = index + 1
    return [np.asarray(axis) for axis in axes], grid, max(cell_count, writes)


def _surface_quads(grid, triangle_budget):
    occupied = grid != 0
    padded = np.pad(occupied, 1)
    vertex_shape = tuple(size + 1 for size in grid.shape)
    strides = np.array([vertex_shape[1] * vertex_shape[2], vertex_shape[2], 1])
    quads, owners = [], []
    triangle_count = 0
    for axis in range(3):
        first, second = strides[(axis + 1) % 3], strides[(axis + 2) % 3]
        for sign in (-1, 1):
            neighbor = [slice(1, -1)] * 3
            neighbor[axis] = slice(None, -2) if sign < 0 else slice(2, None)
            exposed = occupied & ~padded[tuple(neighbor)]
            face_count = np.count_nonzero(exposed)
            triangle_count += 2 * face_count
            if triangle_count > triangle_budget:
                raise WorldError("mesh export exceeds max_triangles")
            if not face_count:
                continue
            base = np.argwhere(exposed) @ strides
            if sign > 0:
                base += strides[axis]
                offsets = [0, first, first + second, second]
            else:
                offsets = [0, second, first + second, first]
            quads.append(base[:, None] + offsets)
            owners.append(grid[exposed] - 1)
    owners = np.concatenate(owners)
    order = np.argsort(owners, kind="stable")
    return np.concatenate(quads)[order], owners[order]


def _grid_boundary(boxes_by_source, indices, cell_budget, triangle_budget):
    axes, grid, work = _fill_grid(boxes_by_source, indices, cell_budget)
    quads, owners = _surface_quads(grid, triangle_budget)
    vertex_keys, inverse = np.unique(quads.ravel(), return_inverse=True)
    coords = np.unravel_index(vertex_keys, tuple(len(axis) for axis in axes))
    vertices = np.column_stack([axis[values] for axis, values in zip(axes, coords)])
    faces = inverse.reshape(-1, 4)[:, [0, 1, 2, 0, 2, 3]].reshape(-1, 3)
    return vertices, faces, np.repeat(owners, 2), work


def _mesh(boxes_by_source, indices, frames, sources, cell_budget, triangle_budget):
    # Co-posed octree parts share a local coordinate grid. Only the exposed
    # faces are transformed, preserving each adaptive cell's rigid shape.
    members = defaultdict(list)
    for index in indices:
        members[frames[index]].append(index)
    work = 0
    solids = []
    anchor = next((frame[1] for frame in members if frame is not None), (0, 0, 0))
    for frame, group in members.items():
        vertices, faces, owners, used = _grid_boundary(boxes_by_source, group, cell_budget - work, triangle_budget)
        work += used
        if frame is not None:
            matrix, shift = frame
            vertices = vertices @ np.asarray(matrix).T + (np.asarray(shift) - anchor)
        elif len(members) > 1:
            vertices = vertices - anchor
        if len(members) > 1:
            import manifold3d as manifold
            # face_id survives clipping, allowing the assembly to retain the
            # owning entity and part of each exposed triangle after a union.
            solid = manifold.Manifold(manifold.Mesh64(np.ascontiguousarray(vertices),
                np.ascontiguousarray(faces, dtype=np.uint64), face_id=owners.astype(np.uint64)))
            if solid.status() != manifold.Error.NoError:
                raise WorldError(f"unable to form oriented box union: {solid.status().name}")
            solids.append(solid)
    if solids:
        union = manifold.Manifold.batch_boolean(solids, manifold.OpType.Add)
        if union.status() != manifold.Error.NoError or union.is_empty():
            raise WorldError(f"unable to export oriented box union: {union.status().name}")
        if union.num_tri() > triangle_budget:
            raise WorldError("mesh export exceeds max_triangles")
        output = union.to_mesh64()
        vertices = np.asarray(output.vert_properties)[:, :3]
        owners = np.asarray(output.face_id)
        order = np.argsort(owners, kind="stable")
        faces, owners = np.asarray(output.tri_verts)[order], owners[order]

    raw = trimesh.Trimesh(vertices=vertices, faces=faces, process=False)
    mesh, transform, _ = encode_source_mesh(raw, anchor, origin=vertices.min(axis=0))
    spans = []
    start = 0
    for source_index, count in zip(*np.unique(owners, return_counts=True)):
        count = int(count)
        spans.append({**sources[int(source_index)], "first_triangle": start, "triangle_count": count})
        start += count
    return mesh, transform, spans, work


def _load_source_meshes(selected, source_loader, triangle_budget, *, indexed=False):
    # Reserve the output budget before decoding GLBs. Instances share normalized
    # local meshes, while each instance applies its own transform during export.
    parts_by_asset = defaultdict(dict)
    assets = {}
    for _, asset, part, _ in selected:
        if indexed and (part is None or not isinstance(asset, IndexedAsset)):
            raise WorldError("indexed export requires a stored surface face index for each part")
        count = 12 if part is None else part.get("triangle_count")
        if not isinstance(count, int) or count < 1:
            raise WorldError("selected geometry has no recorded source triangles")
        triangle_budget -= count
        if triangle_budget < 0:
            raise WorldError("mesh export exceeds max_triangles")
        if part is not None:
            ref = asset["asset_ref"]
            assets[ref] = asset
            parts_by_asset[ref][part["part_id"]] = part
    meshes = {}
    for ref, parts in parts_by_asset.items():
        asset = assets[ref]
        if indexed:
            for name in parts:
                meshes[ref, name] = indexed_part_mesh(asset, name)
            continue
        blob = b""
        if asset.get("source", {}).get("format") != "angrid_native":
            if not callable(source_loader):
                raise WorldError("source export requires the recorded asset source bytes")
            blob = source_loader(ref)
            if not isinstance(blob, bytes):
                raise WorldError("recorded asset source bytes are unavailable")
        for name, mesh in zip(parts, load_source_part_meshes(blob, asset, parts.values())):
            meshes[ref, name] = mesh
    return meshes


def _indexed_export_origins(selected, meshes):
    """Preserve exact source axes where possible. Otherwise touching parts share a frame."""
    spans = [[], [], []]
    origins = np.empty((len(selected), 3))
    exact = np.zeros((len(selected), 3), dtype=bool)
    for index, (entity, asset, part, _) in enumerate(selected):
        mesh = meshes[asset["asset_ref"], part["part_id"]]
        rotation = np.asarray(rotation_matrix(entity.get("rotation_axes", IDENTITY)))
        vertices = mesh.vertices @ rotation.T
        translation = np.asarray(entity["translation_m"])
        # GLB imports can shift float32 vertices into a normalized asset frame.
        # Undoing that shift in the vertex buffer can represent the whole axis
        # exactly using the node translation, including a sub-ULP assembly gap.
        source_to_asset = asset.get("source", {}).get("source_to_asset")
        candidates = [translation]
        if source_to_asset is not None:
            asset_origin = np.asarray(source_to_asset).reshape(4, 4)[:3, 3]
            candidates.append(translation + rotation @ asset_origin)
        for candidate in candidates:
            local = vertices + (translation - candidate)
            with np.errstate(over="ignore"):
                stored = local.astype(np.float32).astype(np.float64)
            matches = np.all((stored == local) & (stored + candidate == vertices + translation), axis=0)
            origins[index, matches] = candidate[matches]
            exact[index] |= matches
        low, high = vertices.min(axis=0), vertices.max(axis=0)
        for axis, shift in enumerate(entity["translation_m"]):
            spans[axis].append((shift + low[axis], shift + high[axis], index))
    for axis, intervals in enumerate(spans):
        intervals.sort()
        start = 0
        while start < len(intervals):
            low, high, _ = intervals[start]
            stop = start + 1
            while stop < len(intervals) and intervals[stop][0] <= high:
                high = max(high, intervals[stop][1])
                stop += 1
            origin = low * .5 + high * .5
            group = [index for _, _, index in intervals[start:stop]]
            if not np.all(exact[group, axis]):
                origins[group, axis] = origin
            start = stop
    return origins


def _source_mesh(world, selection, source_meshes, *, indexed=False, common_origin=None):
    entity, asset, part, description = selection
    if part is None:
        bounds = cube_local_bounds_m(world, entity)
        source = native_part_mesh({"native_geometry": {"bounds_m": bounds}})
        description.update(geometry_basis="exact_cube", source_volume_classification="exact_v1_cube")
    else:
        native = asset.get("source", {}).get("format") == "angrid_native"
        source = source_meshes[asset["asset_ref"], part["part_id"]]
        description.update(geometry_basis="native_analytic" if native else "source_triangles",
                           source_volume_classification=part_volume_status(part))
        if indexed:
            description["geometry_basis"] = "indexed_surface_triangles"
        if not native:
            description["source_blob_ref"] = "sha256:" + asset["source"]["sha256"]

    if "rotation_axes" in entity:
        source = source.copy()
        source.vertices = source.vertices @ np.asarray(rotation_matrix(entity["rotation_axes"])).T
    if common_origin is None:
        mesh, transform, error = encode_source_mesh(source, entity["translation_m"])
    else:
        # Rebase before rounding. Every touching coordinate is then encoded
        # with the same float32 origin on both sides of a part boundary.
        source = source.copy()
        source.vertices = source.vertices + (np.asarray(entity["translation_m"]) - common_origin)
        mesh, transform, error = encode_source_mesh(source, common_origin, origin=np.zeros(3))
    description.update(max_vertex_encoding_error_m=error,
                       encoded_index_watertight=bool(mesh.is_watertight),
                       encoded_winding_consistent=bool(mesh.is_winding_consistent))
    index_space = ((part.get("surface_evidence") or {}).get("face_index_space", "normalized_part_triangle_order")
                   if part else "native_part_triangle_order_v1")
    span = {**description, "first_triangle": 0, "triangle_count": len(mesh.faces),
            "first_source_face": 0, "face_index_space": index_space,
            "triangle_fidelity": "recorded_part_triangles_in_order"}
    if part and "cut_provenance" in part:
        span["cut_provenance"] = part["cut_provenance"]
    if part and "component_source" in part:
        span["component_source"] = part["component_source"]
    return mesh, transform, [span], 0


def encode_source_mesh(source, shift, origin=None):
    """Pack a metre-based Z-up surface in glTF axes, retaining vertex and face order."""
    vertices = np.asarray(source.vertices)
    if origin is None:
        origin = vertices.min(axis=0) * .5 + vertices.max(axis=0) * .5
        # Keep already representable coordinates in their original frame.
        # Recentring float32 source heights can round them a second time and
        # separate two surfaces which meet at exactly the same world height.
        with np.errstate(over="ignore"):
            exact_axes = np.all(vertices.astype(np.float32).astype(np.float64) == vertices, axis=0)
        origin[exact_axes] = 0.
    local = vertices - origin
    with np.errstate(over="ignore"):
        stored = local.astype(np.float32).astype(np.float64)
    if (not np.isfinite(stored).all() or
            len(np.unique(vertices, axis=0)) != len(np.unique(stored, axis=0))):
        raise WorldError("GLB float32 precision would collapse distinct source vertices")
    original_edges = np.diff(vertices[source.faces], axis=1)
    encoded_edges = np.diff(stored[source.faces], axis=1)
    original_normals = np.cross(original_edges[:, 0], original_edges[:, 1])
    encoded_normals = np.cross(encoded_edges[:, 0], encoded_edges[:, 1])
    oriented = np.einsum("ij,ij->i", original_normals, encoded_normals)
    if np.any(np.any(original_normals != 0, axis=1) & (oriented <= 0)):
        raise WorldError("GLB float32 precision would collapse or reverse a source triangle")

    world_origin = np.asarray(shift) + origin
    origin_error = (world_origin - shift) - origin
    error = np.linalg.norm((stored - local) + origin_error, axis=1).max()
    mesh = trimesh.Trimesh(vertices=stored[:, [0, 2, 1]] * [1, 1, -1],
                           faces=source.faces, process=False)
    transform = np.eye(4)
    transform[:3, 3] = world_origin[[0, 2, 1]] * [1, 1, -1]
    return mesh, transform, float(error)


def translated_scene_glb(scene, translations):
    """Store pure translations explicitly, including trimesh's near-identity case."""
    def write_translations(header):
        for node in header["nodes"]:
            if node["name"] in translations:
                node.pop("matrix", None)
                node["translation"] = translations[node["name"]]

    return scene.export(file_type="glb", tree_postprocessor=write_translations)


def _verify_glb_meshes(payload):
    """Check each encoded node independently, identifying exactly coincident vertices."""
    scene = trimesh.load_scene(BytesIO(payload), file_type="glb", process=False)
    reports = []
    for name in sorted(scene.graph.nodes_geometry):
        _, key = scene.graph[name]
        mesh = scene.geometry[key]
        # All emitted node transforms are translations. Working in node space also
        # avoids losing small edge lengths at distant world coordinates.
        points, inverse = np.unique(mesh.vertices, axis=0, return_inverse=True)
        faces = inverse.reshape(-1)[mesh.faces]
        corners = points[faces]
        area_vectors = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
        geometric = trimesh.Trimesh(vertices=points, faces=faces, process=False)
        incidence = np.bincount(geometric.edges_unique_inverse)
        unique_faces = np.unique(np.sort(faces, axis=1), axis=0)
        reports.append({
            "node": name, "triangle_count": len(faces),
            "boundary_edge_count": int(np.count_nonzero(incidence == 1)),
            "nonmanifold_edge_count": int(np.count_nonzero(incidence > 2)),
            "duplicate_face_count": len(faces) - len(unique_faces),
            "degenerate_face_count": int(np.sum(np.all(area_vectors == 0, axis=1))),
            "watertight": bool(geometric.is_watertight),
            "winding_consistent": bool(geometric.is_winding_consistent),
        })
    return {"sha256": sha256(payload).hexdigest(), "basis": "decoded_glb_per_node_exact_vertex_equality",
            "meshes": reports}


def export_mesh(world, geometry_assets, *, entity_ids=None, part_ids=None, mode="assembly",
                surface="auto", max_cells=MAX_CELLS, max_triangles=MAX_TRIANGLES, source_loader=None,
                verify_mesh=False):
    """Return one GLB derived from a recorded world without modifying it.

    Parts keeps each part's own boundary. Assembly computes the union across selected
    entities and parts for occupied/analytic boxes. Source triangles preserve each
    selected part's faces in their recorded order and never pass through a voxel grid.
    """
    if mode not in ("assembly", "parts") or surface not in ("auto", "exact", "voxel", "source", "indexed"):
        raise WorldError("unsupported mesh export mode or surface")
    if type(verify_mesh) is not bool:
        raise WorldError("verify_mesh must be a boolean")
    if type(max_cells) is not int or not 1 <= max_cells <= MAX_CELLS:
        raise WorldError(f"max_cells must be in [1, {MAX_CELLS}]")
    if type(max_triangles) is not int or not 1 <= max_triangles <= MAX_TRIANGLES:
        raise WorldError(f"max_triangles must be in [1, {MAX_TRIANGLES}]")

    triangle_surface = surface in ("source", "indexed")
    selected = list(_selected_parts(world, geometry_assets, entity_ids, part_ids, source_export=triangle_surface))
    sources = [description for _, _, _, description in selected]
    if triangle_surface:
        indices = list(range(len(selected)))
        if mode == "assembly" and len(indices) > 1:
            raise WorldError(f"{surface} export across multiple parts requires mode='parts'")
        source_meshes = _load_source_meshes(selected, source_loader, max_triangles, indexed=surface == "indexed")
        origins = _indexed_export_origins(selected, source_meshes) if surface == "indexed" else None
    else:
        boxes, frames = _geometry_boxes(world, selected, surface, max_cells)
        indices = [index for index, part_boxes in enumerate(boxes) if part_boxes]
    if not indices:
        raise WorldError("selected geometry has no occupied surface")
    groups = [indices] if mode == "assembly" else [[index] for index in indices]
    part_counts = Counter(sources[index]["part_id"] for index in indices)
    meshes = []
    translations = {}
    cell_budget, triangle_budget = max_cells, max_triangles
    scene = trimesh.Scene()
    for group in groups:
        if triangle_surface:
            mesh, transform, spans, work = _source_mesh(world, selected[group[0]], source_meshes,
                                                       indexed=surface == "indexed",
                                                       common_origin=origins[group[0]] if origins is not None else None)
        else:
            mesh, transform, spans, work = _mesh(boxes, group, frames, sources, cell_budget, triangle_budget)
        triangle_budget -= len(mesh.faces)
        cell_budget -= work
        name = "assembly"
        if mode == "parts":
            source = sources[group[0]]
            name = "entity/" + quote(source["entity_id"], safe="")
            part_id = source["part_id"]
            if part_id is not None:
                # Preserve unambiguous part names across a normal glTF import. Qualify
                # duplicates from separate instances and names reserved by the scene.
                if part_counts[part_id] == 1 and part_id != scene.graph.base_frame and re.fullmatch(
                    r"[A-Za-z0-9][A-Za-z0-9_.-]*", part_id
                ):
                    name = part_id
                else:
                    name += "/part/" + quote(part_id, safe="")
        info = {"name": name, "triangle_count": len(mesh.faces), "triangle_sources": spans}
        mesh.metadata["angrid"] = info
        scene.add_geometry(mesh, geom_name=name, node_name=name, transform=transform)
        translations[name] = transform[:3, 3].tolist()
        meshes.append(info)
    scene.metadata["angrid"] = {"world_version": world["version"], "mode": mode, "surface": surface}
    payload = translated_scene_glb(scene, translations)
    methods = {"occupied_octree": "octree", "indexed_surface_triangles": "indexed_faces"}
    used_methods = {methods.get(source["geometry_basis"], "direct") for source in sources}
    verification = {"mesh_verification": _verify_glb_meshes(payload)} if verify_mesh else {}
    return {**verification, "world_version": world["version"], "mode": mode, "surface": surface, "unit": "m",
            "search_method": used_methods.pop() if len(used_methods) == 1 else "mixed",
            "up_axis": "Y", "world_up_axis": "Z", "sources": sources, "meshes": meshes,
            "triangle_count": max_triangles - triangle_budget, "media_type": "model/gltf-binary",
            "byte_length": len(payload), "content_base64": b64encode(payload).decode("ascii")}
