from base64 import b64decode
from copy import deepcopy
import math
import struct
import unittest
import zlib

from angrid.visualization.render import VIEW_NAMES, render_views
from angrid.core.world import cell_corner_m
from angrid.application.session import Session


def scene(*positions):
    return {"format_version": 1, "parent_version": None, "version": 0, "up_axis": "Z",
            "unit": "m", "cell_size_m": 1,
            "entities": [{"id": f"cube-{i}", "geometry_version": 0, "local_cell": [0, 0, 0],
                          "translation_m": list(position)} for i, position in enumerate(positions)]}


def decode(image):
    """Read indexed PNG, check its chunks and inflate the actual pixel rows."""
    png = b64decode(image["data"], validate=True)
    assert image["mime_type"] == "image/png" and png[:8] == b"\x89PNG\r\n\x1a\n"
    chunks = {}
    pos = 8
    while pos < len(png):
        size, tag = struct.unpack_from(">I4s", png, pos)
        payload = png[pos + 8:pos + 8 + size]
        assert struct.unpack_from(">I", png, pos + 8 + size)[0] == zlib.crc32(tag + payload)
        chunks[tag] = chunks.get(tag, b"") + payload
        pos += size + 12
    w, h, bits, color, compression, filtering, interlace = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    assert (w, h, bits, color, compression, filtering, interlace) == (image["width"], image["height"], 8, 3, 0, 0, 0)
    assert pos == len(png) and chunks[b"IEND"] == b"" and len(chunks[b"PLTE"]) == 24
    raw = zlib.decompress(chunks[b"IDAT"])
    assert len(raw) == h * (w + 1) and raw[::w + 1] == bytes(h)
    return [raw[y * (w + 1) + 1:(y + 1) * (w + 1)] for y in range(h)]


