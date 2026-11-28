"""Paired Q10 replay with a coarse-to-fine branch selection and local refinement."""

from contextlib import closing
from base64 import b64decode
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

import numpy as np

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.geometry.assets.voxel_assets import _cell_bounds
from angrid.core.world import read_json
from experiments.assembly import contest_docking as docking
from experiments.observation.platform_recursive_document import SOURCE, call


ROOT = Path(__file__).resolve().parents[2]
OUTPUT_DIR = ROOT / "outputs" / "task10-recursive-refinement"
TARGET_CELL_SIZE_M = 0.05
ROI_MARGIN_M = 0.02


def _instrument(session):
    events = []
    invoke = session.invoke

    def measured(tool, args, *positional, **options):
        started = perf_counter()
        response = invoke(tool, args, *positional, **options)
        result = response.get("result", {})
        event = {"tool": tool, "elapsed_s": perf_counter() - started,
                 "status": response.get("status")}
        for key in ("visited_nodes", "triangles_tested", "candidate_pairs_checked", "visited_pairs",
                    "triangle_pairs_tested", "complete", "penetration", "end_support_contact",
                    "first_boundary_contact_t_exact", "stop_reason"):
            if key in result:
                event[key] = result[key]
        step_result = result.get("step") if isinstance(result, dict) else None
        geometry_edit = step_result.get("geometry_edit") if isinstance(step_result, dict) else None
        if geometry_edit:
            event["geometry_edit"] = geometry_edit
        reads = result.get("geometry_reads") or response.get("geometry_reads")
        if reads:
            event["geometry_reads"] = reads
        events.append(event)
        return response

    session.invoke = measured
    return events


def _bounds_for_address(selection_result, address):
    tree = {"origin_m": selection_result["root_origin_m"],
            "root_size_m": selection_result["root_size_m"]}
    return _cell_bounds(tree, address["depth"], address["morton"])


def _overlaps(first, second):
    return all(a1 >= b0 and b1 >= a0 for a0, a1, b0, b1 in
               zip(first[0], first[1], second[0], second[1]))


def _expand_bounds(triangles, shift):
    points = np.asarray(triangles).reshape(-1, 3) - np.asarray(shift)
    minimum = points.min(axis=0) - ROI_MARGIN_M
    maximum = points.max(axis=0) + ROI_MARGIN_M
    return [minimum.tolist(), maximum.tolist()]


def _interface_regions(coarse_report, source, shift):
    meshes = docking.scene_meshes(source)
    contours = {row["contour_id"]: row for row in coarse_report["sections"][0]["contours"]}
    regions = []
    for pair in coarse_report["pairs"]:
        contour = contours[pair["source_contour_id"]]
        face_ids = contour["side_face_ids"]
        regions.append({"part_id": docking.MOVER, "interface": pair["pocket_id"],
                        "source_face_ids": face_ids,
                        "region_m": _expand_bounds(meshes[docking.MOVER].triangles[face_ids], shift)})
        fixed_faces = sorted(set(pair["wall_face_ids"] + pair["floor_face_ids"]))
        regions.append({"part_id": docking.FIXTURE, "interface": pair["pocket_id"],
                        "source_face_ids": fixed_faces,
                        "region_m": _expand_bounds(meshes[docking.FIXTURE].triangles[fixed_faces], shift)})
    return regions


