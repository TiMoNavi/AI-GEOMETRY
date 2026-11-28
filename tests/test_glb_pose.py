from base64 import b64decode
from hashlib import sha256
from io import BytesIO
import json
import struct
from unittest import TestCase

import numpy as np
import trimesh

from angrid.geometry.io.glb_pose import export_posed_glb
from angrid.geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP
from angrid.core.errors import WorldError


def model():
    # Two independently positioned roots carry the same triangle, one via a child.
    triangle = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 0, 1)
    scene = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [0, 2, 3]}],
             "nodes": [{"name": "assembly", "children": [1], "translation": [0, 1, 3]},
                       {"name": "child", "mesh": 0, "translation": [1, 0, 0]},
                       {"name": "second", "mesh": 0, "translation": [0, 0, 2]},
                       {"name": "fixed", "mesh": 0}],
             "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
             "buffers": [{"byteLength": len(triangle)}],
             "accessors": [{"bufferView": 0, "componentType": 5126, "count": 3, "type": "VEC3",
                            "min": [0, 0, 0], "max": [1, 0, 1]}],
             "bufferViews": [{"buffer": 0, "byteLength": len(triangle)}]}
    encoded = json.dumps(scene).encode()
    encoded += b" " * (-len(encoded) % 4)
    chunks = (struct.pack("<I4s", len(encoded), b"JSON") + encoded
              + struct.pack("<I4s", len(triangle), b"BIN\x00") + triangle)
    data = struct.pack("<4sII", b"glTF", 2, len(chunks) + 12) + chunks
    return {"asset_ref": "fixture", "source": {"format": "glTF 2.0 binary", "sha256": sha256(data).hexdigest()}}, data


class GlbPoseTests(TestCase):
    def test_selected_subtrees_receive_one_rigid_motion_in_source_z_up(self):
        asset, original = model()
        before = trimesh.load_scene(BytesIO(original), file_type="glb", process=False)
        for axis, direction in zip("xyz", np.eye(3)):
            receipt = export_posed_glb(asset, original, ["second", "assembly"], [1, 2, 3], axis, 41, [2, -3, 4])
            payload = b64decode(receipt["content_base64"])
            self.assertEqual(receipt["sha256"], sha256(payload).hexdigest())
            self.assertEqual(original[20+struct.unpack_from("<I", original, 12)[0]:],
                             payload[20+struct.unpack_from("<I", payload, 12)[0]:])
            after = trimesh.load_scene(BytesIO(payload), file_type="glb", process=False)
            expected = trimesh.transformations.rotation_matrix(np.deg2rad(41), direction, [1, 2, 3])
            expected[:3, 3] += [2, -3, 4]
            np.testing.assert_allclose(receipt["transform_m"], expected, atol=1e-14)
            for node in ("second", "child", "fixed"):
                initial = GLTF_Y_UP_TO_Z_UP @ before.graph[node][0]
                placed = GLTF_Y_UP_TO_Z_UP @ after.graph[node][0]
                np.testing.assert_allclose(placed, initial if node == "fixed" else expected @ initial, atol=1e-14)

    def test_reject_child_selection_and_wrong_source_digest(self):
        asset, source = model()
        with self.assertRaisesRegex(WorldError, "one root"):
            export_posed_glb(asset, source, ["child"], [0]*3, "z", 30, [0]*3)
        with self.assertRaisesRegex(WorldError, "hash-verified"):
            export_posed_glb(asset, source + b"x", ["assembly"], [0]*3, "z", 30, [0]*3)