class RenderTests(unittest.TestCase):
    def test_sheet_uses_one_scale_and_labels_each_panel(self):
        world = scene((0, 0, 0), (0, 0, 1), (30, 0, 0))
        views = ["front", "top", "right", "back"]
        args = dict(entity_ids={"cube-0", "cube-1"}, layout="sheet")
        sheet, = render_views(world, [], views, 128, 100, **args)
        rows = decode(sheet)
        self.assertEqual(sheet["width"], 3 * 128)
        self.assertEqual([p["view"] for p in sheet["panels"]], views)
        for panel in sheet["panels"]:
            x, y = panel["x"], panel["y"]
            self.assertEqual(panel["camera"]["center_m"], [.5, .5, 1.])
            self.assertEqual(panel["camera"]["meters_per_pixel"], sheet["meters_per_pixel"])
            self.assertIn(1, b"".join(row[x:x + 128] for row in rows[y + 100:y + 119]))
        def silhouette(panel):
            x, y = panel["x"], panel["y"]
            return sum(any(row[x:x + 128]) for row in rows[y:y + 100])
        self.assertEqual(silhouette(sheet["panels"][0]), 2 * silhouette(sheet["panels"][1]))

    def test_isolated_part_historical_camera_and_invalid_targets(self):
        session = Session(scene())
        self.addCleanup(session.close)
        def call(name, **args):
            result = session.invoke(name, args, expected_revision=session.revision)
            self.assertEqual(result["status"], "ok", result.get("error"))
            return result["result"]
        chair = call("generate_chair_asset")["asset_ref"]
        call("instantiate_geometry_asset", base_version=0, entity_id="chair", asset_ref=chair, translation_m=[1, 2, 3])
        call("instantiate_geometry_asset", base_version=1, entity_id="other", asset_ref=chair, translation_m=[30, 0, 0])
        call("geometry-create-assembly", base_version=2, entity_id="group", translation_m=[10, 0, 0])
        call("geometry-reparent-entity", base_version=3, entity_id="chair", parent_id="group", keep_world=True)
        args = dict(layout="sheet", width=64, height=64, views=["front", "top"], entity_id="chair")
        part = call("capture_view", **args, part_id="seat")
        whole = call("capture_view", **args)
        group = call("capture_view", **{**args, "entity_id": "group"})
        self.assertEqual(group["images"], whole["images"])
        self.assertLess(part["images"][0]["meters_per_pixel"], whole["images"][0]["meters_per_pixel"])
        self.assertEqual(part["target"]["part_id"], "seat")
        call("translate", base_version=4, ids=["group"], delta=[3, 0, 0], unit="m")
        moved = call("capture_view", **args, part_id="seat")
        self.assertEqual(moved["images"][0]["data"], part["images"][0]["data"])
        before, after = (r["images"][0]["panels"][0]["camera"]["center_m"] for r in (part, moved))
        self.assertAlmostEqual(after[0] - before[0], 3)
        self.assertEqual(call("capture_view", **args, part_id="seat", step=4), part)
        for target in ({"part_id": "seat"}, {"entity_id": "chair", "part_id": "missing"},
                       {"entity_id": "other", "step": 1}, {"entity_id": "group", "part_id": "seat"}):
            reply = session.invoke("capture_view", {**target, "layout": "sheet", "width": 64, "height": 64})
            self.assertEqual(reply.get("error_code"), "invalid_arguments", target)

    def test_rotated_cube_top_view_has_rigid_square_silhouette(self):
        world = scene((3, 2, 1))
        world["format_version"] = 5
        angle = math.radians(35)
        co, si = math.cos(angle), math.sin(angle)
        world["entities"][0]["rotation_axes"] = [[co, -si, 0], [si, co, 0], [0, 0, 1]]
        world["entities"][0]["local_cell"] = [2, 3, 4]
        top, = render_views(world, [], ["top"], 96, 96)
        rows = decode(top)
        self.assertEqual(rows[12][12], 0)
        self.assertEqual(rows[48][48], 4)
        self.assertAlmostEqual(top["camera"]["center_m"][0], 3 + 2.5 * co - 3.5 * si)
        self.assertAlmostEqual(top["camera"]["center_m"][1], 2 + 2.5 * si + 3.5 * co)
        area = sum(value > 0 for row in rows for value in row) * top["camera"]["meters_per_pixel"] ** 2
        self.assertAlmostEqual(area, 1., delta=.02)

    def test_empty(self):
        images = render_views(scene(), [], ["isometric", "front"], 64, 89)
        self.assertEqual([i["view"] for i in images], ["isometric", "front"])
        for image in images:
            self.assertEqual(decode(image), [bytes(64)] * 89)
            self.assertEqual(image["camera"]["center_m"], [0, 0, 0])
            self.assertGreater(image["camera"]["meters_per_pixel"], 0)

    def test_directions_selection_and_input_preservation(self):
        world = scene((0, 0, 0), (0.25, -0.125, 0.5))
        world["entities"][1]["local_cell"] = [3, 2, 4]
        selection = ["cube-1"]
        original = deepcopy((world, selection))
        # World +X/+Y/+Z displacement looks left on back/left/bottom and up in all 7 views.
        looks_left = {"back", "left", "bottom"}
        directions = {"front": [0, 1, 0], "back": [0, -1, 0], "left": [1, 0, 0],
                      "right": [-1, 0, 0], "top": [0, 0, -1], "bottom": [0, 0, 1]}
        for image in render_views(world, selection, VIEW_NAMES, 130, 96):
            view, camera, rows = image["view"], image["camera"], decode(image)
            with self.subTest(view=view):
                if view in directions:
                    self.assertEqual(camera["view_direction"], directions[view])
                    self.assertEqual(camera["up"], [0, 1, 0] if view in ("top", "bottom") else [0, 0, 1])
                else:
                    for got, expected in zip(camera["view_direction"], [-1, 1, -1]):
                        self.assertAlmostEqual(got, expected / math.sqrt(3))
                positions = []
                for selected in (False, True):
                    pixels = [(x, y) for y, row in enumerate(rows) for x, value in enumerate(row)
                              if value > 1 and (value >= 5) == selected]
                    self.assertTrue(pixels)
                    positions.append([sum(v) / len(v) for v in zip(*pixels)])
                (x, y), (x1, y1) = positions
                self.assertEqual(x1 < x, view in looks_left)
                self.assertLess(y1, y)
                self.assertIn(1, b"".join(rows))
                self.assertTrue(all(row[0] == row[-1] == 0 for row in rows))
                self.assertFalse(any(rows[0] + rows[-1]))
                # The centre of each cube projects near its measured filled-pixel centroid.
                for entity, observed in zip(world["entities"], positions):
                    rel = [v + 0.5 - c for v, c in zip(cell_corner_m(world, entity), camera["center_m"])]
                    for axis, extent, sign, value in zip(("right", "up"), (130, 96), (1, -1), observed):
                        projected = sum(a * b for a, b in zip(rel, camera[axis]))
                        pixel = extent / 2 + sign * projected / camera["meters_per_pixel"] - 0.5
                        self.assertAlmostEqual(pixel, value, delta=1)
        self.assertEqual((world, selection), original)

    def test_opaque_near_cube_hides_rear_selection(self):
        world = scene((0, -2, 0), (0, 2, 0))
        normal, selected = (render_views(world, ids, ["front", "back"], 99, 75)
                            for ids in ([], ["cube-1"]))
        self.assertEqual(normal[0]["data"], selected[0]["data"])
        self.assertNotEqual(normal[1]["data"], selected[1]["data"])
        self.assertEqual(decode(selected[0])[37][49], 3)
        self.assertEqual(decode(selected[1])[37][49], 6)
        world["entities"].reverse()
        self.assertEqual(selected, render_views(world, ["cube-1"], ["front", "back"], 99, 75))

    def test_three_visible_faces_and_internal_cell_edges(self):
        iso = render_views(scene((0, 0, 0)), [], ["isometric"], 97, 83)[0]
        self.assertEqual(set(b"".join(decode(iso))), {0, 1, 2, 3, 4})
        pair = render_views(scene((0, 0, 0), (1, 0, 0)), [], ["front"], 100, 78)[0]
        row = decode(pair)[39]
        self.assertEqual((row[25], row[49], row[50], row[75]), (3, 1, 1, 3))

    def test_intersecting_cubes_have_per_pixel_visibility(self):
        world = scene((0, 0, 0), (0.45, 0.32, 0.14))
        image = render_views(world, ["cube-0"], ["isometric"], 80, 72)[0]
        camera = image["camera"]
        towards = [-v for v in camera["view_direction"]]
        checked = 0
        for y, row in enumerate(decode(image)):
            for x, color in enumerate(row):
                if color <= 1:  # Edge ink covers pixels beside a visible face boundary.
                    continue
                u = (x + 0.5 - 40) * camera["meters_per_pixel"]
                v = (36 - y - 0.5) * camera["meters_per_pixel"]
                origin = [c + u * r + v * t for c, r, t in zip(camera["center_m"], camera["right"], camera["up"])]
                # Intersect the pixel ray with all three coordinate slabs of each cube.
                hits = []
                for i, entity in enumerate(world["entities"]):
                    slabs = [sorted(((lo - p) / d, (lo + 1 - p) / d))
                             for lo, p, d in zip(cell_corner_m(world, entity), origin, towards)]
                    depth, axis = min((far, axis) for axis, (_, far) in enumerate(slabs))
                    if max(near for near, _ in slabs) <= depth:
                        hits.append((depth, 2 + axis + (3 if i == 0 else 0)))
                self.assertEqual(max(hits)[1], color)
                checked += 1
        self.assertGreater(checked, 1000)