def _coarse_to_fine(session, regions):
    records = []
    for part_id in (docking.MOVER, docking.FIXTURE):
        local_regions = [row["region_m"] for row in regions if row["part_id"] == part_id]
        selection = {"entity_id": part_id, "part_id": part_id}
        coarse_queries = []
        selected = []
        for index, region in enumerate(local_regions):
            coarse = call(session, "geometry-select-cells", {
                "selection": selection, "local_box_m": region,
                "depth": 1, "max_nodes": 4096,
            })
            if not coarse["traversal"]["complete"]:
                raise RuntimeError(f"Coarse selection was incomplete for {part_id} interface {index}")
            coarse_queries.append({"roi_index": index, "visited_nodes": coarse["traversal"]["visited_nodes"],
                                  "node_reads": coarse["traversal"]["node_reads"],
                                  "selected_cells": len(coarse["cells"]),
                                  "geometry_reads": coarse.get("geometry_reads")})
            selected.extend(coarse["selection"]["regions"])
            selection = {"entity_id": part_id, "part_id": part_id,
                         "asset_ref": coarse["selection"]["asset_ref"]}
        selected = list({(item["depth"], item["morton"]): item for item in selected}.values())
        if not selected:
            raise RuntimeError(f"Q10 interface ROIs did not intersect a coarse {part_id} cell")
        focused = call(session, "geometry-select-cells", {
            "selection": {**selection, "regions": selected},
            "depth": 17, "max_nodes": 65536,
        })
        if not focused["traversal"]["complete"]:
            raise RuntimeError(f"Fine selection was incomplete for {part_id}")
        full_started = perf_counter()
        full_part = call(session, "geometry-select-cells", {
            "selection": selection, "depth": 17, "max_nodes": 65536,
        })
        full_elapsed = perf_counter() - full_started
        if not full_part["traversal"]["complete"]:
            raise RuntimeError(f"Whole-part depth-17 selection was incomplete for {part_id}")
        regional_cells = []
        for roi in local_regions:
            hits = []
            for cell in focused["cells"]:
                address = {"depth": cell["depth"], "morton": cell["morton"]}
                if _overlaps(_bounds_for_address(focused, address), roi):
                    hits.append({**cell, "size_m": focused["root_size_m"] / 2 ** cell["depth"]})
            regional_cells.append(hits)
        records.append({"part_id": part_id,
                        "coarse": {"depth": 1, "local_box_queries": coarse_queries,
                                   "visited_nodes": sum(row["visited_nodes"] for row in coarse_queries),
                                   "node_reads": sum(row["node_reads"] for row in coarse_queries)},
                        "focused": {"depth": 17, "seed_regions": len(selected),
                                    "visited_nodes": focused["traversal"]["visited_nodes"],
                                    "node_reads": focused["traversal"]["node_reads"],
                                    "selected_cells": len(focused["cells"]),
                                    "geometry_reads": focused.get("geometry_reads")},
                        "whole_part_depth_17": {
                            "requested_depth": 17,
                            "tree_max_depth": focused["operation_trace"]["tree"]["max_depth"],
                            "visited_nodes": full_part["traversal"]["visited_nodes"],
                            "node_reads": full_part["traversal"]["node_reads"],
                            "selected_cells": len(full_part["cells"]),
                            "elapsed_s": full_elapsed,
                            "geometry_reads": full_part.get("geometry_reads")},
                        "regional_boundary_candidates": [
                            sum(cell["state"] == "boundary" for cell in cells) for cells in regional_cells],
                        "regional_cells": regional_cells})
    return records


def _refine_selected_regions(session, regions, selection_records):
    by_part = {row["part_id"]: row for row in selection_records}
    receipts = []
    region_offsets = {part_id: 0 for part_id in by_part}
    for region in regions:
        selection = by_part[region["part_id"]]
        index = region_offsets[region["part_id"]]
        region_offsets[region["part_id"]] += 1
        boundary_cells = selection["regional_cells"][index]
        unresolved = [cell for cell in boundary_cells
                      if cell["state"] == "boundary" and cell["size_m"] > TARGET_CELL_SIZE_M]
        if not unresolved:
            receipts.append({"part_id": region["part_id"], "interface": region["interface"],
                             "region_m": region["region_m"], "refined": False,
                             "reason": "selected boundary cells already meet target resolution"})
            continue
        step = call(session, "geometry-refine-region", {
            "base_version": session.world["version"], "entity_id": region["part_id"],
            "part_id": region["part_id"], "region_m": region["region_m"],
            "target_cell_size_m": TARGET_CELL_SIZE_M, "max_child_tests": 65536,
            "max_triangle_tests": 1000000,
        })
        geometry_edit = step.get("step", {}).get("geometry_edit", {})
        reads = step.get("geometry_reads", {})
        receipt_fields = ("visited_nodes", "splits", "child_tests_charged", "triangle_tests_charged",
                          "triangle_tests_evaluated", "met_surface_resolution", "stop_reason",
                          "max_boundary_cell_size_m", "unresolved_boundary_leaves")
        receipts.append({"part_id": region["part_id"], "interface": region["interface"],
                         "region_m": region["region_m"], "coarse_boundary_candidates": len(unresolved),
                         "refined": True,
                         "geometry_edit": {key: geometry_edit[key] for key in receipt_fields if key in geometry_edit},
                         "geometry_reads": reads})
    return receipts


