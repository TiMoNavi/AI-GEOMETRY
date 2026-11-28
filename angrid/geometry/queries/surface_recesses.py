"""Trace horizontal recesses, through exits and their source-face witnesses."""

from collections import defaultdict
from fractions import Fraction
import math

import numpy as np

from .geometry_sections import _signed_polygon_area
from ..assets.source_mesh import load_source_part_mesh
from ..assets.voxel_assets import MAX_TRIANGLES, _cell_bounds
from ...core.errors import WorldError
from ...core.validation import finite_number


def _edge(a, b):
    return (a, b) if a < b else (b, a)


def _edge_keys(loop):
    return {_edge(a, b) for a, b in zip(loop, loop[1:] + loop[:1])}


class _Surface:
    def __init__(self, mesh):
        self.vertices = mesh.vertices
        self.lowest_z = float(mesh.bounds[0, 2])
        self.faces = mesh.faces.tolist()
        self.edges = defaultdict(list)
        self.levels = []
        self.up = mesh.face_normals[:, 2]
        self.patch_by_face = {}
        self.loops_by_patch = {}
        for index, (a, b, c) in enumerate(self.faces):
            for first, second in ((a, b), (b, c), (c, a)):
                self.edges[_edge(first, second)].append(index)
            za, zb, zc = self.vertices[[a, b, c], 2]
            self.levels.append(float(za) if za == zb == zc else None)

    def face_edges(self, face):
        a, b, c = self.faces[face]
        return ((a, b), (b, c), (c, a))

    def horizontal_patch(self, seed):
        if seed in self.patch_by_face:
            return self.patch_by_face[seed]
        level = self.levels[seed]
        faces = {seed}
        pending = [seed]
        while pending:
            for a, b in self.face_edges(pending.pop()):
                for other in self.edges[_edge(a, b)]:
                    if other not in faces and self.levels[other] == level:
                        faces.add(other)
                        pending.append(other)
        for face in faces:
            self.patch_by_face[face] = faces
        return faces

    def loops(self, patch):
        """Boundary of an oriented face patch, retaining the owning face of every edge."""
        key = min(patch)
        if key in self.loops_by_patch:
            return self.loops_by_patch[key]
        outgoing = {}
        for face in patch:
            for a, b in self.face_edges(face):
                if any(owner not in patch for owner in self.edges[_edge(a, b)]):
                    if a in outgoing:
                        return None
                    outgoing[a] = (b, face)
        pending = set(outgoing)
        loops = []
        for start in sorted(outgoing):
            if start not in pending:
                continue
            loop, owners = [], []
            vertex = start
            while vertex in pending:
                pending.remove(vertex)
                loop.append(vertex)
                vertex, owner = outgoing[vertex]
                owners.append(owner)
            if vertex != start or len(loop) < 3:
                return None
            loops.append((loop, owners))
        self.loops_by_patch[key] = loops
        return loops

    def contour(self, loop, face_ids):
        xyz = self.vertices[loop]
        xy = xyz[:, :2].tolist()
        signed_area = _signed_polygon_area(xy)
        # Use the signed polygon moment anchored at a boundary vertex to keep
        # small features well conditioned far from the asset origin.
        x0, y0 = xy[0]
        shifted = [(x-x0, y-y0) for x, y in xy]
        edges = list(zip(shifted, shifted[1:] + shifted[:1]))
        moments = [a[0]*b[1] - b[0]*a[1] for a, b in edges]
        centroid = None
        if signed_area:
            centroid = [origin + math.fsum((a[i]+b[i])*m for (a, b), m in zip(edges, moments)) / (6*signed_area)
                        for i, origin in enumerate((x0, y0))]
        return {"vertices_m": xyz.tolist(), "area_m2": abs(signed_area), "centroid_xy_m": centroid,
                "bounds_m": {"min": xyz.min(axis=0).tolist(), "max": xyz.max(axis=0).tolist()},
                "adjacent_face_ids": sorted(set(face_ids))}

    def follow(self, loop, face_ids, patch, top_z):
        opening = self.contour(loop, face_ids)
        rim = _edge_keys(loop)
        walls = set()
        pending = []
        for edge in rim:
            others = [f for f in self.edges[edge] if f not in patch]
            if len(others) != 1 or self.levels[others[0]] is not None:
                return "unresolved", {"opening": opening, "reason": "rim_without_descending_wall"}
            walls.add(others[0])
            pending.append(others[0])
        terminals = {}
        seen_rim = set()
        while pending:
            face = pending.pop()
            if np.max(self.vertices[self.faces[face], 2]) > top_z:
                return "unresolved", {"opening": opening, "reason": "wall_rises_above_rim"}
            for a, b in self.face_edges(face):
                edge = _edge(a, b)
                u, v = self.edges[edge]
                other = v if u == face else u
                if edge in rim:
                    seen_rim.add(edge)
                elif self.levels[other] is not None:
                    terminals[edge] = other
                elif other not in walls:
                    pending.append(other)
                    walls.add(other)
        details = {"opening": opening, "wall_face_ids": sorted(walls)}
        if seen_rim != rim or not terminals:
            return "unresolved", {**details, "reason": "missing_lower_boundary"}
        levels = {self.levels[f] for f in terminals.values()}
        if len(levels) != 1 or next(iter(levels)) >= top_z:
            return "unresolved", {**details, "reason": "multiple_or_non_descending_terminal_levels"}
        bottom_z = next(iter(levels))
        # One annular wall with exactly two vertex levels certifies a direct straight
        # or inclined transition. Multi-level walls can hide undercuts or branching.
        if any(self.vertices[v, 2] not in (top_z, bottom_z) for f in walls for v in self.faces[f]):
            return "unresolved", {**details, "reason": "multi_level_sidewall"}
        bottom_patch = self.horizontal_patch(next(iter(terminals.values())))
        bottom_loops = self.loops(bottom_patch)
        if not bottom_loops or not set(terminals.values()).issubset(bottom_patch):
            return "unresolved", {**details, "reason": "disconnected_terminal_patches"}
        matches = [(vertices, owners) for vertices, owners in bottom_loops if _edge_keys(vertices) == terminals.keys()]
        if len(matches) != 1:
            return "unresolved", {**details, "reason": "terminal_contour_differs_from_wall"}
        vertices, owners = matches[0]
        contour = self.contour(vertices, owners)
        details.update(depth_m=top_z-bottom_z)
        sign = _signed_polygon_area(self.vertices[vertices, :2].tolist())
        if self.up[owners[0]] > 0 and sign > 0 and len(bottom_loops) == 1:
            return "recesses", {**details, "floor_z_m": bottom_z, "floor": contour,
                                "floor_face_ids": sorted(bottom_patch)}
        # An inner loop of a downward-facing bottom patch is CCW when viewed from +Z.
        if self.up[owners[0]] < 0 and sign > 0 and len(bottom_loops) >= 2:
            # A downward annulus can also be the ceiling of an undercut chamber.
            # At the body's global minimum Z the exit opens directly into exterior air.
            if bottom_z == self.lowest_z:
                return "through_holes", {**details, "exit_z_m": bottom_z, "exit": contour}
            return "unresolved", {**details, "reason": "exterior_exit_not_certified"}
        return "unresolved", {**details, "reason": "terminal_not_a_simple_floor_or_exterior_exit"}


