import math
from fractions import Fraction
import unittest
from unittest.mock import patch

from shapely.geometry import Polygon, box
import trimesh

from angrid.geometry.motion.angular_contact import UnresolvedRotation, _quadrant, convex_rotation_intervals
from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.motion.rotation_sweep import check_rotation
from angrid.protocol.tools import tool_definitions
from angrid.core.world import read_json


class RotationSweepTests(unittest.TestCase):
    def test_unrepresentably_close_features_only_block_distinct_contact_boundaries(self):
        # With t = tan(angle/2), these half-planes change sign at t = a and b.
        # The roots are distinct rationals whose angles round to the same binary64.
        a = Fraction(1, 2)
        b = a + Fraction(1, 2**72)
        above_a = (-a / 2, Fraction(1, 2), -a / 2)
        below_b = (b / 2, Fraction(-1, 2), b / 2)
        always_inside = (Fraction(0), Fraction(0), Fraction(1))
        contact, overlap, _ = _quadrant([[above_a, below_b, always_inside]], 0, 0)
        self.assertEqual(contact, [(0., 90., True, True)])
        self.assertEqual(overlap, contact)
        with self.assertRaisesRegex(UnresolvedRotation, "angular_roots_below_output_precision"):
            _quadrant([[above_a], [below_b]], 0, 0)

    def test_indexed_official_door_measures_hinge_and_certifies_both_layouts(self):
        from experiments.contest.contest_door_clearance import C_NODES, SOURCE, call

        session = Session(read_json(EMPTY_WORLD))
        self.addCleanup(session.close)
        imported = call(session, "import_model", source_path=SOURCE, part_ids=C_NODES, voxel_size_m=.1)
        call(session, "instantiate_geometry_asset", asset_ref=imported["asset_ref"], entity_id="room",
             translation_m=[0, 0, 0], base_version=session.world["version"])
        call(session, "geometry-extract-part", entity_id="room", part_id="C040", new_entity_id="chair",
             base_version=session.world["version"])
        original = session.head
        from angrid.geometry.assets.adaptive import octree_parts
        from angrid.geometry.assets.voxel_assets import _coverage

        asset = session._store.indexed_asset(imported["asset_ref"], session._lock, include_surface=True)
        by_id = {}
        for part in asset["parts"]:
            name = part["part_id"]
            if name not in ("C001", "C012", "C040"):
                continue
            _, _, read = next(octree_parts(asset, name))
            pending, face_ids = [(0, 0)], set()
            while pending and len(face_ids) < part["triangle_count"]:
                depth, morton = pending.pop()
                node = read(depth, morton)
                face_ids.update(node.get("surface_refs", ()))
                pending.extend((depth+1, 8*morton+i) for i in range(8) if node.get("child_mask", 0) & (1 << i))
            self.assertEqual(_coverage(part, len(face_ids)), "conservative_complete")
            points = asset.read_surface_faces(name, sorted(face_ids)).reshape(-1, 3)
            by_id[name] = {"min": points.min(axis=0).tolist(), "max": points.max(axis=0).tolist()}
        floor = by_id["C001"]
        chair_bounds = by_id["C040"]
        handle_bounds = by_id["C012"]
        handle = [(lo + hi) / 2 for lo, hi in zip(handle_bounds["min"][:2], handle_bounds["max"][:2])]
        center = [(lo + hi) / 2 for lo, hi in zip(chair_bounds["min"][:2], chair_bounds["max"][:2])]
        target = [floor["min"][0] + .55, floor["min"][1] + .95]
        call(session, "translate", ids=["chair"], unit="m", delta=[target[0]-center[0], target[1]-center[1], 0],
             base_version=session.world["version"])

        with patch.object(session._store, "surface_bytes", side_effect=AssertionError("unexpected source read")):
            section = call(session, "geometry-measure-section", entity_id="room", part_id="C011",
                           plane_point_m=[0, 0, floor["max"][2]+.44], plane_normal=[0, 0, 1],
                           surface_policy="indexed_only")
            self.assertTrue(section["complete_for_section"])
            contour, = section["contours"]
            corners = list(Polygon([p[:2] for p in contour["points_m"]]).simplify(1e-9).exterior.coords)
            self.assertEqual(len(corners), 5)
            edges = sorted((math.dist(a, b), [(x+y)/2 for x, y in zip(a, b)]) for a, b in zip(corners, corners[1:]))
            latch, hinge = sorted((midpoint for _, midpoint in edges[:2]), key=lambda p: math.dist(handle, p))
            angle = math.degrees(math.atan2(latch[0]-hinge[0], latch[1]-hinge[1]))
            self.assertAlmostEqual(angle, 65, places=3)
            sweep = dict(moving=[{"entity_id": "room", "part_id": part} for part in ("C011", "C012")],
                         obstacles=[{"entity_id": "chair", "part_id": "C040"}], axis=[0, 0, -1],
                         pivot_m=[*hinge, floor["max"][2]], angle_range_deg=[0, 90],
                         reference_angle_deg=angle, surface_policy="indexed_only")
            clear = call(session, "motion-check-rotation", **sweep, step=original)
            self.assertTrue(clear["complete"])
            self.assertIsNone(clear["first_contact_deg"])
            self.assertEqual(clear["indexed_faces_read"], 0)
            hit = call(session, "motion-check-rotation", **sweep)
            self.assertTrue(hit["complete"], hit["pairs"])
            self.assertAlmostEqual(hit["first_contact_deg"], 20.90761, places=4)
            interval, = hit["overlap_intervals_deg"]
            self.assertAlmostEqual(interval["end_deg"], 77.18326, places=4)
            self.assertFalse(interval["include_start"] or interval["include_end"])
            self.assertEqual(hit["indexed_faces_read"], hit["geometry_reads"]["indexed_surface_face_reads"])
            self.assertGreaterEqual(hit["indexed_faces_read"], 188)
            self.assertEqual(hit["geometry_reads"]["source_scene_decodes"], 0)
            self.assertEqual(hit["pairs"][1]["contact_intervals_deg"], [])
            chair = hit["surface_traversal"][-1]
            self.assertGreater(chair["projected_leaf_patches"], 0)
            self.assertFalse(chair["source_fallback"])
            for limit in ({"feature_budget": 1}, {"max_faces": 11}):
                limited = call(session, "motion-check-rotation", **sweep, **limit)
                self.assertFalse(limited["complete"])
                self.assertIsNone(limited["first_contact_deg"])
                self.assertEqual(limited["unresolved_intervals_deg"], [
                    {"start_deg": 0, "end_deg": 90, "include_start": True, "include_end": True}])

    def test_empty_channel_inside_projected_hull_is_cleared_by_occupied_cells(self):
        walls = []
        for x in (-2, 2):
            wall = trimesh.creation.box(extents=[.5, 1, 1])
            wall.apply_translation([x, 0, 0])
            walls.append(wall)
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.util.concatenate(walls), node_name="walls")
        scene.add_geometry(trimesh.creation.box(extents=[.3, .5, .3]), node_name="probe")
        blob = scene.export(file_type="glb")
        asset = voxelize_glb(blob, .25, preserve_origin=True)
        entries = {p["part_id"]: ({"id": "fixture", "translation_m": [0, 0, 0]}, asset, p, blob)
                   for p in asset["parts"]}
        result = check_rotation([entries["probe"]], [entries["walls"]], axis=[0, 0, 1],
                                pivot_m=[0, 0, 0], angle_range_deg=[-45, 45])
        self.assertTrue(result["complete"])
        self.assertIsNone(result["first_contact_deg"])
        self.assertEqual(result["pairs"][0]["method"], "swept_material_cells")
        self.assertGreater(result["pairs"][0]["cell_refinement"]["cell_pair_tests"], 1)

    def test_height_witness_decodes_actual_clipped_faces_not_whole_boundary_cells(self):
        cap = trimesh.creation.box(extents=[2, .25, 1])
        high = trimesh.creation.box(extents=[.5, .25, .5])
        high.apply_translation([0, 2, 0])
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.util.concatenate((cap, high)), node_name="obstacle")
        scene.add_geometry(trimesh.creation.box(extents=[1, 1, 1]), node_name="moving")
        blob = scene.export(file_type="glb")
        asset = voxelize_glb(blob, .5, preserve_origin=True)
        entries = {p["part_id"]: ({"id": "fixture", "translation_m": [0, 0, 0]}, asset, p, blob)
                   for p in asset["parts"]}
        result = check_rotation([entries["moving"]], [entries["obstacle"]], axis=[0, 0, 1],
                                pivot_m=[0, 0, 0], angle_range_deg=[0, 90])
        self.assertTrue(result["complete"])
        self.assertEqual(result["first_contact_deg"], 0)
        evidence = result["surface_traversal"][1]
        self.assertEqual(evidence["coverage_basis"], "clipped_leaf_surfaces")
        self.assertTrue(evidence["witness_cells"])
        self.assertGreater(evidence["projected_leaf_patches"], 0)
        self.assertFalse(evidence["source_fallback"])

    def test_isolated_tangent_near_miss_and_narrow_crossing(self):
        # One corner at radius five touches a supporting vertical edge only
        # when the (4,3) radius points along X. Distances differ by one ULP.
        mover = box(0, 0, 4, 3)
        touch = -math.degrees(math.atan2(3, 4))
        for distance, expected in [(math.nextafter(5, math.inf), "clear"), (5, "tangent"),
                                   (math.nextafter(5, 0), "penetration")]:
            with self.subTest(expected=expected):
                contact, overlap, _ = convex_rotation_intervals(
                    mover, box(distance, -1, 6, 1), [-90, 0], 0, 64)
                if expected == "clear":
                    self.assertEqual((contact, overlap), ([], []))
                elif expected == "tangent":
                    self.assertAlmostEqual(contact[0][0], touch)
                    self.assertEqual(contact[0], [contact[0][0], contact[0][0], True, True])
                    self.assertEqual(overlap, [])
                else:
                    self.assertLess(overlap[0][0], touch)
                    self.assertGreater(overlap[0][1], touch)
                    self.assertLess(overlap[0][1] - overlap[0][0], .00001)
                    self.assertEqual(overlap[0][2:], [False, False])

    def test_clipped_domain_and_multiple_intervals_across_charts(self):
        moving, fixed = box(-2, -.1, 2, .1), box(1.5, -.1, 2, .1)
        contact, overlap, _ = convex_rotation_intervals(moving, fixed, [0, 360], 0, 32)
        self.assertEqual(len(overlap), 3)
        self.assertEqual(overlap[0][0], 0)
        self.assertEqual(overlap[-1][1], 360)
        self.assertTrue(overlap[0][2] and overlap[-1][3])
        self.assertEqual(overlap[1][2:], [False, False])
        self.assertEqual(contact[1][2:], [True, True])
        zero = convex_rotation_intervals(moving, fixed, [180, 180], 180, 32)
        self.assertEqual(zero[:2], ([[180, 180, True, True]], [[180, 180, True, True]]))

    def test_public_native_group_history_and_uncertain_result(self):
        definition = next(t for t in tool_definitions() if t["name"] == "motion-check-rotation")
        self.assertEqual(definition["octree_usage"], "conditional")
        self.assertTrue(definition["annotations"]["readOnlyHint"])
        session = Session(read_json(EMPTY_WORLD))
        self.addCleanup(session.close)

        def call(name, **args):
            receipt = session.invoke(name, args, expected_revision=session.revision)
            self.assertEqual(receipt["status"], "ok", receipt)
            return receipt["result"]

        ref = call("geometry-create-plate", width_m=1, depth_m=1, thickness_m=.25,
                   voxel_size_m=.25)["asset_ref"]
        for name, height in (("mover", 0), ("other_mover", 2), ("static", .25)):
            call("instantiate_geometry_asset", base_version=session.world["version"], asset_ref=ref,
                 entity_id=name, translation_m=[0, 0, height])
        def member(name):
            return {"entity_id": name, "part_id": "plate"}

        args = dict(moving=[member("mover"), member("other_mover")], obstacles=[member("static")],
                    pivot_m=[0, 0, 0], axis=[0, 0, -2], angle_range_deg=[0, 90], reference_angle_deg=90)
        original = session.head
        touching = call("motion-check-rotation", **args)
        self.assertTrue(touching["complete"])
        self.assertEqual(touching["first_contact_deg"], 0)
        self.assertEqual(touching["overlap_intervals_deg"], [])
        self.assertEqual(touching["pairs"][1]["method"], "disjoint_axial_ranges")
        self.assertEqual(session.head, original)
        call("translate", ids=["static"], base_version=session.world["version"], unit="m", delta=[0, 0, -.125])
        overlapping = call("motion-check-rotation", **args)
        self.assertTrue(overlapping["overlap_intervals_deg"])
        self.assertEqual(call("motion-check-rotation", **args, step=original), touching)
        unresolved = call("motion-check-rotation", **args, feature_budget=2)
        self.assertFalse(unresolved["complete"])
        self.assertIsNone(unresolved["first_contact_deg"])
        self.assertEqual(unresolved["unresolved_intervals_deg"][0]["end_deg"], 90)
        self.assertEqual(unresolved["pairs"][0]["stop_reason"], "feature_budget_exhausted")
        call("geometry-edit-plate-hole", entity_id="static", width_m=.5, base_version=session.world["version"])
        holed = call("motion-check-rotation", **args)
        self.assertFalse(holed["complete"])
        self.assertEqual(holed["pairs"][0]["stop_reason"], "nonconvex_projected_region")

    def test_nonprismatic_hulls_prove_clear_subranges(self):
        tetrahedron = trimesh.convex.convex_hull([[2, 0, 0], [3, 0, 0], [2, 1, 0], [2, 0, 1]])
        source = trimesh.Scene(tetrahedron).export(file_type="glb")
        asset = voxelize_glb(source, .5, preserve_origin=True)
        def entry(name):
            return ({"id": name, "translation_m": [0, 0, 0]}, asset, asset["parts"][0], source)

        def sweep(domain, axis):
            return check_rotation([entry("a")], [entry("b")], axis=axis, pivot_m=[0, 0, 0],
                                  angle_range_deg=domain)

        candidates = sweep([0, 180], [0, 0, 1])
        self.assertFalse(candidates["complete"])
        self.assertEqual(candidates["contact_intervals_deg"], [])
        pending, = candidates["unresolved_intervals_deg"]
        self.assertEqual(pending["start_deg"], 0.)
        self.assertGreater(pending["end_deg"], 0.)
        self.assertLess(pending["end_deg"], 90.)
        self.assertEqual(candidates["pairs"][0]["stop_reason"], "no_complete_axial_material_witness")
        excluded = sweep([90, 180], [0, 0, 1])
        self.assertTrue(excluded["complete"])
        self.assertEqual(excluded["pairs"][0]["method"], "disjoint_swept_projected_hulls")
        oblique = sweep([0, 1], [0, .001, 1])
        self.assertFalse(oblique["complete"])
        self.assertTrue(oblique["unresolved_intervals_deg"])

    def test_edge_on_open_face_participates_in_outer_hull(self):
        # The far triangle has area in the XY projection. The near triangle
        # is edge-on, and reaches the mover at its initial pose.
        scene = trimesh.Scene()
        mover = trimesh.creation.box(extents=[1, 1, 1])
        mover.apply_translation([2.5, .5, .5])
        scene.add_geometry(mover, node_name="moving")
        sheet = trimesh.Trimesh(vertices=[[8, 0, 0], [9, 0, 0], [8, 0, 1],
                                          [2.5, 0, 0], [2.5, 1, 0], [2.5, 1, 1]],
                                faces=[[0, 1, 2], [3, 4, 5]], process=False)
        scene.add_geometry(sheet, node_name="sheets")
        source = scene.export(file_type="glb")
        asset = voxelize_glb(source, 1, preserve_origin=True)
        entries = {p["part_id"]: ({"id": "test", "translation_m": [0, 0, 0]}, asset, p, source)
                   for p in asset["parts"]}
        result = check_rotation([entries["moving"]], [entries["sheets"]], axis=[0, 0, 1],
                                pivot_m=[0, 0, 0], angle_range_deg=[0, 90])
        self.assertEqual(result["unresolved_intervals_deg"][0]["start_deg"], 0.)
        self.assertEqual(result["pairs"][0]["stop_reason"], "solid_topology_uncertified")
