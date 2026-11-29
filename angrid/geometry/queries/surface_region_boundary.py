"""Inspect indexed source faces and the edges attaching them to their surroundings."""

from collections import defaultdict
import math

import numpy as np

from ..topology.boundary import boundary_rings
from ..topology.solid_topology import _shell_labels
from ...core.errors import WorldError


def inspect_surface_region_boundary(mesh, face_ids):
    """Trace topological seams in asset-local metres, preserving the source mesh indices."""
    if (not isinstance(face_ids, (tuple, list)) or not face_ids
            or any(type(i) is not int or not 0 <= i < len(mesh.faces) for i in face_ids)
            or len(set(face_ids)) != len(face_ids)):
        raise WorldError("face_ids must be a nonempty list of distinct source face indices")
    ids = np.array(sorted(face_ids))
    labels, closed, _, manifold = _shell_labels(mesh.faces[ids])
    face_label = np.full(len(mesh.faces), -1)
    face_label[ids] = labels
    groups = []
    boundaries = []
    issues = []
    ordered = np.argsort(labels, kind="stable")
    for positions in np.split(ordered, np.cumsum(np.bincount(labels))[:-1]):
        members = ids[positions]
        groups.append({"face_ids": members.tolist(), "area_m2": float(mesh.area_faces[members].sum()),
                       "boundary_loops": []})
        boundaries.append({})
        issues.append({})

    def issue(group, reason, **witness):
        # Keep one reproducible location per failure class as well as its count.
        entry = issues[group].setdefault(reason, {"reason": reason, "occurrences": 0, **witness})
        entry["occurrences"] += 1

    for face in ids[mesh.area_faces[ids] <= 0]:
        issue(face_label[face], "degenerate_face", face_id=int(face))

    # Use all source owners of touched edges. Region-internal incidence alone
    # cannot distinguish an exposed edge from a seam on a continuous surface.
    edge_ids, unique_edges, directed_edges = mesh.edges_unique_inverse, mesh.edges_unique, mesh.edges
    touched = np.zeros(len(unique_edges), dtype=bool)
    touched[edge_ids.reshape(-1, 3)[ids]] = True
    owners = defaultdict(list)
    for corner in np.flatnonzero(touched[edge_ids]):
        owners[edge_ids[corner]].append(int(corner))
    for edge_id, corners in owners.items():
        inside = [c for c in corners if face_label[c // 3] >= 0]
        group = face_label[inside[0] // 3]
        key = tuple(map(int, unique_edges[edge_id]))
        if len(corners) != 2:
            reason = "open_source_edge" if len(corners) == 1 else "nonmanifold_source_edge"
            issue(group, reason, vertex_ids=list(key), face_ids=[c // 3 for c in corners])
        elif directed_edges[corners[0], 0] == directed_edges[corners[1], 0]:
            issue(group, "inconsistent_edge_winding", vertex_ids=list(key))
        elif len(inside) == 1:
            outside = next(c for c in corners if face_label[c // 3] < 0)
            boundaries[group][key] = {"inside_face_id": inside[0] // 3, "outside_face_id": outside // 3}

    for group, component in enumerate(groups):
        if closed[group] and not manifold[group]:
            issue(group, "nonmanifold_closed_shell")
        boundary = boundaries[group]
        if boundary and not issues[group]:
            try:
                rings = boundary_rings(boundary)
            except WorldError:
                issue(group, "open_or_branched_seam")
            else:
                for ring in rings:
                    edges = [boundary[tuple(sorted((a, b)))] for a, b in zip(ring, ring[1:] + ring[:1])]
                    component["boundary_loops"].append({"vertex_ids": ring, "vertices_m": mesh.vertices[ring].tolist(),
                                                        "edges": edges})
        if issues[group]:
            component["status"] = "unresolved"
        else:
            component["status"] = "closed_shell" if closed[group] else "bounded_patch"
        component["issues"] = list(issues[group].values())
    failures = [{"component": g, **problem} for g, problems in enumerate(issues) for problem in problems.values()]
    return {"coordinate_space": "asset_local", "connectivity": "shared_indexed_edge",
            "complete": not failures, "area_m2": math.fsum(c["area_m2"] for c in groups),
            "component_count": len(groups), "components": groups, "issues": failures}
