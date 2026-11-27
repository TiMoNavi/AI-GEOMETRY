"""Read-only continuous rotation checks against versioned source triangles."""

from functools import cached_property
import math

import numpy as np
import shapely
from shapely.geometry import MultiPoint, Point, Polygon

from .adaptive import IndexedAsset, octree_parts
from .angular_contact import UnresolvedRotation, convex_rotation_intervals, merge_intervals
from .geometry_footprint import _frame, _xyz
from .geometry_point import _coverage
from .importers.surface_patches import clip_triangle_to_box
from .rotation import inverse_axes, rotate_vector
from .source_mesh import load_source_part_mesh
from .swept_cells import refine_swept_candidates
from .voxel_assets import _cell_bounds
from .world import WorldError, finite_number


def part_selection(value, label):
    if not isinstance(value, list) or not 1 <= len(value) <= 16:
        raise WorldError(f"{label} must select 1 to 16 entity/part pairs")
    keys = []
    for item in value:
        if (not isinstance(item, dict) or set(item) != {"entity_id", "part_id"}
                or not all(isinstance(v, str) and v for v in item.values())):
            raise WorldError(f"{label} requires entity_id and part_id for each member")
        keys.append((item["entity_id"], item["part_id"]))
    if len(set(keys)) != len(keys):
        raise WorldError(f"{label} contains a duplicate member")
    return keys


def _projection(triangles):
    polygons = shapely.polygons(triangles[:, :, :2])
    return shapely.union_all(polygons[shapely.area(polygons) > 0])


