"""Read and verify the geometry or image supplied as a task attachment."""

from io import BytesIO
from pathlib import Path

from PIL import Image

from ..geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP, validate_glb_header


IMAGE_TYPES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}


def model_summary(data):
    import numpy as np
    import trimesh

    validate_glb_header(data)
    scene = trimesh.load_scene(BytesIO(data), file_type="glb", resolver={}, merge_primitives=True,
                               skip_materials=True, process=False)
    rows = []
    envelope = []
    total_faces = 0
    for index, node in enumerate(scene.graph.nodes_geometry):
        pose, key = scene.graph[node]
        mesh = scene.geometry[key]
        points = trimesh.transform_points(mesh.vertices, np.asarray(GLTF_Y_UP_TO_Z_UP) @ pose)
        if not len(points) or not np.isfinite(points).all():
            raise ValueError("模型包含空网格或非有限坐标")
        bounds = np.asarray([points.min(axis=0), points.max(axis=0)])
        total_faces += len(mesh.faces)
        envelope.append(bounds)
        if index < 64:
            rows.append({"index": index, "faces": len(mesh.faces), "bounds_m": bounds.round(8).tolist()})
    if not envelope:
        raise ValueError("模型未包含可用几何")
    boxes = np.asarray(envelope)
    return {"coordinate_space": "source scene in metres, converted to Z-up; before asset recentering",
            "mesh_instances": len(envelope), "triangle_instances": total_faces,
            "scene_bounds_m": [boxes[:, 0].min(axis=0).round(8).tolist(), boxes[:, 1].max(axis=0).round(8).tolist()],
            "mesh_bounds": rows, "omitted_mesh_bounds": len(envelope) - len(rows)}


def inspect_attachment(name, data):
    ext = Path(name).suffix.lower()
    try:
        if ext == ".glb":
            return {"summary": model_summary(data)}
        else:
            with Image.open(BytesIO(data)) as image:
                if image.format != IMAGE_TYPES[ext]:
                    raise ValueError("图片类型与后缀不一致")
                image.verify()
            return {"mime": Image.MIME[IMAGE_TYPES[ext]]}
    except (OSError, ValueError, KeyError, IndexError, TypeError, Image.DecompressionBombError) as exc:
        raise ValueError(f"无法读取附件 {name}：{exc}") from exc
