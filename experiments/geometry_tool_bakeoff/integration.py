"""Measure Q03 and Q07 at the stdio MCP boundary on an isolated workbench project."""

import argparse
from contextlib import ExitStack, nullcontext
from hashlib import sha256
import json
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter
from unittest.mock import patch

from angrid.application.handlers import measurements
from angrid.transport.server import create_server
from experiments.workbench.workbench_mcp_client import open_project
from .sections import evidence


HERE = Path(__file__).resolve().parent
READS = ("source_blob_reads", "source_scene_decodes", "source_mesh_faces_loaded",
         "indexed_surface_face_reads", "indexed_node_lookups", "indexed_node_db_reads")


def digest(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(data.encode()).hexdigest()


def invoke(client, name, **kwargs):
    reply = client.invoke(name, kwargs, expected_revision=client.revision)
    if reply["status"] != "ok":
        raise ValueError(f"{name} failed: {reply.get('error')}")
    return reply


def run_case(client, server, name, args, repeats):
    session = server.session
    original = session._section_evaluator
    search = name == "geometry-find-section"

    def old_evaluator(*args, **kwargs):
        return original(*args, **{**kwargs, "repeated_planes": False})

    def mode(arm):
        if arm == "previous":
            return patch.object(session, "_section_evaluator", old_evaluator)
        return nullcontext()

    def compact(result):
        section = result["section"] if search else result
        payload = {"final_evidence": evidence(section)}
        if search:
            for key in ("samples", "search_status", "stop_reason", "offset_m", "area_residual_m2"):
                payload[key] = result[key]
        return {"mcp_output_geometry_sha256": digest(payload),
                "area_m2": section["section_area_m2"], "final_contours": len(section["contours"]),
                "search_method": section["search_method"], "offset_m": result.get("offset_m"),
                "reads": {key: result["geometry_reads"][key] for key in READS}}

    arms = {arm: {"samples_ms": []} for arm in ("previous", "integrated")}
    for repeat in range(repeats):
        order = ("previous", "integrated") if repeat % 2 == 0 else ("integrated", "previous")
        for arm in order:
            session._store._cached_node.cache_clear()
            with mode(arm):
                started = perf_counter()
                reply = invoke(client, name, **args)
                elapsed = (perf_counter() - started) * 1000
            current = compact(reply["result"])
            if "output" in arms[arm] and current != arms[arm]["output"]:
                raise ValueError(f"Non-repeatable {name} result for {arm}")
            arms[arm]["output"] = current
            arms[arm]["samples_ms"].append(elapsed)
    kernel = measurements.measure_triangle_mesh_section
    for arm, row in arms.items():
        planes, work = [], []

        def audit_kernel(*args, **kwargs):
            result = kernel(*args, **kwargs)
            planes.append(evidence(result))
            work.append(result["triangles_tested"])
            return result

        session._store._cached_node.cache_clear()
        with mode(arm), patch.object(measurements, "measure_triangle_mesh_section", audit_kernel):
            reply = invoke(client, name, **args)
        if compact(reply["result"]) != row["output"]:
            raise ValueError("Instrumented audit disagrees with timed public call")
        row.update(median_ms=median(row["samples_ms"]), tested_per_plane=work,
                   triangles_tested=sum(work), all_planes_evidence_sha256=digest(planes),
                   execution_id=reply["execution_id"])
    before, after = arms.values()
    if (before["output"]["mcp_output_geometry_sha256"] != after["output"]["mcp_output_geometry_sha256"]
            or before["all_planes_evidence_sha256"] != after["all_planes_evidence_sha256"]
            or not after["tested_per_plane"]):
        raise ValueError(f"Regression in {name} samples, contours or face witnesses")
    if search and (after["triangles_tested"] >= before["triangles_tested"]
                   or after["output"]["search_method"] != "axis_face_ranges"):
        raise ValueError("Area search did not exercise and benefit from the batch path")
    if not search:
        prior = json.loads((HERE / "sections-results.json").read_text(encoding="utf8"))
        archived = prior["single_plane_pitch_controls"]["0.1"]["0.5"]
        if (before["output"] != after["output"] or after["output"]["reads"]["source_blob_reads"]
                or after["output"]["reads"]["indexed_surface_face_reads"] != archived["current"]["indexed_face_reads"]
                or after["all_planes_evidence_sha256"] != archived["evidence_sha256"]):
            raise ValueError("Q07 single-plane evidence or read cost differs from the pre-integration baseline")
    return {"operation": name, "arguments": args, "methods": arms}


def run(repeats):
    if repeats < 1:
        raise ValueError("Need at least one paired repeat")
    report = {"repeats": repeats, "endpoint": "stdio MCP -> loopback HTTP -> Session",
              "timing": "includes dispatch, persistence, JSON and geometry; excludes import and client startup",
              "cache": "clear application node cache before every query; OS and SQLite caches may be warm"}
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        server = stack.enter_context(create_server(db_path=Path(tmp) / "acceptance.sqlite3"))
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        for case, pitch, profile in (("q03", .25, "full"), ("q07", .1, "voxel")):
            client = stack.enter_context(open_project(url, "default", f"sections-{case}", tool_profile=profile,
                source_message="Verify official sphere sections and compare read costs on an isolated snapshot."))
            # Use the full-profile import so the paired indexed Q07 geometry uses the
            # same face and node index as the pre-integration single-plane control.
            importer = client if case == "q03" else full_client
            asset = invoke(importer, "import_model", source_path="GLTF/AI_Geometry_Input.glb",
                           part_ids=["A001"], voxel_size_m=pitch)["result"]
            report["source_sha256"] = asset["source"]["sha256"]
            placement = invoke(importer, "instantiate_geometry_asset", base_version=importer.world["version"],
                               entity_id=case, asset_ref=asset["asset_ref"], translation_m=[0, 0, 0])
            part, = asset["parts"]
            bottom = part["bounds_m"]["min"][2]
            args = {"entity_id": case, "part_id": "A001", "plane_normal": [0, 0, 1],
                    "branch": placement["state"]["branch"], "step": placement["state"]["head"]}
            if case == "q03":
                full_client = client
                name = "geometry-find-section"
                args.update(plane_point_m=[0, 0, bottom], target_area_m2=1, area_tolerance_m2=1e-7,
                            offset_range_m=[0, 1])
            else:
                name = "geometry-measure-section"
                invoke(client, "history_read", limit=0)
                args.update(plane_point_m=[0, 0, bottom + .5])
            report[case] = {"profile": profile, "pitch_m": pitch, **run_case(client, server, name, args, repeats)}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--out", type=Path, default=HERE / "integration-results.json")
    args = parser.parse_args()
    report = run(args.repeats)
    args.out.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    for case in ("q03", "q07"):
        for arm, result in report[case]["methods"].items():
            print(case, arm, f"{result['median_ms']:.1f} ms", result["triangles_tested"], "triangle tests")