class _Body:
    def __init__(self, entry, frame, pivot):
        entity, self.asset, self.part, source = entry
        self.label = {"entity_id": entity["id"], "part_id": self.part["part_id"],
                      "asset_ref": self.asset["asset_ref"]}
        mesh = load_source_part_mesh(source, self.asset, self.part)
        inverse = inverse_axes(entity.get("rotation_axes", (1, 2, 3)))
        local_frame = np.array([rotate_vector(inverse, row) for row in frame])
        local_shift = np.array(rotate_vector(inverse, np.asarray(entity["translation_m"]) - pivot))
        self.local_axis = local_frame[2]
        self.local_frame = local_frame
        self.local_triangles = mesh.vertices[mesh.faces]
        self.local_shift = local_shift
        vertices = (mesh.vertices + local_shift) @ local_frame.T
        if not np.isfinite(vertices).all():
            raise WorldError("source exceeds finite rotation coordinates")
        self.triangles = vertices[mesh.faces]
        self.hull = MultiPoint(vertices[:, :2]).convex_hull
        # An oblique orthonormal basis involves rounded dot products. Enclose
        # its projected hull by an outward square at each vertex and reserve
        # definitive narrow-phase contacts for signed coordinate-axis frames.
        self.oblique = not np.all(np.isin(local_frame, (-1., 0., 1.)))
        self.frame_guard = 0.
        if self.oblique:
            scale = max(np.abs(mesh.vertices).max(), np.abs(entity["translation_m"]).max(),
                        np.abs(pivot).max(), np.abs(local_shift).max(), np.abs(vertices).max())
            self.frame_guard = 128 * math.ulp(scale)
            offsets = np.array([[-1, -1], [1, -1], [1, 1], [-1, 1]]) * self.frame_guard
            corners = np.asarray(shapely.get_coordinates(self.hull))
            self.hull = MultiPoint((corners[:, None] + offsets).reshape(-1, 2)).convex_hull
        self.low, self.high = float(vertices[:, 2].min()), float(vertices[:, 2].max())
        self.outer_radius = float(np.linalg.norm(vertices[:, :2], axis=1).max()) + 2 * self.frame_guard
        self.traversal = {"visited_nodes": 0, "pruned_nodes": 0, "boundary_leaves": 0,
                          "clip_tests": 0, "projected_leaf_patches": 0, "witness_cells": [],
                          "source_fallback": False, "coverage_basis": None}

    @cached_property
    def footprint(self):
        return _projection(self.triangles)

    @cached_property
    def prism(self):
        # A closed solid with identical filled caps and zero projected area
        # on every other face is an extrusion across this full axial span.
        heights = self.triangles[:, :, 2]
        bottom, top = (np.all(heights == h, axis=1) for h in (self.low, self.high))
        if not bottom.any() or not top.any() or self.low == self.high:
            return False
        return (_projection(self.triangles[~(bottom | top)]).is_empty
                and _projection(self.triangles[bottom]).equals(self.footprint)
                and _projection(self.triangles[top]).equals(self.footprint))

    def slab_witness(self, low, high):
        """Prove an inner witness using source surfaces inside the opposite body's open slab."""
        _, tree, read = next(octree_parts(self.asset, self.part["part_id"]))
        covered = (self.part.get("indexed_surface_face_count", 0) if isinstance(self.asset, IndexedAsset)
                   else len({i for n in tree["nodes"] for i in n.get("surface_refs", ())}))
        # Only signed axis permutations reach this narrow phase. Work in the
        # part's local frame so leaf planes coincide at every stored depth.
        axis = int(np.argmax(np.abs(self.local_axis)))
        sign = self.local_axis[axis]
        local_low, local_high = sorted(sign * h - self.local_shift[axis] for h in (low, high))
        # A surface exactly on a cap cannot prove positive-volume overlap.
        scale = max(abs(local_low), abs(local_high), abs(low), abs(high), abs(self.local_shift[axis]))
        inset = 8 * math.ulp(scale)
        local_low += inset
        local_high -= inset
        if _coverage(self.part, covered) == "conservative_complete":
            patches = []
            pending = [(0, 0)]
            # A large mesh can reuse the full-triangle witness once exact
            # per-leaf clipping has consumed its work allowance.
            clip_limit = self.traversal["clip_tests"] + 16384
            while pending and self.traversal["clip_tests"] < clip_limit:
                depth, morton = pending.pop()
                self.traversal["visited_nodes"] += 1
                a, b = np.asarray(_cell_bounds(tree, depth, morton))
                a[axis] = max(a[axis], local_low)
                b[axis] = min(b[axis], local_high)
                if b[axis] <= a[axis]:
                    self.traversal["pruned_nodes"] += 1
                    continue
                node = read(depth, morton)
                if node is None:
                    continue
                if "child_mask" in node:
                    pending.extend((depth + 1, (morton << 3) | i) for i in range(8)
                                   if node["child_mask"] & (1 << i))
                elif node.get("state") == "boundary":
                    self.traversal["boundary_leaves"] += 1
                    sample = None
                    for fid in node.get("surface_refs", ()):
                        if self.traversal["clip_tests"] >= clip_limit:
                            break
                        self.traversal["clip_tests"] += 1
                        patch = clip_triangle_to_box(self.local_triangles[fid], a, b)
                        if patch is None or patch["dimension"] != 2:
                            continue
                        points = (np.asarray(patch["vertices_m"]) + self.local_shift) @ self.local_frame.T
                        polygon = Polygon(points[:, :2])
                        if polygon.area > 0 and polygon.is_valid:
                            patches.append(polygon)
                            self.traversal["projected_leaf_patches"] += 1
                            sample = fid
                    if sample is not None and len(self.traversal["witness_cells"]) < 3:
                        self.traversal["witness_cells"].append({"depth": depth, "morton": morton,
                                                                "source_face_id": sample})
            if patches and shapely.union_all(patches).equals(self.footprint):
                self.traversal["coverage_basis"] = "clipped_leaf_surfaces"
                return True
        # Independent conservative fallback for legacy indices, clipped-rounding
        # seams or exhausted budgets. No missing patch gets filled by tolerance.
        self.traversal["source_fallback"] = True
        heights = self.triangles[:, :, 2]
        inside = np.all((low < heights) & (heights < high), axis=1)
        complete = _projection(self.triangles[inside]).equals(self.footprint)
        if complete:
            self.traversal["coverage_basis"] = "whole_source_triangles_in_open_slab"
        return complete


def _records(intervals):
    return [{"start_deg": lo, "end_deg": hi, "include_start": left, "include_end": right}
            for lo, hi, left, right in intervals]


def _material_witness(moving, fixed):
    for body in (moving, fixed):
        if body.oblique:
            raise UnresolvedRotation("oblique_projection_roundoff_enclosure")
        if not body.part.get("solid_topology", {}).get("volume_classifiable"):
            raise UnresolvedRotation("solid_topology_uncertified")
        if not body.hull.equals(body.footprint):
            raise UnresolvedRotation("nonconvex_projected_region")
    if moving.prism and fixed.prism:
        return "both_full_prisms"
    if moving.prism and fixed.slab_witness(moving.low, moving.high):
        return "moving_prism_and_obstacle_surface_coverage"
    if fixed.prism and moving.slab_witness(fixed.low, fixed.high):
        return "obstacle_prism_and_moving_surface_coverage"
    raise UnresolvedRotation("no_complete_axial_material_witness")