def _attach_boundary_leaves(recesses, surface, part, asset_ref, top_z):
    # Index the requested faces in a single pass over the persistent octree.
    # The face index establishes candidates only. Each witness must then satisfy
    # exact barycentric membership on the face and containment in the closed leaf.
    requests = []
    for feature in recesses:
        wall_faces = [f for f in feature["wall_face_ids"]
                      if sum(surface.vertices[v, 2] == top_z for v in surface.faces[f]) == 2]
        feature["boundary_leaves"] = {}
        requests.extend([(feature, "opening_wall", wall_faces), (feature, "floor", feature["floor_face_ids"])])
    wanted = {face for _, _, faces in requests for face in faces}
    if not wanted:
        return
    tree = part.get("octree", {})
    candidates = defaultdict(list)
    for node in tree.get("nodes", []):
        if node.get("state") == "boundary":
            for face in node.get("surface_refs", ()):
                if face in wanted:
                    candidates[face].append((node["depth"], node["morton"]))
    for feature, role, faces in requests:
        witness = {"status": "unresolved", "reason": "no_indexed_leaf_contains_sample"}
        for face in sorted(faces):
            triangle = surface.vertices[surface.faces[face]]
            weights = ([7 if z == top_z else 2 for z in triangle[:, 2]]
                       if role == "opening_wall" else [1, 1, 1])
            denominator = sum(weights)
            exact = [sum(Fraction(float(value)) * weight for value, weight in zip(coords, weights)) / denominator
                     for coords in triangle.T]
            for depth, key in candidates[face]:
                low, high = _cell_bounds(tree, depth, key)
                if all(Fraction(a) <= p <= Fraction(b) for a, p, b in zip(low, exact, high)):
                    witness = {"status": "verified", "asset_ref": asset_ref, "part_id": part["part_id"],
                               "depth": depth, "morton": key, "face_id": face,
                               "point_local_m": list(map(float, exact)), "bounds_m": {"min": list(low), "max": list(high)},
                               "barycentric_weights": weights, "barycentric_denominator": denominator,
                               "verification": "exact_face_barycentric_point_in_closed_leaf",
                               "candidate_only": False}
                    break
            if witness["status"] == "verified":
                break
        feature["boundary_leaves"][role] = witness


