"""Detach a region on an embedded shell using one local, shared interface disk."""

from fractions import Fraction
import math

import numpy as np
import trimesh
from shapely.errors import ShapelyError, UnsupportedGEOSVersionError

from .mesh_partition import _cap, _volume
from .part_editing import _rebuilt_asset, _subset
from ..topology.boundary import boundary_edges, boundary_rings, recorded_contours
from ..topology.solid_topology import SolidTopology
from ..assets.source_mesh import load_source_part_mesh
from ...core.errors import WorldError


def _require_solid(topology, label):
    if (not topology.volume_classifiable or len(topology.shells) != 1
            or topology.shells[0].orientation != "outward"):
        reason = topology.reason or "requires one outward shell"
        raise WorldError(f"{label} is not a certified single solid: {reason}")


def _planar_interface(vertices, ring, seam):
    # Use exact signs on the represented coordinates. Projecting a warped rim
    # onto a nearby plane would invent a joining surface.
    xyz = np.array([[Fraction(float(x)) for x in vertices[i]] for i in ring], dtype=object)
    offsets = xyz - xyz[0]
    # The summed cross products follow the directed rim and tolerate collinear rim edges.
    area_vector = np.cross(offsets, np.roll(offsets, -1, axis=0)).sum(axis=0)
    scale = max(map(abs, area_vector))
    if not scale or any(offsets @ area_vector):
        raise WorldError("root loop is not exactly planar; an explicit interface disk is required")
    axis = np.asarray(area_vector / scale, dtype=float)
    normal = axis / np.linalg.norm(axis)
    if (ring[0], ring[1]) in seam:
        normal = -normal
    try:
        cap, _, _ = _cap(vertices, normal, seam)
    except (ShapelyError, UnsupportedGEOSVersionError) as exc:
        raise WorldError(f"could not triangulate the local root loop: {exc}") from exc
    return cap


def _explicit_interface(triangles, ring, seam):
    # A triangulated disk without interior vertices has exactly n - 2 faces.
    if not isinstance(triangles, list) or len(triangles) != len(ring) - 2:
        raise WorldError("explicit interface must be a triangulated disk using only root-loop vertices")
    allowed = set(ring)
    for face in triangles:
        if (not isinstance(face, (list, tuple)) or len(face) != 3
                or any(type(i) is not int or i not in allowed for i in face) or len(set(face)) != 3):
            raise WorldError("each interface triangle requires three distinct source root-loop vertex IDs")
    cap = np.asarray(triangles, dtype=np.int64)
    edges = boundary_edges(cap)
    if edges == seam:
        cap = cap[:, ::-1]
    elif edges != {(b, a) for a, b in seam}:
        raise WorldError("explicit interface must match every oriented root-loop edge")
    return cap


def _piece(mesh, ids, cap, name):
    faces = np.vstack((mesh.faces[ids], cap))
    indices, inverse = np.unique(faces.ravel(), return_inverse=True)
    piece = trimesh.Trimesh(vertices=mesh.vertices[indices], faces=inverse.reshape(-1, 3), process=False)
    _require_solid(SolidTopology.from_mesh(piece), name)
    return piece


