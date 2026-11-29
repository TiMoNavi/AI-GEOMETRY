"""Connected-component summaries over stored source-surface candidates."""

from ..assets.source_mesh import MAX_SURFACE_PAGE_SIZE, load_source_part_mesh
from ..assets.voxel_assets import MAX_TRIANGLES, validate_voxel_asset
from ...core.errors import WorldError


DEFAULT_TRIANGLE_BUDGET = 100_000


def _validate_page(offset, limit, offset_name, limit_name):
    if type(offset) is not int or offset < 0:
        raise WorldError(f"{offset_name} must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= MAX_SURFACE_PAGE_SIZE:
        raise WorldError(f"{limit_name} must be between 1 and {MAX_SURFACE_PAGE_SIZE}")


def _surface_candidates(part, triangle_budget):
    import numpy as np

    face_ids = np.zeros(part["triangle_count"], dtype=np.bool_)
    face_count = 0
    for node in part["octree"]["nodes"]:
        for face_id in node.get("surface_refs", ()):
            if not face_ids[face_id]:
                if face_count >= triangle_budget:
                    raise WorldError(
                        f"unique surface candidate count exceeds triangle_budget ({triangle_budget})"
                    )
                face_ids[face_id] = True
                face_count += 1

    evidence = part.get("surface_evidence") or {}
    if not face_count:
        status = "unavailable_legacy" if not evidence else "candidate_refs_unavailable"
        return np.empty(0, dtype=np.int32), status, False

    ordered_face_ids = np.flatnonzero(face_ids).astype(np.int32, copy=False)
    if evidence.get("candidate_coverage") == "conservative":
        complete = len(ordered_face_ids) == part["triangle_count"]
        if complete:
            return ordered_face_ids, "conservative_complete", True
        return ordered_face_ids, "conservative_incomplete", False
    return ordered_face_ids, "unverified_candidate_subset", False


def _find_components(mesh, face_ids):
    import numpy as np

    face_ids = np.asarray(face_ids, dtype=np.int32)
    faces = mesh.faces
    face_count = len(face_ids)
    parent = np.arange(face_count, dtype=np.int32)
    rank = np.zeros(face_count, dtype=np.uint8)
    first_face_by_vertex = np.full(len(mesh.vertices), -1, dtype=np.int32)

    def find(index):
        root = index
        while parent[root] != root:
            root = parent[root]
        while parent[index] != index:
            next_index = parent[index]
            parent[index] = root
            index = next_index
        return root

    def union(first, second):
        root_first = find(first)
        root_second = find(second)
        if root_first == root_second:
            return
        if rank[root_first] < rank[root_second]:
            root_first, root_second = root_second, root_first
        parent[root_second] = root_first
        if rank[root_first] == rank[root_second]:
            rank[root_first] += 1

    for local_index, face_id in enumerate(face_ids):
        for vertex_id in faces[face_id]:
            vertex_id = int(vertex_id)
            owner = first_face_by_vertex[vertex_id]
            if owner < 0:
                first_face_by_vertex[vertex_id] = local_index
            else:
                union(local_index, int(owner))

    roots = np.fromiter((find(index) for index in range(face_count)), dtype=np.int32,
                        count=face_count)
    _, labels = np.unique(roots, return_inverse=True)
    labels = labels.astype(np.int32, copy=False)
    del roots, parent, rank, first_face_by_vertex

    component_count = int(labels.max()) + 1
    component_min_face_ids = np.full(component_count, np.iinfo(np.int32).max, dtype=np.int32)
    component_face_counts = np.bincount(labels, minlength=component_count).astype(np.int32)
    np.minimum.at(component_min_face_ids, labels, face_ids)
    component_order = np.argsort(component_min_face_ids, kind="stable")

    bounds_min = np.full((component_count, 3), np.inf, dtype=np.float64)
    bounds_max = np.full((component_count, 3), -np.inf, dtype=np.float64)
    areas = np.zeros(component_count, dtype=np.float64)
    vertices = mesh.vertices
    chunk_size = 16_384
    for start in range(0, face_count, chunk_size):
        stop = min(start + chunk_size, face_count)
        triangles = vertices[faces[face_ids[start:stop]]]
        chunk_labels = labels[start:stop]
        triangle_min = triangles.min(axis=1)
        triangle_max = triangles.max(axis=1)
        cross_products = np.cross(triangles[:, 1] - triangles[:, 0],
                                  triangles[:, 2] - triangles[:, 0])
        triangle_areas = np.linalg.norm(cross_products, axis=1) * 0.5
        np.add.at(areas, chunk_labels, triangle_areas)
        for axis in range(3):
            np.minimum.at(bounds_min[:, axis], chunk_labels, triangle_min[:, axis])
            np.maximum.at(bounds_max[:, axis], chunk_labels, triangle_max[:, axis])

    return {
        "face_ids": face_ids,
        "labels": labels,
        "component_order": component_order,
        "component_min_face_ids": component_min_face_ids,
        "component_face_counts": component_face_counts,
        "bounds_min": bounds_min,
        "bounds_max": bounds_max,
        "areas": areas,
    }


def _component_summary(part_id, component_data, component_index):
    raw_label = int(component_data["component_order"][component_index])
    first_face_id = int(component_data["component_min_face_ids"][raw_label])
    return {
        "component_id": f"{part_id}:component:{first_face_id}",
        "face_count": int(component_data["component_face_counts"][raw_label]),
        "bounds_m": {
            "min": component_data["bounds_min"][raw_label].tolist(),
            "max": component_data["bounds_max"][raw_label].tolist(),
        },
        "area_m2": float(component_data["areas"][raw_label]),
    }


def component_face_ids(mesh, part, component_ids):
    """Resolve complete connected components to source face IDs in this exact part."""
    import numpy as np

    count = part.get("indexed_surface_face_count")
    if count is None:
        count = len({face for node in part["octree"]["nodes"] for face in node.get("surface_refs", ())})
    if (count != len(mesh.faces)
            or (part.get("surface_evidence") or {}).get("candidate_coverage") != "conservative"):
        raise WorldError("component selection requires complete conservative source-face coverage")
    data = _find_components(mesh, np.arange(count, dtype=np.int32))
    by_id = {f"{part['part_id']}:component:{first}": label
             for label, first in enumerate(data["component_min_face_ids"])}
    if any(name not in by_id for name in component_ids):
        raise WorldError("unknown component_id in the selected part")
    return data["face_ids"][np.isin(data["labels"], [by_id[name] for name in component_ids])]


def analyze_connected_components(asset, source_bytes, part_id, *, component_id=None,
                                  component_offset=0, component_limit=64,
                                  face_offset=0, face_limit=64,
                                  triangle_budget=DEFAULT_TRIANGLE_BUDGET, include_triangles=False):
    """Summarize indexed-vertex connected surface candidates for one imported part.

    Candidate triangle IDs come from the part's octree boundary leaves. Legacy or
    otherwise incomplete candidate sets are returned as partial evidence and are
    never labeled as a complete source-surface decomposition.
    """
    return component_index_page(
        part_id, lambda budget: build_component_index(asset, source_bytes, part_id, budget),
        component_id=component_id, component_offset=component_offset, component_limit=component_limit,
        face_offset=face_offset, face_limit=face_limit, triangle_budget=triangle_budget,
        include_triangles=include_triangles)


def build_component_index(asset, source_bytes, part_id, triangle_budget):
    """Build stable, label-contiguous face ranges once, retaining only arrays used to serve pages."""
    import numpy as np

    asset = validate_voxel_asset(asset)
    part = next((item for item in asset["parts"] if item["part_id"] == part_id), None)
    if part is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    face_ids, coverage_status, complete = _surface_candidates(part, triangle_budget)
    arrays = {}
    if len(face_ids):
        mesh = load_source_part_mesh(source_bytes, asset, part)
        arrays = _find_components(mesh, face_ids)
        labels = arrays.pop("labels")
        arrays["grouped_faces"] = arrays.pop("face_ids")[np.argsort(labels, kind="stable")]
        arrays["face_ends"] = np.cumsum(arrays["component_face_counts"], dtype=np.int64)
        arrays["ordered_min_faces"] = arrays["component_min_face_ids"][arrays["component_order"]]
        arrays["vertices"] = np.asarray(mesh.vertices)
        arrays["faces"] = np.asarray(mesh.faces)
    return {"asset_ref": asset["asset_ref"], "candidate_coverage_status": coverage_status,
            "complete_for_source_surface": complete, "source_triangle_count": part["triangle_count"],
            "candidate_face_count": len(face_ids), "arrays": arrays,
            "index_bytes": sum(a.nbytes for a in arrays.values())}


def component_index_page(part_id, load_index, *, component_id=None, component_offset=0, component_limit=64,
                         face_offset=0, face_limit=64, triangle_budget=DEFAULT_TRIANGLE_BUDGET,
                         include_triangles=False):
    if not isinstance(part_id, str) or not part_id:
        raise WorldError("part_id must be a non-empty string")
    if component_id is not None and (not isinstance(component_id, str) or not component_id):
        raise WorldError("component_id must be a non-empty string when provided")
    if (type(triangle_budget) is not int
            or not 1 <= triangle_budget <= MAX_TRIANGLES):
        raise WorldError(f"triangle_budget must be an integer from 1 to {MAX_TRIANGLES}")
    _validate_page(component_offset, component_limit, "component_offset", "component_limit")
    _validate_page(face_offset, face_limit, "face_offset", "face_limit")
    if component_id is None and face_offset:
        raise WorldError("face_offset requires component_id")
    if type(include_triangles) is not bool or (include_triangles and component_id is None):
        raise WorldError("include_triangles requires a boolean and a selected component")

    index = load_index(triangle_budget)
    if index["candidate_face_count"] > triangle_budget:
        raise WorldError(f"unique surface candidate count exceeds triangle_budget ({triangle_budget})")
    component_data = index["arrays"]
    component_count = (len(component_data["component_order"]) if component_data else 0)
    if component_offset > component_count:
        raise WorldError("component_offset exceeds the observed component count")

    component_page = [
        _component_summary(part_id, component_data, index)
        for index in range(component_offset, min(component_offset + component_limit, component_count))
    ] if component_data else []
    next_component_offset = component_offset + len(component_page)
    if next_component_offset >= component_count:
        next_component_offset = None

    selected = None
    next_face_call = None
    if component_id is not None:
        prefix = f"{part_id}:component:"
        suffix = component_id[len(prefix):] if component_id.startswith(prefix) else ""
        try:
            first_face_id = int(suffix)
        except ValueError:
            first_face_id = -1
        if not component_data:
            raise WorldError(f"unknown component_id: {component_id}")
        ordered_min_faces = component_data["ordered_min_faces"]
        component_index = int(ordered_min_faces.searchsorted(first_face_id))
        if (component_index >= component_count
                or int(ordered_min_faces[component_index]) != first_face_id):
            raise WorldError(f"unknown component_id: {component_id}")
        raw_label = int(component_data["component_order"][component_index])
        summary = _component_summary(part_id, component_data, component_index)
        count = summary["face_count"]
        if face_offset > count:
            raise WorldError("face_offset exceeds the component face count")
        end = int(component_data["face_ends"][raw_label])
        start = end - count + face_offset
        page = component_data["grouped_faces"][start:min(start + face_limit, end)]
        next_face_offset = face_offset + len(page)
        if next_face_offset >= count:
            next_face_offset = None
        else:
            next_face_call = {
                "name": "analyze_geometry_components", "include_diagnostics": True,
                "arguments": {"asset_ref": index["asset_ref"], "part_id": part_id,
                              "component_id": summary["component_id"], "face_offset": next_face_offset,
                              "face_limit": face_limit, "include_triangles": include_triangles,
                              "component_offset": component_offset, "component_limit": component_limit,
                              "triangle_budget": triangle_budget},
            }
        selected = {
            **summary,
            "face_ids": page.tolist(),
            "face_offset": face_offset,
            "next_face_offset": next_face_offset,
        }
        if include_triangles:
            selected["triangles_m"] = component_data["vertices"][component_data["faces"][page]].tolist()
            selected["coordinate_space"] = "asset_local"

    return {
        "asset_ref": index["asset_ref"],
        "part_id": part_id,
        "connectivity_method": "shared_indexed_vertex",
        "component_semantics": "topological_surface_connectivity_only",
        "candidate_coverage_status": index["candidate_coverage_status"],
        "complete_for_source_surface": index["complete_for_source_surface"],
        "source_triangle_count": index["source_triangle_count"],
        "candidate_face_count": index["candidate_face_count"],
        "triangle_budget": triangle_budget,
        "source_component_count": component_count if index["complete_for_source_surface"] else None,
        "observed_component_count": component_count,
        "component_offset": component_offset,
        "component_limit": component_limit,
        "next_component_offset": next_component_offset,
        **({"next_face_call": next_face_call} if selected is not None else {}),
        "components": component_page,
        "selected_component": selected,
    }
