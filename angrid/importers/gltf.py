"""Read GLB files from the project model library."""

from functools import partial
from pathlib import Path
from contextvars import ContextVar

from ..core.errors import WorldError
from ..core.geometry_reads import current_geometry_reads
from ..core.world import DEFAULT_CELL_SIZE_M
from ..geometry.assets.source_mesh import MAX_SOURCE_BYTES
from ..geometry.io.glb_voxelization import voxelize_glb
from .local_refinement import LOCAL_REFINEMENT_SCHEMA, check_refinement_scope, refine_import, validate_refinement_options


MODEL_ROOT = Path(__file__).resolve().parents[2] / "competition" / "AI-Geometry-Models"
FIXED_INPUT_MODEL_ROOT = MODEL_ROOT.parent / "比赛制作题目和文件路径描述" / "模型"
project_model_attachment = ContextVar("project_model_attachment", default=None)

GLB_IMPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "source_path": {
            "type": "string",
            "minLength": 1,
            "description": "A .glb under competition/AI-Geometry-Models (library-relative also accepted) or "
                           "competition/比赛制作题目和文件路径描述/模型, or the attachment:<filename>.glb "
                           "source supplied in this project's task brief.",
        },
        "voxel_size_m": {
            "type": "number",
            "exclusiveMinimum": 0,
            "default": DEFAULT_CELL_SIZE_M,
            "description": "Uniform local voxel width in metres.",
        },
        "part_ids": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "uniqueItems": True,
            "description": "Optional glTF node names to import. Omit to import all mesh nodes.",
        },
        "local_refinement": LOCAL_REFINEMENT_SCHEMA,
        "projection_grids": {"type": "array", "minItems": 1, "maxItems": 12,
                             "description": "Build compressed inner and outer projected cells at import in Z-up asset axes.",
                             "items": {"type": "object", "additionalProperties": False,
                                       "required": ["part_id", "axis", "kind", "pitch_m"], "properties": {
                                           "part_id": {"type": "string", "minLength": 1},
                                           "axis": {"enum": ["x", "y", "z"]},
                                           "kind": {"enum": ["projection", "lower_support", "upper_support"]},
                                           "pitch_m": {"type": "number", "exclusiveMinimum": 0}}}},
    },
    "required": ["source_path"],
    "additionalProperties": False,
}


def _source_file(source_path):
    if not isinstance(source_path, str) or not source_path.strip():
        raise WorldError("source_path must be a non-empty path")
    path = Path(source_path)
    if not path.is_absolute():
        path = (MODEL_ROOT.parent.parent if path.parts[:1] == ("competition",) else MODEL_ROOT) / path
    try:
        path = path.resolve(strict=True)
    except (OSError, ValueError, RuntimeError) as exc:
        raise WorldError("source_path must resolve to an existing model file") from exc
    if not any(path.is_relative_to(root.resolve()) for root in (MODEL_ROOT, FIXED_INPUT_MODEL_ROOT)):
        raise WorldError("source_path must resolve within a competition model library")
    if not path.is_file() or path.suffix.lower() != ".glb":
        raise WorldError("the first importer accepts one .glb file")
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise WorldError(f"GLB exceeds the {MAX_SOURCE_BYTES} byte import limit")
    return path


def import_glb(source_path, voxel_size_m=DEFAULT_CELL_SIZE_M, part_ids=None, *, surface_faces=None,
               local_refinement=None, projection_grids=None):
    """Return a content-addressed GLB-derived voxel asset and its immutable source bytes."""
    if isinstance(source_path, str) and source_path.startswith("attachment:"):
        attachment = project_model_attachment.get()
        if attachment is None or attachment[0] != source_path:
            raise WorldError("无法从当前工程读取此模型附件")
        path = attachment[1]
        source_uri = source_path
    else:
        path = _source_file(source_path)
        uri_root = MODEL_ROOT if path.is_relative_to(MODEL_ROOT.resolve()) else MODEL_ROOT.parent.parent
        source_uri = path.relative_to(uri_root.resolve()).as_posix()
    with path.open("rb") as stream:
        raw_source = stream.read(MAX_SOURCE_BYTES + 1)
    reads = current_geometry_reads.get()
    if reads is not None:
        reads.source_blob_reads += 1
        reads.source_blob_bytes += len(raw_source)
    options = {"projection_grids": projection_grids} if projection_grids is not None else {}
    meshes = None
    if local_refinement is not None:
        validate_refinement_options(local_refinement)
        meshes = {r["part_id"]: None for r in local_refinement["regions"]}
        if local_refinement.get("scan_scope") == "local":
            options["check_part_bounds"] = partial(check_refinement_scope, local_refinement["regions"],
                                                   import_pitch=voxel_size_m)
    asset = voxelize_glb(raw_source, voxel_size_m, part_ids, source_uri=source_uri, surface_faces=surface_faces,
                         refinement_meshes=meshes, **options)
    if local_refinement is not None:
        asset = refine_import(asset, raw_source, local_refinement, meshes)
    return asset, raw_source