def detach_region(asset, source, part_id, face_ids, interface_triangles=None):
    """Return retained and detached assets, untouched siblings and their shared interface receipt.

    Source triangle IDs select the original exterior of the detached piece. Both
    pieces must be embedded, outward closed shells. Their oppositely wound caps
    cancel, so their winding numbers sum to that of the original shell everywhere
    off the boundaries. This certifies disjoint interiors and that the disk cuts
    material, including when the extension of its plane intersects other features.
    """
    part = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
    if part is None:
        raise WorldError(f"unknown part_id: {part_id}")
    if (not isinstance(face_ids, list) or not 0 < len(face_ids) < part["triangle_count"]
            or any(type(i) is not int or not 0 <= i < part["triangle_count"] for i in face_ids)
            or len(set(face_ids)) != len(face_ids)):
        raise WorldError("face_ids must select a proper nonempty set of distinct source faces")
    mesh = load_source_part_mesh(source, asset, part)
    _require_solid(SolidTopology.from_mesh(mesh), "source")
    selected = np.array(sorted(face_ids))
    rest = np.setdiff1d(np.arange(len(mesh.faces)), selected, assume_unique=True)
    seam = boundary_edges(mesh.faces[selected])
    rings = boundary_rings(seam)
    if len(rings) != 1:
        raise WorldError("detachment requires one closed root loop")
    ring = rings[0]
    cap = (_planar_interface(mesh.vertices, ring, seam) if interface_triangles is None
           else _explicit_interface(interface_triangles, ring, seam))
    origin = (mesh.bounds[0] * .5 + mesh.bounds[1] * .5)
    # A common origin makes coincident interface coordinates identical after GLB
    # quantization. Choose the more accurate frame per axis from existing ones.
    origins = np.array([origin, mesh.bounds[0], np.zeros(3)])
    for axis in range(3):
        coordinates = mesh.vertices[:, axis]
        offsets = coordinates[:, None] - origins[:, axis]
        errors = np.max(abs(offsets.astype(np.float32).astype(np.float64) + origins[:, axis] - coordinates[:, None]), axis=0)
        origin[axis] = origins[errors.argmin(), axis]

    source_volume = _volume(mesh.vertices, mesh.faces, origin)
    report = {"operation": "detach_surface_region", "root_loop_vertex_ids": list(map(int, ring)),
              "loop_count": 1, "seam_edge_count": len(ring), "seam_contours_m": recorded_contours(mesh.vertices, rings),
              "interface_basis": "explicit_triangle_disk" if interface_triangles is not None else "planar_root_loop",
              "interface_triangle_vertex_ids": cap.tolist(), "source_volume_m3": source_volume}
    built, decoded, stored_exterior = {}, {}, np.empty_like(mesh.triangles)
    for name, ids, oriented_cap in (("retained", rest, cap[:, ::-1]), ("detached", selected, cap)):
        piece = _piece(mesh, ids, oriented_cap, name)
        result, volume = _rebuilt_asset(part_id, piece, asset["voxel_size_m"], origin)
        after, blob, errors = result
        stored_part = after["parts"][0]
        topology = stored_part["solid_topology"]
        if topology["shell_count"] != 1 or topology["shells"][0]["orientation"] != "outward":
            raise WorldError(f"{name}: encoded piece is not a single outward shell")
        restored = load_source_part_mesh(blob, after, stored_part)
        stored_exterior[ids] = restored.triangles[:len(ids)]
        decoded[name] = restored.triangles[len(ids):]
        built[name] = result
        report[name] = {"source_face_ids": ids.tolist() + [None] * len(cap),
                        "cap_face_ids": list(range(len(ids), len(ids) + len(cap))),
                        "stored_volume_m3": volume, "max_vertex_encoding_error_m": errors[part_id]}
    if not np.array_equal(decoded["detached"], decoded["retained"][:, ::-1]):
        raise WorldError("stored interface coordinates differ between pieces")
    if not np.array_equal(stored_exterior, mesh.triangles):
        _require_solid(SolidTopology.from_triangles(stored_exterior), "reconstructed stored exterior")
    stored_volume = sum(report[name]["stored_volume_m3"] for name in built)
    error = max(report[name]["max_vertex_encoding_error_m"] for name in built)
    if not math.isclose(stored_volume, source_volume, rel_tol=1e-10,
                        abs_tol=4 * mesh.area * error):
        raise WorldError("stored partition does not conserve source volume within its encoding error")
    report.update(volume_residual_m3=stored_volume-source_volume,
                  partition_certificate="outward_embedded_shells_with_complementary_exteriors_and_shared_disk")
    others = [p for p in asset["parts"] if p is not part]
    return built["retained"], built["detached"], _subset(asset, others), report
