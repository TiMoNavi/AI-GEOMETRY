"""Read GLB files from the project model library."""

from pathlib import Path

from ..core.errors import WorldError
from ..core.geometry_reads import current_geometry_reads
from ..core.world import DEFAULT_CELL_SIZE_M
from ..geometry.assets.source_mesh import MAX_SOURCE_BYTES
from ..geometry.io.glb_voxelization import voxelize_glb
from .local_refinement import LOCAL_REFINEMENT_SCHEMA, refine_import


MODEL_ROOT = Path(__file__).resolve().parents[2] / "competition" / "AI-Geometry-Models"

GLB_IMPORT_SCHEMA = {
    "type": "object",
    "properties": {
        "source_path": {
            "type": "string",
            "minLength": 1,
            "description": "Model-root-relative, repository-relative, or absolute .glb path under competition/AI-Geometry-Models.",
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
        if path.parts[:2] == ("competition", "AI-Geometry-Models"):
            path = Path(*path.parts[2:])
        path = MODEL_ROOT / path
    try:
        path = path.resolve(strict=True)
        root = MODEL_ROOT.resolve(strict=True)
        path.relative_to(root)
    except (OSError, ValueError) as exc:
        raise WorldError("source_path must resolve to a file under competition/AI-Geometry-Models") from exc
    if not path.is_file() or path.suffix.lower() != ".glb":
        raise WorldError("the first importer accepts one .glb file")
    if path.stat().st_size > MAX_SOURCE_BYTES:
        raise WorldError(f"GLB exceeds the {MAX_SOURCE_BYTES} byte import limit")
    return path


def import_glb(source_path, voxel_size_m=DEFAULT_CELL_SIZE_M, part_ids=None, *, surface_faces=None,
               local_refinement=None, projection_grids=None):
    """Return a content-addressed GLB-derived voxel asset and its immutable source bytes."""
    path = _source_file(source_path)
    with path.open("rb") as stream:
        raw_source = stream.read(MAX_SOURCE_BYTES + 1)
    reads = current_geometry_reads.get()
    if reads is not None:
        reads.source_blob_reads += 1
        reads.source_blob_bytes += len(raw_source)
    source_uri = path.relative_to(MODEL_ROOT.resolve()).as_posix()
    options = {"projection_grids": projection_grids} if projection_grids is not None else {}
    meshes = None
    if isinstance(local_refinement, dict) and isinstance(local_refinement.get("regions"), list):
        meshes = {r["part_id"]: None for r in local_refinement["regions"]
                  if isinstance(r, dict) and isinstance(r.get("part_id"), str)}
    asset = voxelize_glb(raw_source, voxel_size_m, part_ids, source_uri=source_uri, surface_faces=surface_faces,
                         refinement_meshes=meshes, **options)
    if local_refinement is not None:
        asset = refine_import(asset, raw_source, local_refinement, meshes)
    return asset, raw_source
