from copy import deepcopy
import math
import unittest

import shapely
import trimesh

from angrid.geometry.queries.geometry_footprint import measure_projection, project_surface, projection_containment
from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.geometry.assets.native_geometry import generate_plate_asset, set_plate_hole
from angrid.geometry.assets.voxel_assets import _asset_digest
from angrid.core.errors import WorldError


class GeometryFootprintTests(unittest.TestCase):
    def test_selected_component_and_faces_separate_an_occluding_surface(self):
        from angrid.geometry.queries.geometry_components import analyze_connected_components

        first = trimesh.creation.box(extents=[1, 1, 1])
        second = first.copy()
        second.apply_translation([0, 0, 3])
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.util.concatenate([first, second]), node_name="merged")
        source = scene.export(file_type="glb")
        asset = voxelize_glb(source, .5)
        components = analyze_connected_components(asset, source, "merged")["components"]
        self.assertEqual(len(components), 2)
        name = components[0]["component_id"]
        faces = analyze_connected_components(asset, source, "merged", component_id=name)["selected_component"]["face_ids"]
        args = {"part_ids": ["merged"]}
        whole = measure_projection(asset, source, **args)
        chosen = measure_projection(asset, source, component_ids=[name], **args)
        by_face = measure_projection(asset, source, face_ids=faces, **args)
        self.assertEqual(whole["projected_area_m2"], 2)
        self.assertEqual(chosen["projected_area_m2"], 1)
        self.assertEqual(chosen["covered_regions"], by_face["covered_regions"])
        self.assertEqual(chosen["selected_source_triangle_count"], len(faces))
        for bad in ({"component_ids": [name], "face_ids": faces}, {"component_ids": ["missing"]},
                    {"face_ids": [len(faces) * 2]}, {"face_ids": [True]}, {"face_ids": []}):
            with self.subTest(bad=bad), self.assertRaises(WorldError):
                measure_projection(asset, source, **args, **bad)

    def test_multipart_occlusion_and_clipping_in_world_coordinates(self):
        scene = trimesh.Scene()
        for name, offset in (("lower", [0, 0, 0]), ("upper", [1, 4, 0])):
            box = trimesh.creation.box(extents=[2, 1, 2])
            box.apply_translation(offset)
            scene.add_geometry(box, node_name=name)
        source = scene.export(file_type="glb")
        asset = voxelize_glb(source, .5, preserve_origin=True)
        # Import maps glTF Y to world Z. Both squares overlap in XY despite
        # their vertical separation. A quarter turn puts the long union along Y.
        pose = {"rotation_axes": [-2, 1, 3], "translation_m": [4, -2, 0]}
        full = measure_projection(asset, source, **pose)
        self.assertEqual(full["projected_area_m2"], 6)
        self.assertEqual(full["covered_regions"][0]["bounds_uv_m"], {"min": [3, -3], "max": [5, 0]})
        self.assertIsNone(full["uncovered_area_m2"])
        partial = measure_projection(asset, source, **pose, clip_polygon_uv_m=[
            [4, -4], [6, -4], [6, -1], [4, -1]])
        self.assertEqual(partial["projected_area_m2"], 2)
        self.assertEqual(partial["uncovered_area_m2"], 4)
        self.assertTrue(partial["uncovered_regions"][0]["touches_domain_boundary"])
        self.assertEqual(measure_projection(asset, source, part_ids=["upper"])["projected_area_m2"], 4)

    def test_subcell_hole_interiors_and_open_to_edge_complement(self):
        plate = generate_plate_asset()
        width = plate["voxel_size_m"] / 2
        plate = set_plate_hole(plate, width_m=width)
        size = plate["bounds_m"]["max"][0]
        frame = [[0, 0], [size, 0], [size, size], [0, size]]
        whole = measure_projection(plate, b"", clip_polygon_uv_m=frame)
        self.assertEqual(whole["projected_area_m2"], size**2 - width**2)
        self.assertEqual(len(whole["covered_regions"][0]["holes_uv_m"]), 1)
        self.assertFalse(whole["uncovered_regions"][0]["touches_domain_boundary"])
        # Cropping across the opening makes a three-sided notch on the domain edge.
        half = [[0, 0], [size / 2, 0], [size / 2, size], [0, size]]
        cropped = measure_projection(plate, b"", clip_polygon_uv_m=half)
        self.assertEqual(cropped["uncovered_area_m2"], width**2 / 2)
        self.assertTrue(cropped["uncovered_regions"][0]["touches_domain_boundary"])
        self.assertGreater(cropped["traversal"]["octree_cells_pruned"], 0)

    def test_large_translation_requires_a_uv_origin_that_can_resolve_the_outline(self):
        plate = generate_plate_asset()
        far = 1e16
        pose = {"translation_m": [far, far, 0]}
        frame = [[far - 2, far - 2], [far + 2, far - 2],
                 [far + 2, far + 2], [far - 2, far + 2]]
        collapsed_clip = [[far, far], [far + .125, far], [far, far + .125]]
        for domain in (None, frame, collapsed_clip):
            with self.subTest(domain=domain), self.assertRaisesRegex(WorldError, "plane_point_m"):
                measure_projection(plate, b"", **pose, clip_polygon_uv_m=domain)
        pose["plane_point_m"] = [far, far, 0]
        full = measure_projection(plate, b"", **pose)
        self.assertEqual(full["projected_area_m2"], .125**2)
        self.assertEqual(full["covered_regions"][0]["bounds_uv_m"],
                         {"min": [0, 0], "max": [.125, .125]})
        half = measure_projection(plate, b"", **pose, clip_polygon_uv_m=[
            [0, 0], [.0625, 0], [.0625, .125], [0, .125]])
        self.assertEqual(half["projected_area_m2"], .0625 * .125)

    def test_tilted_projection_measures_a_non_axis_aligned_silhouette(self):
        box = generate_plate_asset(width_m=2, depth_m=3, thickness_m=4, voxel_size_m=1)
        result = measure_projection(box, b"", plane_normal=[1, 1, 1])
        self.assertAlmostEqual(result["projected_area_m2"], (6 + 8 + 12) / math.sqrt(3))
        self.assertEqual(len(result["covered_regions"]), 1)
        self.assertEqual(result["covered_regions"][0]["holes_uv_m"], [])

    def test_edge_on_open_surface_and_legacy_unverified_index(self):
        mesh = trimesh.Trimesh(vertices=[[0, 0, 0], [2, 0, 0], [0, 2, 0]],
                               faces=[[0, 1, 2]], process=False)
        source = trimesh.Scene(mesh).export(file_type="glb")
        asset = voxelize_glb(source, .5, preserve_origin=True)
        self.assertEqual(measure_projection(asset, source)["projected_area_m2"], 0)
        old = deepcopy(asset)
        evidence = old["parts"][0]["surface_evidence"]
        evidence["method"] = "voxel_subdivision_vertex_hits_v1"
        evidence.pop("candidate_coverage")
        old["asset_ref"] = _asset_digest(old)
        domain = [[0, 0], [1, 0], [1, 1], [0, 1]]
        result = measure_projection(old, source, plane_normal=[0, -1, 0], clip_polygon_uv_m=domain)
        self.assertEqual(result["projected_area_m2"], 1)
        self.assertEqual(result["traversal"]["parts_using_source_fallback"], 1)
        with self.assertRaisesRegex(WorldError, "source model bytes"):
            measure_projection(old, b"corrupt")

    def test_input_errors_and_empty_domain_intersection(self):
        plate = generate_plate_asset()
        invalid = [
            {"part_ids": ["unknown"]}, {"part_ids": []}, {"part_ids": ["plate", "plate"]},
            {"plane_normal": [0, 0, 0]}, {"plane_normal": [True, 0, 0]},
            {"clip_polygon_uv_m": [[0, 0], [2, 2], [0, 2], [2, 0]]},
        ]
        for arguments in invalid:
            with self.subTest(**arguments), self.assertRaises(WorldError):
                measure_projection(plate, b"", **arguments)
        outside = measure_projection(plate, b"", clip_polygon_uv_m=[[2, 2], [3, 2], [2, 3]])
        self.assertEqual(outside["projected_area_m2"], 0)
        self.assertEqual(outside["covered_regions"], [])
        self.assertEqual(outside["uncovered_area_m2"], .5)
        self.assertEqual(outside["traversal"]["source_triangles_projected"], 0)

    def test_outside_witness_when_rim_vertices_or_representative_point_are_covered(self):
        region = shapely.box(-1, -1, 1, 1)
        line = shapely.LineString([(-1, 0), (1, 0)])
        center = shapely.Point(0, 0)
        for subject, support in (
            (region, center),
            (line, shapely.MultiPoint([(-1, 0), (0, 0), (1, 0)])),
            (region, shapely.union_all([region.boundary, center])),
        ):
            with self.subTest(subject=subject, support=support):
                report = projection_containment(subject, support)
                self.assertFalse(report["contained"])
                point = shapely.Point(report["outside_witness_uv_m"])
                self.assertTrue(subject.covers(point))
                self.assertFalse(support.covers(point))

    def test_edge_on_triangle_protrudes_without_adding_projected_area(self):
        scene = trimesh.Scene()
        scene.add_geometry(trimesh.creation.box(extents=[2, 1, 2]), node_name="support")
        fin = trimesh.Trimesh(vertices=[[0, 0, 0], [2, 0, 0], [0, 1, 0]],
                              faces=[[0, 1, 2]], process=False)
        scene.add_geometry(fin, node_name="fin")
        source = scene.export(file_type="glb")
        asset = voxelize_glb(source, .5, preserve_origin=True)
        support, _, _ = project_surface(asset, source, part_ids=["support"])
        combined, _, _ = project_surface(asset, source)
        report = projection_containment(combined, support)
        self.assertFalse(report["contained"])
        self.assertEqual(report["outside_area_m2"], 0)
        x, y = report["outside_witness_uv_m"]
        self.assertGreater(x, 1)
        self.assertLessEqual(x, 2)
        self.assertEqual(y, 0)
