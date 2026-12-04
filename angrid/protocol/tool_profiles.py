"""Tool names available to AnGrid's agent and standalone MCP clients."""

DEFAULT_TOOL_PROFILE = "voxel"
TOOL_PROFILES = ("voxel", "full")
VOXEL_SPATIAL_OPERATIONS = frozenset({"dag-stats", "select-dag", "select-brick", "trace-segment", "material-vdb"})
INDEXED_SURFACE_TOOLS = frozenset({
    "geometry-measure-projection", "geometry-query-projection-containment", "geometry-edit-linked-profiles",
    "geometry-split-part", "geometry-inspect-planar-patch", "geometry-offset-planar-patch",
    "geometry-read-cell-surface", "geometry-survey-surface-levels", "geometry-measure-section", "geometry-measure-volume",
    "motion-check-rotation", "motion-check-translation",
})

# New operations enter the voxel profile only after their geometry inputs are reviewed.
VOXEL_TOOLS = frozenset({
    # Workbench state, observation and persisted projects.
    "history_read", "history_undo", "history_redo", "history_switch",
    "create_project", "branch_project", "project-save-finding", "project-list-findings",
    "state_read", "capture_view", "resolve_region", "set_region_focus", "read_region_focus",
    # Asset ingestion, voxel GLB export, selection and scene edits.
    "import_model", "instantiate_geometry_asset", "model-instantiate-geometry-assets", "list_geometry_parts", "model-export-geometry",
    "select_ids", "generate_stack", "select_top", "translate", "geometry-rotate",
    "geometry-create-plate", "geometry-create-assembly", "geometry-reparent-entity",
    "geometry-list-children", "geometry-locate-bounds",
    # Arithmetic on supplied datums and coordinates.
    "geometry-transform-datum", "geometry-solve-translation", "geometry-measure-constraint",
    # Occupancy observations, cell combinations, measurements, edits and motion.
    "geometry-observe-cells", "geometry-select-cells", "geometry-combine-cells", "geometry-prioritize-cell-regions",
    "geometry-query-spatial",
    "geometry-group-cells", "geometry-check-cell-passage", "geometry-track-cell-layers",
    "geometry-compare-cell-material", "geometry-measure-cell-support-contact", "geometry-fit-cell-datum", "geometry-measure-cell-datum-angle",
    "geometry-locate-cell-anchor", "geometry-bound-cell-volume",
    "geometry-preview-split-components", "geometry-split-components",
    "geometry-measure-cells", "geometry-find-cell-sections", "geometry-compare-cell-footprints",
    "geometry-measure-cell-footprint-distance", "geometry-measure-cell-opening-distance",
    "geometry-align-cells", "geometry-measure-cell-clearance",
    "geometry-extrude-cells", "geometry-clip-cells", "geometry-match-cell-features",
    "motion-check-cell-rotation", "motion-check-cell-translation",
    "geometry-match-section-contours", "model-prepare-surface-index",
}) | INDEXED_SURFACE_TOOLS