def _solve_pair(moving, fixed, angle_range, reference, budget, evidence, cell_pair_budget, min_interval_deg):
    bottom, top = max(moving.low, fixed.low), min(moving.high, fixed.high)
    evidence["axial_ranges_m"] = [[body.low, body.high] for body in (moving, fixed)]
    if bottom - top > moving.frame_guard + fixed.frame_guard:
        evidence["method"] = "disjoint_axial_ranges"
        return [], [], []
    origin = Point(0, 0)
    hulls = []
    radial = []
    for body in (moving, fixed):
        # Include every projected vertex, even from an edge-on open face.
        hull = body.hull
        hulls.append(hull)
        radial.append([origin.distance(hull), body.outer_radius])
    evidence["radial_bounds_m"] = radial
    # The inner bound uses the entire convex hull, so it is safe even for
    # nonconvex geometry. Preserve near equality for the contact solver.
    radial_guard = 64 * math.ulp(max(r[1] for r in radial))
    if max(r[0] for r in radial) - min(r[1] for r in radial) > radial_guard:
        evidence["method"] = "disjoint_radial_bounds"
        return [], [], []
    if any(hull.geom_type != "Polygon" for hull in hulls):
        raise UnresolvedRotation("degenerate_projected_hull")
    contact, overlap, count = convex_rotation_intervals(*hulls, angle_range, reference, budget)
    evidence["events_checked_in_quadrants"] = count
    if not contact:
        evidence["method"] = "disjoint_swept_projected_hulls"
        return [], [], []
    try:
        evidence["height_witness"] = _material_witness(moving, fixed)
    except UnresolvedRotation as exc:
        candidates, stats = refine_swept_candidates(moving, fixed, contact, reference, cell_pair_budget,
                                                     min_interval_deg)
        evidence.update(method="swept_material_cells" if "cell_pair_tests" in stats
                        else "swept_projected_hull_candidates", cell_refinement=stats)
        if candidates:
            evidence["stop_reason"] = str(exc)
        return [], [], merge_intervals(candidates)
    evidence["method"] = "continuous_convex_separating_axes"
    return contact, overlap if top > bottom else [], []


def check_rotation(moving_entries, fixed_entries, *, pivot_m, axis, angle_range_deg,
                   reference_angle_deg=0, feature_budget=512, cell_pair_budget=4096, min_interval_deg=0.25):
    if (not isinstance(angle_range_deg, (list, tuple)) or len(angle_range_deg) != 2
            or not all(finite_number(a) and abs(a) <= 36000 for a in angle_range_deg)
            or not 0 <= angle_range_deg[1] - angle_range_deg[0] <= 360):
        raise WorldError("angle_range_deg must increase through at most one turn within ±36000 degrees")
    if not finite_number(reference_angle_deg) or abs(reference_angle_deg) > 36000:
        raise WorldError("reference_angle_deg must be finite within ±36000 degrees")
    if type(feature_budget) is not int or not 1 <= feature_budget <= 4096:
        raise WorldError("feature_budget must be in 1..4096 per pair")
    if type(cell_pair_budget) is not int or not 0 <= cell_pair_budget <= 50000:
        raise WorldError("cell_pair_budget must be in 0..50000 per pair")
    if not finite_number(min_interval_deg) or not 0 < min_interval_deg <= 360:
        raise WorldError("min_interval_deg must be positive and at most 360")
    normal, basis = _frame(axis)
    frame = np.vstack((basis, normal))
    pivot = _xyz(pivot_m, "pivot_m")
    moving = [_Body(e, frame, pivot) for e in moving_entries]
    fixed = [_Body(e, frame, pivot) for e in fixed_entries]
    reports, contacts, overlaps, unresolved = [], [], [], []
    full_range = [(*angle_range_deg, True, True)]
    for a in moving:
        for b in fixed:
            evidence = {"moving": a.label, "obstacle": b.label}
            try:
                contact, overlap, pending = _solve_pair(a, b, angle_range_deg, reference_angle_deg,
                                                        feature_budget, evidence, cell_pair_budget, min_interval_deg)
            except UnresolvedRotation as exc:
                evidence["stop_reason"] = str(exc)
                contact, overlap, pending = [], [], full_range
            contacts.extend(contact)
            overlaps.extend(overlap)
            unresolved.extend(pending)
            evidence.update(complete=not pending, contact_intervals_deg=_records(contact),
                            overlap_intervals_deg=_records(overlap), unresolved_intervals_deg=_records(pending))
            reports.append(evidence)
    contacts = merge_intervals(contacts)
    unresolved = merge_intervals(unresolved)
    first_known = contacts and (not unresolved or contacts[0][0] <= unresolved[0][0])
    return {"complete": not unresolved, "angle_range_deg": list(angle_range_deg),
            "pivot_m": pivot.tolist(), "axis": normal.tolist(), "reference_angle_deg": reference_angle_deg,
            "first_contact_deg": contacts[0][0] if first_known else None,
            "contact_intervals_deg": _records(contacts), "overlap_intervals_deg": _records(merge_intervals(overlaps)),
            "unresolved_intervals_deg": _records(unresolved), "pairs": reports,
            "surface_traversal": [{**body.label, **body.traversal} for body in moving + fixed]}
