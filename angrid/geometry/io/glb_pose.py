"""Export the source GLB scene with one rigid transform above selected roots."""

from base64 import b64encode
from hashlib import sha256
import json
import math
import struct

import numpy as np

from ...core.errors import WorldError
from ...core.validation import finite_number
from ..assets.source_mesh import GLTF_Y_UP_TO_Z_UP, validate_glb_header


def _rigid_transform(pivot_m, axis, angle_deg, translation_m):
    for point in (pivot_m, translation_m):
        if not isinstance(point, (tuple, list)) or len(point) != 3 or not all(map(finite_number, point)):
            raise WorldError("pivot_m and translation_m must each contain three finite metre coordinates")
    if axis not in ("x", "y", "z") or not finite_number(angle_deg):
        raise WorldError("use axis x, y or z with a finite angle_deg")
    degrees = math.remainder(angle_deg, 360)
    if degrees % 90 == 0:
        c, s = ((1, 0), (0, 1), (-1, 0), (0, -1))[int(degrees / 90) % 4]
    else:
        c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    i = ("x", "y", "z").index(axis)
    j, k = (i + 1) % 3, (i + 2) % 3
    matrix = np.eye(4)
    matrix[j, j], matrix[j, k], matrix[k, j], matrix[k, k] = c, -s, s, c
    # d + (I-R)p avoids adding a tiny translation to a far-away fixed axis.
    with np.errstate(over="ignore", invalid="ignore"):
        matrix[:3, 3] = np.asarray(translation_m) + (np.eye(3) - matrix[:3, :3]) @ pivot_m
    if not np.isfinite(matrix).all():
        raise WorldError("rigid transform exceeds finite scene coordinates")
    return matrix


def export_posed_glb(asset, source_bytes, root_names, pivot_m, axis, angle_deg, translation_m):
    """Derive an entire GLB from its immutable source. pivot and delta use unrebased Z-up scene metres."""
    digest = sha256(source_bytes).hexdigest()
    if asset.get("source", {}).get("format") != "glTF 2.0 binary" or digest != asset["source"].get("sha256"):
        raise WorldError("posed GLB export requires the original hash-verified imported GLB")
    if (not isinstance(root_names, (list, tuple)) or not root_names
            or any(not isinstance(name, str) or not name for name in root_names)
            or len(set(root_names)) != len(root_names)):
        raise WorldError("root_names must contain distinct, nonempty scene-root names")
    validate_glb_header(source_bytes)
    matrix = _rigid_transform(pivot_m, axis, angle_deg, translation_m)
    json_size = struct.unpack_from("<I", source_bytes, 12)[0]
    document = json.loads(source_bytes[20:20 + json_size])
    scenes = document.get("scenes", [])
    scene_index = document.get("scene", 0 if len(scenes) == 1 else None)
    if type(scene_index) is not int or not 0 <= scene_index < len(scenes):
        raise WorldError("source GLB must identify an active scene")
    roots = scenes[scene_index].get("nodes", [])
    nodes = document.get("nodes", [])
    if any(type(i) is not int or not 0 <= i < len(nodes) for i in roots):
        raise WorldError("invalid scene-root indices")
    selected = set()
    for name in root_names:
        matches = [index for index in roots if nodes[index].get("name") == name]
        if len(matches) != 1:
            raise WorldError(f"expected one root named {name!r} in the active scene")
        selected.add(matches[0])
    if any(selected.intersection(other.get("nodes", [])) for i, other in enumerate(scenes) if i != scene_index):
        raise WorldError("selected roots are also used in another scene")
    y_to_z = np.asarray(GLTF_Y_UP_TO_Z_UP)
    gltf_matrix = y_to_z.T @ matrix @ y_to_z
    wrapper_index = len(nodes)
    children = [index for index in roots if index in selected]
    nodes.append({"children": children, "matrix": gltf_matrix.T.flatten().tolist()})
    scenes[scene_index]["nodes"] = [wrapper_index if i == children[0] else i for i in roots
                                    if i == children[0] or i not in selected]
    encoded = json.dumps(document, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    encoded += b" " * (-len(encoded) % 4)
    chunks = struct.pack("<I4s", len(encoded), b"JSON") + encoded + source_bytes[20 + json_size:]
    payload = struct.pack("<4sII", b"glTF", 2, 12 + len(chunks)) + chunks
    return {"asset_ref": asset["asset_ref"], "source_sha256": digest, "sha256": sha256(payload).hexdigest(),
            "coordinate_space": "source_scene_z_up", "unit": "m", "scene_index": scene_index,
            "root_names": list(root_names), "transform_m": matrix.tolist(), "format": "glb",
            "media_type": "model/gltf-binary", "byte_length": len(payload),
            "content_base64": b64encode(payload).decode("ascii")}
