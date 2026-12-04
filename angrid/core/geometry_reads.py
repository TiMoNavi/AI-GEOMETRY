"""Per-invocation accounting at the store and source mesh boundaries."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field


@dataclass
class GeometryReads:
    source_blob_reads: int = 0
    source_blob_bytes: int = 0
    source_scene_decodes: int = 0
    source_scene_faces_decoded: int = 0
    source_part_mesh_loads: int = 0
    source_mesh_faces_loaded: int = 0
    indexed_node_lookups: int = 0
    indexed_node_db_reads: int = 0
    brick_node_lookups: int = 0
    brick_page_reads: int = 0
    stored_brick_pages: int = 0
    material_page_reads: int = 0
    material_page_rows: int = 0
    stored_octree_node_rows: int = 0
    stored_planar_blocks: int = 0
    planar_block_node_reads: int = 0
    planar_block_directory_db_reads: int = 0
    planar_block_profile_db_reads: int = 0
    stored_boundary_blocks: int = 0
    boundary_block_node_reads: int = 0
    boundary_block_page_reads: int = 0
    import_clear_runs: int = 0
    import_solid_runs: int = 0
    import_solid_leaves: int = 0
    cell_measurement_cache_hits: int = 0
    component_index_cache_hit: bool | None = None
    indexed_surface_face_reads: int = 0
    indexed_surface_face_bytes: int = 0
    surface_bvh_builds: int = 0
    surface_bvh_cache_hits: int = 0
    manifest_node_records_loaded: int = 0
    source_fallbacks: list = field(default_factory=list)
    surface_area_cache_hit: bool | None = None
    volume_cache_hit: bool | None = None

    def receipt(self, result, args):
        counters = asdict(self)
        if not self.stored_brick_pages:
            del counters["stored_brick_pages"]
        if not (self.brick_node_lookups or self.brick_page_reads):
            del counters["brick_node_lookups"], counters["brick_page_reads"]
        if not self.material_page_reads:
            del counters["material_page_reads"], counters["material_page_rows"]
        if result.get("distance_kind") != "indexed_surface" and not (self.surface_bvh_builds or self.surface_bvh_cache_hits):
            del counters["surface_bvh_builds"], counters["surface_bvh_cache_hits"]
        # Keep algorithm counters as reported. A resumed search can report
        # cumulative kernel work, while the store counters cover this call only.
        work = {}
        for section in ("", "traversal", "adaptive_refinement", "source_topology_evidence"):
            data = result.get(section, {}) if section else result
            if not isinstance(data, dict):
                continue
            for key in ("pair_tests", "visited_pairs", "contact_tests", "cell_pairs_tested", "triangle_pairs_tested",
                        "triangle_tests_evaluated", "triangles_tested", "source_triangles_projected"):
                if type(data.get(key)) is int:
                    work[f"{section}.{key}" if section else key] = data[key]
        fallbacks = counters["source_fallbacks"]
        fallbacks.extend(dict(result[key]) for key in ("adaptive_fallback", "topology_fallback")
                         if isinstance(result.get(key), dict))
        options = args.get("query_options") if isinstance(args, dict) else None
        return {**counters, "scope": "this_invocation", "kernel_work": work, "source_fallbacks": fallbacks,
                "requested_source_policy": options.get("source_policy") if isinstance(options, dict) else None}


current_geometry_reads = ContextVar("current_geometry_reads", default=None)


def record_source_fallback(method, reason, part_id):
    reads = current_geometry_reads.get()
    if reads is not None:
        reads.source_fallbacks.append({"method": method, "reason": reason, "part_id": part_id})


@contextmanager
def geometry_read_scope():
    token = current_geometry_reads.set(GeometryReads())
    try:
        yield
    finally:
        current_geometry_reads.reset(token)