def _finish_task10(session, source, imported, output):
    before_docking = {entity["id"]: entity for entity in session.world["entities"]}
    posed, report = docking.solve(session, source, imported)
    report["geometry_assets_used_for_docking"] = {
        entity_id: {"asset_ref": before_docking[entity_id]["geometry_ref"],
                    "geometry_version": before_docking[entity_id]["geometry_version"]}
        for entity_id in (docking.MOVER, docking.FIXTURE)}
    original = docking.scene_meshes(source)
    report["world_history"] = docking.replay_world_edits(session, report, original, posed)
    readback = docking.scene_meshes(posed)
    if not np.array_equal(original[docking.FIXTURE].triangles, readback[docking.FIXTURE].triangles):
        raise RuntimeError("Fixed platform changed in the exported GLB")
    transform = np.asarray(report["final_world_transform"])
    expected = docking.trimesh.transform_points(original[docking.MOVER].vertices, transform)
    vertex_error = float(np.max(np.linalg.norm(expected - readback[docking.MOVER].vertices, axis=1)))
    if vertex_error > 1e-10 or not np.array_equal(original[docking.MOVER].faces, readback[docking.MOVER].faces):
        raise RuntimeError("Exported rocket does not match the rigid transform")
    report["axis_after_readback"] = docking.body_axis(session, readback, report["platform_top_face_ids"])
    dz = report["displacement_z_m"]
    sweep = call(session, "motion-check-translation", {
        "moving_entity_id": docking.MOVER, "fixed_entity_id": docking.FIXTURE,
        "start_offset_m": [0, 0, -dz], "displacement_m": [0, 0, dz],
    })
    report["motion"] = sweep
    witness = sweep.get("support_witness") or {}
    bearing_match = (witness.get("moving_face_id") in report["bearing_source_face_ids"]
                     and witness.get("fixed_face_id") in report["platform_top_face_ids"])
    inserted = all(row["end_tip_to_floor_z_gap_m"] >= 0 and row["end_insertion_depth_m"] > 0
                   for row in report["pairs"])
    axes = [report["axis_before"], report["axis_after_readback"]]
    upright = all(row["status"] == "measured" and row["axis_to_normal_deg"] <= 1e-5 for row in axes)
    valid_path = (sweep["complete"] and sweep["penetration"] is False
                  and sweep["end_support_contact"] is True
                  and sweep["first_boundary_contact_t_exact"] == "1" and bearing_match)
    report.update(verdict="pass" if inserted and upright and valid_path else "fail",
                  bearing_faces_match=bearing_match, max_moving_vertex_readback_error_m=vertex_error,
                  source_sha256=sha256(source).hexdigest(), posed_sha256=sha256(posed).hexdigest(),
                  moving_faces=len(readback[docking.MOVER].faces), fixed_faces=len(readback[docking.FIXTURE].faces),
                  output=str(output))
    if report["verdict"] != "pass":
        raise RuntimeError("Q10 acceptance failed for one paired variant")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(posed)
    return report


