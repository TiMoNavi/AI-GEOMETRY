"""Versioned external geometry importers."""

from pathlib import Path

from ..world import WorldError
from .gltf import (
    GLB_IMPORT_SCHEMA,
    import_glb,
    iter_asset_voxels,
    prepare_importer_runtime,
    read_octree_node,
    validate_voxel_asset,
)

MODEL_IMPORT_SCHEMA = GLB_IMPORT_SCHEMA
_IMPORTERS = {".glb": import_glb}


def import_model(source_path, voxel_size_m=0.2, part_ids=None):
    """Route a model path to a reader returning (voxel manifest, immutable source bytes)."""
    if not isinstance(source_path, str) or not source_path.strip():
        raise WorldError("source_path must be a non-empty path")
    handler = _IMPORTERS.get(Path(source_path).suffix.lower())
    if handler is None:
        raise WorldError(f"unsupported model format; supported extensions: {', '.join(sorted(_IMPORTERS))}")
    return handler(source_path, voxel_size_m=voxel_size_m, part_ids=part_ids)


__all__ = ["MODEL_IMPORT_SCHEMA", "import_glb", "import_model", "iter_asset_voxels",
           "prepare_importer_runtime", "read_octree_node", "validate_voxel_asset"]
