"""Compare two bounded region proposals on Q05 chair position 2 through the voxel MCP."""

import argparse
from contextlib import ExitStack
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from time import perf_counter

from angrid.geometry.io.glb_voxelization import voxelize_glb
from angrid.transport.server import create_server
from experiments.contest.anonymous_scene import prepare
from experiments.jev_recursive import fixture
from experiments.workbench.workbench_mcp_client import open_project
from .integration import invoke
from .ranking_cases import place_chair


def run(live):
    raw, truth = prepare(fixture.SOURCE, "C", 4101)
    layouts = json.loads((fixture.ROOT / "outputs/task05-acceptance/report.json").read_text(encoding="utf-8"))
    if layouts["source_sha256"] != truth["source_sha256"]:
        raise ValueError("Chair layout belongs to a different asset")
    delta = layouts["original_candidates_q05"]["position_2"]["from_original_delta_m"]
    mesh = place_chair(raw, truth, delta)
    asset = voxelize_glb(mesh, .1)
    part, = asset["parts"]
    tree = part["octree"]
    nodes = {(n["depth"], n["morton"]): n for n in tree["nodes"]}
    target = {i for i, (owner, _) in enumerate(truth["face_owner"]) if owner == "C040"}
    job = {"goal": "Look for parts of the same chair: a seat, backrest and legs. Prioritize regions "
                   "that together cover as much of the chair as possible.",
           "candidate_depth": 2, "observation_levels": 3, "region_budget": 2, "max_nodes": 16384}
    report = {"case": "Q05 position_2", "mesh_sha256": sha256(mesh).hexdigest(), "voxel_pitch_m": .1,
              "target_faces": len(target), "job": job, "profile": "voxel",
              "endpoint": "stdio MCP -> loopback HTTP -> AnGrid Session",
              "timing": "single sample per route, cold application node cache before ranking, excludes fixture setup",
              "methods": {}}
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        server = stack.enter_context(create_server(db_path=Path(tmp) / "trial.sqlite3"))
        with server.session.locked_store() as store, store.atomic():
            store.put_geometry_blob(asset["source_blob_ref"], mesh)
            store.put_asset(asset["asset_ref"], asset)
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        stack.callback(thread.join)
        stack.callback(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        client = stack.enter_context(open_project(url, "default", "chair-region-verification",
            source_message="Inspect two anonymous regions for the chair and verify the selected cells.",
            tool_profile="voxel"))
        state = invoke(client, "instantiate_geometry_asset", base_version=client.world["version"],
                       asset_ref=asset["asset_ref"], entity_id="room", translation_m=[0, 0, 0])["state"]
        subject = {"entity_id": "room", "part_id": part["part_id"], "asset_ref": asset["asset_ref"]}
        evidence_digest = None
        for strategy in (("local", "jev") if live else ("local",)):
            server.session._store._cached_node.cache_clear()
            start = perf_counter()
            ranked = invoke(client, "geometry-prioritize-cell-regions", **job, selection=subject, strategy=strategy,
                            branch=state["branch"], step=state["head"])
            proposed = perf_counter()
            result = ranked["result"]
            regions = result["selection"]["regions"]
            if result["status"] != "proposed" or len(regions) != job["region_budget"]:
                raise ValueError(f"Incomplete region proposal: {result['status']}")
            inputs = json.dumps([result["observation"], result["candidates"]], sort_keys=True).encode()
            digest = sha256(inputs).hexdigest()
            if evidence_digest is not None and digest != evidence_digest:
                raise ValueError("Strategies received different observations")
            evidence_digest = digest
            read = invoke(client, "geometry-select-cells", selection=result["selection"],
                          branch=result["branch"], step=result["step"], depth=tree["max_depth"],
                          states=["boundary"], max_nodes=65536)
            end = perf_counter()
            followup = read["result"]
            if not followup["traversal"]["complete"] or ranked["state"] != read["state"]:
                raise ValueError("Selected areas were not fully read on the pinned snapshot")
            if any(row["geometry_reads"][field] for row in (result, followup)
                   for field in ("source_mesh_faces_loaded", "source_blob_reads", "indexed_surface_face_reads")):
                raise ValueError("A query used source faces")
            # Only the offline scorer resolves returned occupancy witnesses to private face labels.
            seen = set()
            for cell in followup["cells"]:
                node = nodes[cell["evidence_depth"], cell["evidence_morton"]]
                seen.update(node.get("surface_refs", ()))
            report["methods"][strategy] = {
                "strategy_used": result["strategy_used"], "fallback_reason": result["fallback_reason"],
                "candidate_count": result["candidate_count"], "observations_sha256": digest,
                "eligible_candidate_count": result["eligible_candidate_count"],
                "unknown_only_count": result["unknown_only_count"],
                "selected_regions": regions, "selected_ids": result["selected_ids"],
                "chair_faces": len(target & seen), "other_faces": len(seen - target),
                "rank_node_reads": result["traversal"]["node_reads"],
                "fine_node_reads": followup["traversal"]["node_reads"],
                "execution_ids": [ranked["execution_id"], read["execution_id"]],
                "preparation_ms": round(result["preparation_ms"], 2),
                "rank_mcp_ms": round((proposed - start) * 1000, 2),
                "fine_mcp_ms": round((end - proposed) * 1000, 2),
                "total_mcp_ms": round((end - start) * 1000, 2), "jev": result.get("jev")}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Also run one Jev Choice request")
    parser.add_argument("--out", type=Path)
    options = parser.parse_args()
    report = run(options.live)
    output = json.dumps(report, indent=2, allow_nan=False)
    if options.out:
        options.out.write_text(output + "\n", encoding="utf-8")
    print(output)