def run_variant(label, source, output, regions=None):
    started = perf_counter()
    with closing(Session(read_json(EMPTY_WORLD))) as session:
        tool_events = _instrument(session)
        imported = call(session, "import_model", {
            "source_path": SOURCE, "part_ids": [docking.MOVER, docking.FIXTURE], "voxel_size_m": 0.2,
        })
        source_to_asset = imported["source"]["source_to_asset"]
        shift = [-source_to_asset[i] for i in (3, 7, 11)]
        call(session, "instantiate_geometry_asset", {
            "base_version": session.world["version"], "entity_id": docking.MOVER,
            "asset_ref": imported["asset_ref"], "translation_m": shift,
        })
        call(session, "geometry-extract-part", {
            "base_version": session.world["version"], "entity_id": docking.MOVER,
            "part_id": docking.FIXTURE, "new_entity_id": docking.FIXTURE,
        })
        selection_records = _coarse_to_fine(session, regions) if regions else []
        refinement_receipts = _refine_selected_regions(session, regions, selection_records) if regions else []
        report = _finish_task10(session, source, (shift, imported["asset_ref"]), output)
        full_scan_elapsed = sum(
            row["whole_part_depth_17"]["elapsed_s"] for row in selection_records)
        pipeline_elapsed = perf_counter() - started - full_scan_elapsed
        report.update(variant=label, input_asset_ref=imported["asset_ref"],
                      import_report=imported["import_report"],
                      coarse_to_fine_selection=selection_records,
                      refinement_receipts=refinement_receipts,
                      tool_events=tool_events,
                      total_elapsed_s=pipeline_elapsed,
                      full_scan_comparison_s=full_scan_elapsed)
        report["screenshots"] = _capture_evidence(session, label, report)
    output.with_suffix(".json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _capture_evidence(session, label, report):
    folder = OUTPUT_DIR / "screenshots"
    folder.mkdir(parents=True, exist_ok=True)
    snapshots = [("initial", 2)]
    if report["refinement_receipts"]:
        snapshots.append(("local-refinement", report["world_history"]["initial_step"]))
    snapshots.append(("docked", report["world_history"]["edits"][-1]["step"]))
    output = []
    for stage, step in snapshots:
        result = call(session, "capture_view", {
            "step": step, "views": ["front", "isometric"], "width": 768, "height": 768,
        })
        for image in result["images"]:
            path = folder / f"{label}-{stage}-{image['view']}.png"
            path.write_bytes(b64decode(image["data"], validate=True))
            output.append({"stage": stage, "step": step, "view": image["view"], "file": str(path),
                           "width": image["width"], "height": image["height"]})
    return output


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    source_path = docking.MODEL_ROOT / SOURCE
    source = source_path.read_bytes()
    coarse_output = OUTPUT_DIR / "coarse-docked.glb"
    coarse = run_variant("coarse_only", source, coarse_output)
    initial_mover = next(entity for entity in coarse["world_history"]["initial_entities"]
                         if entity["id"] == docking.MOVER)
    shift = initial_mover["translation_m"]
    regions = _interface_regions(coarse, source, shift)
    refined = run_variant("coarse_to_fine_local_refinement", source,
                          OUTPUT_DIR / "locally-refined-docked.glb", regions)
    selection_comparison = []
    for row in refined["coarse_to_fine_selection"]:
        local_nodes = row["coarse"]["visited_nodes"] + row["focused"]["visited_nodes"]
        local_reads = row["coarse"]["node_reads"] + row["focused"]["node_reads"]
        whole = row["whole_part_depth_17"]
        local_read_receipts = [
            *(query["geometry_reads"] for query in row["coarse"]["local_box_queries"]),
            row["focused"]["geometry_reads"],
        ]
        local_lookups = sum(receipt.get("indexed_node_lookups", 0) for receipt in local_read_receipts)
        local_db_reads = sum(receipt.get("indexed_node_db_reads", 0) for receipt in local_read_receipts)
        full_reads = whole["geometry_reads"] or {}
        selection_comparison.append({
            "part_id": row["part_id"],
            "same_base_asset_ref": refined["input_asset_ref"],
            "coarse_to_fine_local": {
                "visited_nodes": local_nodes,
                "node_reads": local_reads,
                "coarse_local_box_visited_nodes": row["coarse"]["visited_nodes"],
                "deep_region_visited_nodes": row["focused"]["visited_nodes"],
                "indexed_node_lookups": local_lookups,
                "indexed_node_db_reads": local_db_reads,
                "indexed_node_lookup_cache_hits": local_lookups - local_db_reads,
                "cell_measurement_cache_hits": sum(
                    receipt.get("cell_measurement_cache_hits", 0) for receipt in local_read_receipts),
            },
            "whole_part_depth_17": {key: whole[key] for key in (
                "requested_depth", "tree_max_depth", "visited_nodes", "node_reads", "selected_cells",
                "geometry_reads")},
            "whole_part_indexed_node_lookup_cache_hits": (
                full_reads.get("indexed_node_lookups", 0) - full_reads.get("indexed_node_db_reads", 0)),
            "local_visited_node_reduction_fraction": (
                1 - local_nodes / whole["visited_nodes"] if whole["visited_nodes"] else None),
        })
    refinement_totals = {
        "calls": len(refined["refinement_receipts"]),
        "visited_nodes": sum(row["geometry_edit"].get("visited_nodes", 0)
                              for row in refined["refinement_receipts"]),
        "splits": sum(row["geometry_edit"].get("splits", 0)
                      for row in refined["refinement_receipts"]),
        "child_tests_charged": sum(row["geometry_edit"].get("child_tests_charged", 0)
                                    for row in refined["refinement_receipts"]),
        "triangle_tests_charged": sum(row["geometry_edit"].get("triangle_tests_charged", 0)
                                       for row in refined["refinement_receipts"]),
        "triangle_tests_evaluated": sum(row["geometry_edit"].get("triangle_tests_evaluated", 0)
                                         for row in refined["refinement_receipts"]),
        "source_scene_decodes": sum(row["geometry_reads"].get("source_scene_decodes", 0)
                                     for row in refined["refinement_receipts"]),
        "source_mesh_faces_loaded": sum(row["geometry_reads"].get("source_mesh_faces_loaded", 0)
                                         for row in refined["refinement_receipts"]),
        "all_regions_met_surface_resolution": all(
            row["geometry_edit"].get("met_surface_resolution", False)
            for row in refined["refinement_receipts"]),
    }
    pair = {
        "experiment": "Q10 coarse-only versus coarse-to-fine local refinement",
        "source_sha256": sha256(source).hexdigest(),
        "voxel_size_m": 0.2,
        "target_cell_size_m": TARGET_CELL_SIZE_M,
        "roi_margin_m": ROI_MARGIN_M,
        "selection_visit_comparison": selection_comparison,
        "refinement_totals": refinement_totals,
        "timing_comparison": {
            "coarse_only_total_elapsed_s": coarse["total_elapsed_s"],
            "coarse_to_fine_total_elapsed_s": refined["total_elapsed_s"],
            "difference_s": refined["total_elapsed_s"] - coarse["total_elapsed_s"],
            "ratio_refined_over_coarse": refined["total_elapsed_s"] / coarse["total_elapsed_s"],
            "includes": ["model_import", "part_extraction", "ROI_selection", "local_refinement",
                         "Q10_docking_queries", "continuous_path_check", "export", "readback"],
            "excludes": ["whole_part_depth_17_comparator", "PNG_capture"],
        },
        "timing_note": "Single-run total_elapsed_s includes import, local-box coarse selection, fine region selection, triggered refinement, docking, sweep, export, and readback. It excludes whole-part depth-17 node-count measurements and PNG capture. Elapsed time is descriptive, not a repeated benchmark.",
        "regions": regions,
        "coarse": {key: coarse[key] for key in ("verdict", "total_elapsed_s", "sections", "motion",
                                                "pairs", "posed_sha256", "world_history", "tool_events")},
        "refined": {key: refined[key] for key in ("verdict", "total_elapsed_s", "sections", "motion",
                                                  "pairs", "posed_sha256", "coarse_to_fine_selection",
                                                  "refinement_receipts", "tool_events",
                                                  "geometry_assets_used_for_docking")},
        "paired_pose_sha256_equal": coarse["posed_sha256"] == refined["posed_sha256"],
        "screenshots": {"coarse": coarse["screenshots"], "refined": refined["screenshots"]},
        "outputs": [str(coarse_output), str(OUTPUT_DIR / "locally-refined-docked.glb")],
    }
    report_path = OUTPUT_DIR / "paired-report.json"
    report_path.write_text(json.dumps(pair, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"report": str(report_path), "coarse_elapsed_s": coarse["total_elapsed_s"],
                      "refined_elapsed_s": refined["total_elapsed_s"],
                      "coarse_verdict": coarse["verdict"], "refined_verdict": refined["verdict"],
                      "same_exported_pose": pair["paired_pose_sha256_equal"],
                      "refinement_calls": sum(row["refined"] for row in refined["refinement_receipts"])},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
