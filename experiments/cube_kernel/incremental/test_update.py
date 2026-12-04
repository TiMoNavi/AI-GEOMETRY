"""Compare updates with a barycentric halfspace oracle independent of the clipper."""

from fractions import Fraction
from itertools import combinations, product
from math import ceil, floor
import unittest

from experiments.cube_kernel.incremental.update import Grid, Snapshot


def intersection_vertices(triangle, lo, hi):
    """Enumerate vertices of its closed feasible polygon in barycentric (u,v)."""
    if any(max(p[k] for p in triangle) < lo[k] or min(p[k] for p in triangle) > hi[k]
           for k in range(3)):
        return []
    p, q, r = triangle
    e = [q[k] - p[k] for k in range(3)]
    f = [r[k] - p[k] for k in range(3)]
    # a*u+b*v <= c, including the triangle itself (u,v>=0 and u+v<=1).
    hs = [(-1, 0, 0), (0, -1, 0), (1, 1, 1)]
    for k in range(3):
        hs.extend(((e[k], f[k], hi[k] - p[k]), (-e[k], -f[k], p[k] - lo[k])))
    points = []
    for (a,b,c), (d,g,h) in combinations(hs, 2):
        determinant = a*g - b*d
        if determinant == 0:
            continue
        u = Fraction(c*g - b*h, determinant)
        v = Fraction(a*h - c*d, determinant)
        if all(x*u + y*v <= z for x,y,z in hs):
            points.append(tuple(p[k] + u*e[k] + v*f[k] for k in range(3)))
    return points


Q = Fraction
SHAPE = ((Q(1,4), Q(1,4), Q(1,3)), (Q(15,4), Q(1,4), Q(1,3)),
         (Q(1,4), Q(7,4), Q(1,3)))
ROTATED = (SHAPE[0], SHAPE[1], (Q(15,4), Q(7,4), Q(1,3)))
STATIC = ((Q(13,2), Q(13,2), Q(13,2)), (7, Q(13,2), Q(13,2)), (7, 7, Q(13,2)))


