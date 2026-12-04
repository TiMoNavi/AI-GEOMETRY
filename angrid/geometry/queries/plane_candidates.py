"""Conservative source-face cover of a plane in a part-local octree."""

from fractions import Fraction
import math

from ..assets.adaptive import IndexedAsset, octree_parts
from ..assets.voxel_assets import _decode_morton
from ...core.rotation import IDENTITY, inverse_axes, is_lattice_rotation, rotate_vector, valid_axes
from ...core.errors import WorldError
from ...core.validation import finite_number


def prepare_axis_face_ranges(mesh, world_axis, rotation_axes, translation_m):
    """Index one coordinate of every source face for a series of parallel cuts."""
    import numpy as np

    signed_axis = rotation_axes[world_axis]
    local_axis = abs(signed_axis) - 1
    coordinates = np.asarray(mesh.vertices)[:, local_axis]
    if signed_axis < 0:
        coordinates = -coordinates
    # Use the same rotated first-face vertex as the exact section kernel. Taking
    # differences here preserves small features even beside a large translation.
    origin = float(coordinates[mesh.faces[0, 0]])
    face_offsets = (coordinates - origin)[mesh.faces]
    minimum = face_offsets.min(axis=1)
    maximum = face_offsets.max(axis=1)
    world_origin = Fraction(origin) + Fraction(translation_m[world_axis])

    def candidates(plane_point_m, tolerance_m):
        try:
            offset = float(world_origin - Fraction(plane_point_m[world_axis]))
        except OverflowError as error:
            raise WorldError("section plane distance exceeds the supported finite metre range") from error
        # With an exact axis normal these sums are the kernel's signed distances
        # up to an overall sign. Keep both boundaries of its tolerance slab.
        return np.flatnonzero((minimum + offset <= tolerance_m) &
                              (maximum + offset >= -tolerance_m)).tolist()

    return candidates


def _radial_box_test(tree, shell, padding):
    """Conservative squared-distance test on the exact integer lattice of the local tree."""
    origin = [Fraction(a) - Fraction(b) for a, b in zip(tree["origin_m"], shell["center_m"])]
    inner = max(0, Fraction(shell["inner_radius_m"]) - padding)
    outer = Fraction(shell["outer_radius_m"]) + padding
    finest = Fraction(tree["root_size_m"]) / (1 << tree["max_depth"])
    scale = max(value.denominator for value in (*origin, inner, outer, finest))
    offsets = [int(value * scale) for value in origin]
    widths = [int(finest * scale) << (tree["max_depth"] - d) for d in range(tree["max_depth"] + 1)]
    inner2, outer2 = int(inner * scale) ** 2, int(outer * scale) ** 2

    def disjoint(depth, morton):
        width = widths[depth]
        near2 = far2 = 0
        for coord, offset in zip(_decode_morton(morton, depth), offsets):
            lo = offset + coord * width
            hi = lo + width
            near2 += max(0, lo, -hi) ** 2
            far2 += max(-lo, hi) ** 2
        return near2 > outer2 or far2 < inner2

    return disjoint


