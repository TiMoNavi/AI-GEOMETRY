from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np
import trimesh

from experiments.contest.anonymous_scene import PART, prepare
from experiments.contest.verify_room_predictions import check_prediction_digest


class AnonymousSceneTest(unittest.TestCase):
    def test_frozen_prediction_digest_tracks_exact_and_crlf_checkouts(self):
        lf = b'{\n  "id": "N04"\n}\n'
        crlf = lf.replace(b"\n", b"\r\n")
        for raw in (lf, crlf):
            digest = sha256(raw).hexdigest()
            self.assertEqual(check_prediction_digest(raw, digest),
                             {"prediction_sha256": digest, "checkout_sha256": digest, "digest_match": "exact_bytes"})
        digest = sha256(lf).hexdigest()
        self.assertEqual(check_prediction_digest(crlf, digest),
                         {"prediction_sha256": digest, "checkout_sha256": sha256(crlf).hexdigest(),
                          "digest_match": "crlf_checkout_of_lf"})
        for changed in (crlf.replace(b"N04", b"N05"), crlf.replace(b"\r\n", b"\n", 1),
                        crlf.replace(b"\r\n", b"\r", 1), crlf + b" ", crlf[:-2]):
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, "digest"):
                check_prediction_digest(changed, digest)

    def test_face_provenance_survives_baking_and_shuffling_without_leaking_metadata(self):
        source = trimesh.Scene()
        for index, marker in enumerate(["hidden_a", "hidden_b"]):
            mesh = trimesh.creation.box(extents=[1, 1, 1])
            mesh.metadata["hint"] = "hidden_role"
            mesh.visual.face_colors = [20, 160, 40, 255]
            transform = trimesh.transformations.translation_matrix([index + 1, 3, 4])
            source.add_geometry(mesh, node_name=marker, geom_name=marker, transform=transform)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "private.glb"
            path.write_bytes(source.export(file_type="glb"))
            raw, key = prepare(path, "", 8)

        observed = trimesh.load_scene(BytesIO(raw), file_type="glb", process=False)
        self.assertEqual(observed.graph.nodes_geometry, [PART])
        self.assertEqual(len(observed.geometry[PART].vertices), 12)
        self.assertNotIn(b"hidden_", raw)
        self.assertNotIn(b"COLOR_0", raw)
        self.assertEqual(len(set(map(tuple, key["face_owner"]))), 24)
        original = trimesh.load_scene(BytesIO(source.export(file_type="glb")), file_type="glb", process=False)
        for face, (node, local_face) in zip(observed.geometry[PART].triangles, key["face_owner"], strict=True):
            transform, name = original.graph[node]
            world = trimesh.transform_points(original.geometry[name].triangles[local_face], transform)
            np.testing.assert_array_equal(face, world)


if __name__ == "__main__":
    unittest.main()