class UpdateOracleTests(unittest.TestCase):
    # Unit finest cells; a second test translates and rescales the fixtures.
    grid = Grid(origin=(0, 0, 0), size=8, depth=3, brick_bits=1)

    def check_snapshot(self, snap, triangles, *, origin=(0, 0, 0), pitch=1):
        boundary = set()
        for xyz in product(range(8), repeat=3):
            lo = [origin[k] + xyz[k]*pitch for k in range(3)]
            hi = [v+pitch for v in lo]
            vertices = {i:intersection_vertices(t, lo, hi) for i,t in triangles.items()}
            refs = tuple(sorted(i for i,points in vertices.items() if points))
            leaf = snap.leaf(xyz)
            self.assertEqual((leaf.state, leaf.face_ids), ("boundary" if refs else "unknown", refs), xyz)
            codes = []
            if refs:
                boundary.add(xyz)
                for k in range(3):
                    v = [(p[k]-lo[k])*255 / pitch for i in refs for p in vertices[i]]
                    codes.extend([floor(min(v)), ceil(max(v))])
            self.assertEqual(leaf.codes, bytes(codes), xyz)
        for depth in range(3):
            width = 8 >> depth
            for coord in product(range(1<<depth), repeat=3):
                addr = sum(((coord[k]>>j)&1) << (3*j+k) for k,j in product(range(3),range(depth)))
                count = sum(all(x[k]//width == coord[k] for k in range(3)) for x in boundary)
                expected_mask = (4 if count else 0) | (8 if count < width**3 else 0)
                summary = snap.summary(depth, addr)
                self.assertEqual((summary.boundary_count, summary.state_mask), (count, expected_mask))
        return boundary

    def test_same_aabb_shape_and_source_id_changes(self):
        source = {7:SHAPE, 91:STATIC}
        base, _ = Snapshot.build(self.grid, source)
        both, _ = base.edit({8:SHAPE})
        rotated, _ = both.edit({7:None, 8:ROTATED})
        self.check_snapshot(base, source)
        old_boundary = self.check_snapshot(both, {**source, 8:SHAPE})
        new_boundary = self.check_snapshot(rotated, {8:ROTATED, 91:STATIC})
        self.assertTrue(any(both.leaf(k).codes != rotated.leaf(k).codes for k in old_boundary & new_boundary))
        # The single occupied remote brick must be physically shared.
        key, = [k for k,brick in base.bricks.items() if (6,6,6) in brick]
        self.assertIs(base.bricks[key], rotated.bricks[key])

    def test_coincident_faces_rekey_without_any_material_or_extent_change(self):
        base, _ = Snapshot.build(self.grid, {9:SHAPE, 2:SHAPE})
        rekeyed, _ = base.edit({2:None, 6:SHAPE})
        for xyz in self.check_snapshot(rekeyed, {6:SHAPE, 9:SHAPE}):
            a, b = base.leaf(xyz), rekeyed.leaf(xyz)
            self.assertEqual(a.codes,b.codes)
            self.assertEqual(a.face_ids,(2,9))
            self.assertEqual(b.face_ids,(6,9))
        self.check_snapshot(base, {9:SHAPE, 2:SHAPE})

    def test_move_across_bricks_and_query_old_snapshot(self):
        old, _ = Snapshot.build(self.grid, {0:SHAPE})
        shifted = tuple(tuple(x + (3 if k == 2 else 0) for k,x in enumerate(p)) for p in SHAPE)
        moved, _ = old.edit({0:shifted})
        new_cells = self.check_snapshot(moved, {0:shifted})
        old_cells = self.check_snapshot(old, {0:SHAPE})
        self.assertEqual(set(old.query_plane(2,Q(1,3))),old_cells)
        self.assertEqual(set(moved.query_plane(2,Q(1,3))),set())
        self.assertEqual(set(moved.query_plane(2,Q(10,3))),new_cells)

    def test_source_revision_survives_quantization_alias(self):
        # Both heights fall strictly between the same two byte-code planes.
        prev = tuple((x, y, Q(1,2)) for x,y,_ in SHAPE)
        next_tri = tuple((x, y, z+Q(1,10000)) for x,y,z in prev)
        old, _ = Snapshot.build(self.grid, {6:prev})
        new, _ = old.edit({6:next_tri})
        old_cells = self.check_snapshot(old,{6:prev})
        new_cells = self.check_snapshot(new,{6:next_tri})
        self.assertEqual(old_cells,new_cells)
        self.assertTrue(all(old.leaf(k) == new.leaf(k) for k in old_cells))
        self.assertEqual(old.triangles[6], prev)
        self.assertEqual(new.triangles[6], next_tri)

    def test_closed_brick_faces_and_root_corner(self):
        wall = ((2,0,0),(2,3,0),(2,0,3))
        tangent = ((8,8,8),(9,8,8),(8,9,8))
        external = ((9,9,9),(10,9,9),(9,10,9))
        base, _ = Snapshot.build(self.grid,{3:wall,4:tangent,5:external})
        covered = self.check_snapshot(base,{3:wall,4:tangent,5:external})
        self.assertTrue({(1,0,0),(2,0,0),(7,7,7)} <= covered)
        self.assertEqual(base.leaf((7,7,7)).codes, bytes([255]*6))
        removed, _ = base.edit({3:None,4:external,5:None})
        self.assertEqual(self.check_snapshot(removed,{4:external}),set())
        self.assertEqual(self.check_snapshot(base,{3:wall,4:tangent,5:external}),covered)

    def test_shifted_fractional_grid(self):
        origin, pitch = (Q(-5,7),Q(1,3),Q(8,5)), Q(2,3)
        def place(tri):
            return tuple(tuple(origin[k] + p[k]*pitch for k in range(3)) for p in tri)
        grid = Grid(origin=origin, size=8*pitch, depth=3, brick_bits=1)
        old, _ = Snapshot.build(grid,{12:place(SHAPE)})
        current, _ = old.edit({12:place(ROTATED)})
        self.check_snapshot(current,{12:place(ROTATED)},origin=origin,pitch=pitch)
        self.check_snapshot(old,{12:place(SHAPE)},origin=origin,pitch=pitch)


if __name__ == "__main__":
    unittest.main()