def plane_face_candidates(asset, part, plane_point_m, plane_normal, *, tolerance_m=1e-9,
                          translation_m=(0, 0, 0), rotation_axes=IDENTITY, record_cut_cells=False,
                          use_prismatic_profile=False, use_section_bvh=False):
    """Return sorted face IDs or None when the saved index lacks complete coverage."""
    stats = {"search_method": "direct", "visited_nodes": 0}
    if (part.get("surface_evidence") or {}).get("candidate_coverage") != "conservative":
        return None, stats
    if isinstance(asset, IndexedAsset):
        face_count = part.get("indexed_surface_face_count")
    else:
        face_count = len({f for n in part["octree"]["nodes"] for f in n.get("surface_refs", ())})
    if face_count != part["triangle_count"]:
        return None, stats

    vectors = (plane_point_m, plane_normal, translation_m)
    if any(not isinstance(v, (tuple, list)) or len(v) != 3 or not all(map(finite_number, v))
           for v in vectors):
        raise WorldError("plane coordinates, normal and translation must contain three finite numbers")
    if not any(plane_normal):
        raise WorldError("plane_normal must be non-zero")
    if not valid_axes(rotation_axes):
        raise WorldError("rotation_axes must specify a proper rotation")
    if not finite_number(tolerance_m) or tolerance_m <= 0:
        raise WorldError("tolerance_m must be positive and finite")

    _, tree, read = next(octree_parts(asset, part["part_id"]))
    world_normal = tuple(map(Fraction, plane_normal))
    normal = rotate_vector(inverse_axes(rotation_axes), world_normal)
    norm1 = sum(map(abs, normal))
    width = Fraction(tree["root_size_m"])
    # Form the offset before rounding. A far-away plane anchor or world translation
    # may cancel entirely in an oblique plane's normal direction.
    minimum = sum(n * Fraction(origin) for n, origin in zip(normal, tree["origin_m"]))
    offset = sum(n * (Fraction(shift) - Fraction(anchor))
                 for n, shift, anchor in zip(world_normal, translation_m, plane_point_m))
    minimum += offset
    minimum += width * sum(min(n, 0) for n in normal)
    # Tolerance is measured along a unit normal. Its L1 upper bound only enlarges
    # the search slab. Pad for rounded cell bounds, rebasing and the narrow phase.
    source_transform = asset.get("source", {}).get("source_to_asset", [])
    scale = max(tree["root_size_m"], *map(abs, tree["origin_m"]), *map(abs, source_transform[3:12:4]))
    guard = norm1 * (Fraction(tolerance_m) + 32 * Fraction(math.ulp(scale)))
    if use_prismatic_profile and not record_cut_cells and "prismatic_profile" in part:
        from ..io.prismatic_profile import profile_section_candidates

        ids = profile_section_candidates(part["prismatic_profile"], normal, offset, guard, part["bounds_m"])
        if ids is not None:
            return ids, {"search_method": "prismatic_profile", "visited_nodes": 0,
                         "section_coverage_basis": "verified_prismatic_cap_slab_exclusion"}
    elif (use_section_bvh and not record_cut_cells and isinstance(asset, IndexedAsset)
          and is_lattice_rotation(rotation_axes) and sum(bool(n) for n in world_normal) == 1
          and minimum <= guard and minimum + width * norm1 >= -guard):
        axis = next(i for i, n in enumerate(world_normal) if n)
        signed_axis = rotation_axes[axis]
        origin = rotate_vector(rotation_axes, tree["origin_m"])[axis]
        plane = Fraction(plane_point_m[axis]) - Fraction(translation_m[axis])
        # Canonicalize the same geometric cut across posed instances and flipped normals.
        local_plane = (abs(signed_axis), plane if signed_axis > 0 else -plane)
        bvh = asset.read_section_bvh(part["part_id"], local_plane)
        if bvh is not None:
            try:
                plane_offset = float(Fraction(origin) - plane)
            except OverflowError as error:
                raise WorldError("section plane distance exceeds the supported finite metre range") from error
            ids, tests = bvh.axis_slab_faces(signed_axis, origin, plane_offset, tolerance_m)
            return ids, {"search_method": "source_bvh_axis", "visited_nodes": 0, "bvh_node_tests": tests,
                         "section_coverage_basis": "source_bvh_axis_slab"}
    # Moving from a parent projection minimum to a child minimum only adds
    # contributions from high octants on positive axes and low ones on negative axes.
    octant_steps = [sum(abs(n) for axis, n in enumerate(normal)
                        if bool(octant & (1 << axis)) == (n > 0)) for octant in range(8)]
    child_offsets = [[step * (width / (1 << depth)) for step in octant_steps]
                     for depth in range(tree["max_depth"] + 1)]
    spans = [norm1 * width / (1 << depth) for depth in range(tree["max_depth"] + 1)]

    seen_faces = set()
    cut_cells = {}
    stats["search_method"] = "octree"
    radial_disjoint = None
    if part.get("radial_bounds"):
        radial_disjoint = _radial_box_test(tree, part["radial_bounds"], 4 * guard / norm1)
        stats["radial_pruned_nodes"] = 0
    pending = [(0, 0, minimum)]
    while pending:
        depth, morton, low = pending.pop()
        if low > guard or low + spans[depth] < -guard:
            continue
        if radial_disjoint is not None and radial_disjoint(depth, morton):
            stats["radial_pruned_nodes"] += 1
            continue
        node = read(depth, morton)
        if node is None:
            raise WorldError(f"missing indexed octree node in {part['part_id']}")
        stats["visited_nodes"] += 1
        if "child_mask" in node:
            for octant in range(8):
                if node["child_mask"] & (1 << octant):
                    pending.append((depth + 1, morton * 8 + octant,
                                    low + child_offsets[depth + 1][octant]))
        elif node.get("state") == "boundary":
            seen_faces.update(node["surface_refs"])
            if record_cut_cells and node["surface_refs"]:
                # LIFO visits descending Morton addresses within each level.
                runs = cut_cells.setdefault(depth, [])
                if runs and morton + 1 == runs[-1][0]:
                    runs[-1][0] = morton
                else:
                    runs.append([morton, morton])
    if record_cut_cells:
        stats["candidate_cell_ranges"] = [
            {"depth": d, "inclusive_morton_ranges": list(reversed(cut_cells[d]))} for d in sorted(cut_cells)]
    return sorted(seen_faces), stats