def analyze_surface_recesses(asset, source_bytes, part_id, *, top_z_m=None, triangle_budget=100_000):
    """Read features from a single outward closed shell, in its asset-local XY frame."""
    if type(triangle_budget) is not int or not 1 <= triangle_budget <= MAX_TRIANGLES:
        raise WorldError(f"triangle_budget must be in [1, {MAX_TRIANGLES}]")
    if top_z_m is not None and not finite_number(top_z_m):
        raise WorldError("top_z_m must be a finite asset-local height")
    part = next((p for p in asset["parts"] if p["part_id"] == part_id), None)
    if part is None:
        raise WorldError(f"unknown geometry part_id: {part_id}")
    native = asset.get("source", {}).get("format") == "angrid_native"
    result = {"asset_ref": asset["asset_ref"], "part_id": part_id, "coordinate_space": "asset_local",
              "up_axis": "Z", "unit": "m", "geometry_basis": "native_analytic_tessellation" if native
              else "hash_verified_source_triangles", "source_triangle_count": part["triangle_count"],
              "triangle_budget": triangle_budget, "triangles_examined": 0, "top_z_m": top_z_m,
              "complete": False, "top_faces": [], "outer_boundaries": [], "recesses": [],
              "through_holes": [], "unresolved": []}
    if part["triangle_count"] > triangle_budget:
        result["unresolved"].append({"reason": "triangle_budget_reached"})
        return result
    topology = part.get("solid_topology") or {}
    if (not part.get("closed_mesh") or not topology.get("volume_classifiable") or topology.get("shell_count") != 1
            or (not native and not any(s.get("orientation") == "outward" for s in topology.get("shells", [])))):
        result["unresolved"].append({"reason": "requires_single_certified_outward_closed_shell"})
        return result
    mesh = load_source_part_mesh(source_bytes, asset, part)
    if len(mesh.faces) != part["triangle_count"]:
        raise WorldError("surface triangle count differs from the recorded part")
    result["triangles_examined"] = len(mesh.faces)
    surface = _Surface(mesh)
    if any(len(owners) != 2 for owners in surface.edges.values()) or not mesh.is_winding_consistent:
        result["unresolved"].append({"reason": "non_manifold_or_inconsistent_edges"})
        return result
    mesh_top = float(mesh.bounds[1, 2])
    z = mesh_top if top_z_m is None else float(top_z_m)
    result["top_z_m"] = z
    top = {i for i, level in enumerate(surface.levels) if level == z and surface.up[i] > 0}
    if not top:
        result["unresolved"].append({"reason": "no_upward_horizontal_patch_at_requested_height"})
        return result
    result["top_faces"] = sorted(top)
    pending = set(top)
    for face in sorted(top):
        if face not in pending:
            continue
        patch = surface.horizontal_patch(face)
        pending.difference_update(patch)
        loops = surface.loops(patch)
        if not loops:
            result["unresolved"].append({"reason": "open_or_branched_top_patch", "top_face_ids": sorted(patch)})
            continue
        for loop, owners in loops:
            signed_area = _signed_polygon_area(surface.vertices[loop, :2].tolist())
            if signed_area < 0:
                kind, details = surface.follow(loop, owners, patch, z)
                opening = details.pop("opening")
                details.update(id=f"{part_id}:rim:{min(owners)}:{min(loop)}",
                               opening_loop_m=opening["vertices_m"],
                               entrance_center_m=[*opening["centroid_xy_m"], z],
                               opening_area_m2=opening["area_m2"], opening_bounds_m=opening["bounds_m"],
                               opening_face_ids=opening["adjacent_face_ids"])
                result[kind].append(details)
            elif signed_area > 0:
                result["outer_boundaries"].append(surface.contour(loop, owners))
            else:
                result["unresolved"].append({"reason": "zero_area_boundary", "top_face_ids": sorted(set(owners))})
    if z == mesh_top:
        # A shelf or groove open to an exterior side can have a lower floor
        # without any closed interior rim in the top patch.
        known_floors = {f for pocket in result["recesses"] for f in pocket["floor_face_ids"]}
        other_floors = [i for i, level in enumerate(surface.levels)
                        if level is not None and level < z and surface.up[i] > 0 and i not in known_floors]
        if other_floors:
            result["unresolved"].append({"reason": "lower_horizontal_patch_outside_classified_rims",
                                         "face_ids": other_floors})
    _attach_boundary_leaves(result["recesses"], surface, part, asset["asset_ref"], z)
    result["complete"] = not result["unresolved"]
    return result
