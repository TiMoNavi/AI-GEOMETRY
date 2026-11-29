"""Generate binary GLB deliveries from the snapshots selected by the verifier."""

import base64
from hashlib import sha256
from pathlib import Path, PureWindowsPath
import re
from tempfile import TemporaryDirectory
from urllib.parse import quote

from ..geometry.assets.source_mesh import GLTF_Y_UP_TO_Z_UP


def _run_directory(documents, document_id, run_id):
    if not isinstance(run_id, str) or not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("无效的验收导出编号")
    documents.get(document_id)  # Only registered project IDs form directory components.
    return documents.directory / "verified-exports" / document_id / run_id


def _filename(value):
    if (not isinstance(value, str) or not value.isprintable() or len(value) > 160
            or value.strip() != value or not value.lower().endswith(".glb")
            or not value[:-4].strip(". ") or PureWindowsPath(value).is_reserved()
            or any(c in value for c in '<>:"/\\|?*')):
        raise ValueError("验收导出需要不含路径的 GLB 文件名")
    return value


def verified_export_path(documents, document_id, run_id, filename):
    path = _run_directory(documents, document_id, run_id) / _filename(filename)
    if not path.is_file():
        raise FileNotFoundError(filename)
    return path


def _export_args(request):
    if not isinstance(request, dict) or set(request) - {
        "filename", "branch", "step", "document_id", "entity_ids", "part_ids", "surface"
    }:
        raise ValueError("验收导出参数无效")
    if (not isinstance(request.get("branch"), str) or not request["branch"].strip()
            or type(request.get("step")) is not int or request["step"] < 0):
        raise ValueError("请选择有记录的分支和步骤")
    surface = request.get("surface", "indexed")
    if surface not in ("indexed", "exact", "voxel", "auto"):
        raise ValueError("验收导出的曲面类型无效")
    args = {"branch": request["branch"], "step": request["step"], "mode": "parts",
            "surface": surface, "verify_mesh": True}
    for key in ("entity_ids", "part_ids"):
        ids = request.get(key, [])
        if not isinstance(ids, list) or any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError(f"{key} 需要互不重复的有效编号")
        if ids:
            args[key] = ids
    return args


def _read_back(path, receipt):
    import numpy as np
    import trimesh

    verification = receipt["mesh_verification"]
    payload = path.read_bytes()
    digest = sha256(payload).hexdigest()
    if len(payload) != receipt["byte_length"] or digest != verification["sha256"]:
        raise ValueError("磁盘文件与工程导出摘要不一致")
    scene = trimesh.load_scene(path, file_type="glb", resolver={}, skip_materials=True, process=False)
    reports = {entry["node"]: entry for entry in verification["meshes"]}
    if not reports or set(scene.graph.nodes_geometry) != set(reports):
        raise ValueError("回读 GLB 的网格节点与导出记录不一致")
    meshes = []
    for node, report in reports.items():
        pose, key = scene.graph[node]
        mesh = scene.geometry[key]
        if not len(mesh.faces) or len(mesh.faces) != report["triangle_count"]:
            raise ValueError("回读 GLB 的网格面数与导出记录不一致")
        points = trimesh.transform_points(mesh.vertices, np.asarray(GLTF_Y_UP_TO_Z_UP) @ pose)
        if not np.isfinite(points).all():
            raise ValueError("回读 GLB 含无效几何坐标")
        meshes.append({**report, "world_bounds_m": [points.min(axis=0).tolist(), points.max(axis=0).tolist()]})
    count = sum(mesh["triangle_count"] for mesh in meshes)
    if count != receipt["triangle_count"]:
        raise ValueError("回读 GLB 的总面数与快照导出记录不一致")
    return {"sha256": digest, "byte_length": len(payload), "triangle_count": count, "mesh_count": len(meshes),
            "meshes": meshes, "unit": "m", "world_up_axis": "Z", "format": "glb"}


def export_verified_glbs(documents, document_id, run_id, requests, *, allowed_document_ids=()):
    """Publish a complete batch in a new immutable directory after every file reopens."""
    dest = _run_directory(documents, document_id, run_id)
    if not isinstance(requests, list) or not requests:
        raise ValueError("请给出验收所需的模型快照")
    allowed = {document_id, *allowed_document_ids}
    jobs = []
    names = set()
    for request in requests:
        args = _export_args(request)
        filename = _filename(request.get("filename"))
        source = request.get("document_id", document_id)
        if not isinstance(source, str) or source not in allowed:
            raise ValueError("只能导出本工程或本次解题产生的工程副本")
        if filename.casefold() in names:
            raise ValueError("同一批交付文件名不能重复")
        names.add(filename.casefold())
        jobs.append((source, args, filename))
    if dest.exists():
        raise ValueError("本轮导出已经保存")
    dest.parent.mkdir(parents=True, exist_ok=True)
    artifacts = []
    with TemporaryDirectory(dir=dest.parent) as temporary:
        batch = Path(temporary) / "batch"
        batch.mkdir()
        for source, args, filename in jobs:
            with documents.use(source) as session:
                response = session.invoke("model-export-geometry", args, source_message="验证 AI 从指定快照导出模型")
            if response.get("status") != "ok":
                raise ValueError(f"{filename} 导出失败：{response.get('error', '工程未生成模型')}")
            result = response["result"]
            path = batch / filename
            path.write_bytes(base64.b64decode(result["content_base64"], validate=True))
            readback = _read_back(path, result)
            artifacts.append({
                "filename": filename, "document_id": source, "branch": result["branch"], "step": result["step"],
                "world_version": result["world_version"], "entity_ids": args.get("entity_ids", []),
                "part_ids": args.get("part_ids", []), "surface": result["surface"],
                "sources": [{key: entry.get(key) for key in ("entity_id", "part_id", "geometry_basis", "asset_ref")}
                            for entry in result["sources"]],
                "download_url": f"/api/documents/{document_id}/verified-exports/{run_id}/{quote(filename, safe='')}",
                **readback,
            })
        batch.rename(dest)
    return artifacts
