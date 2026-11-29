"""Exercise the solver's MCP entry with a synthetic frame and removable cover."""
import asyncio
import json
import logging
import tempfile
import threading
from pathlib import Path
from uuid import uuid4

import trimesh

from angrid.importers.gltf import MODEL_ROOT
from angrid.transport.server import create_server
from experiments.contest.plan_task_packages import request
from tests.test_mcp import call_operation, mcp_client


def frame_glb():
    vertices = []
    faces = []
    rectangles = [
        (-1.5, 1.5, -1.5, -.5, 0), (-1.5, 1.5, .5, 1.5, 0),
        (-1.5, -.5, -.5, .5, 0), (.5, 1.5, -.5, .5, 0), (-.5, .5, -.5, .5, 1),
    ]
    for x0, x1, z0, z1, height in rectangles:
        start = len(vertices)
        vertices.extend([[x0, height, z0], [x1, height, z0], [x1, height, z1], [x0, height, z1]])
        faces.extend([[start, start + 1, start + 2], [start, start + 2, start + 3]])
    scene = trimesh.Scene()
    scene.add_geometry(trimesh.Trimesh(vertices=vertices, faces=faces, process=False),
                       node_name="fixture", geom_name="fixture")
    return scene.export(file_type="glb")


async def probe(url, source):
    async with mcp_client(url, profile="voxel", task_brief=True) as client:
        name = "geometry-measure-projection"
        descriptor = await client.call_tool("describe_tool", {"name": name})
        if descriptor.isError:
            return {"available": False, "reason": descriptor.content[0].text}
        state = (await call_operation(client, "history_read", {"limit": 0})).structuredContent["state"]

        async def run(operation, arguments, write=False):
            nonlocal state
            if write:
                arguments.update(session_id=state["session_id"], expected_revision=state["revision"],
                                 call_id=uuid4().hex)
            reply = await call_operation(client, operation, arguments)
            if reply.isError:
                raise RuntimeError(reply.content[0].text)
            receipt = reply.structuredContent
            state = receipt["state"]
            return receipt

        imported = await run("import_model", {"source_path": str(source), "voxel_size_m": .25}, True)
        await run("instantiate_geometry_asset", {"asset_ref": imported["result"]["asset_ref"], "entity_id": "fixture",
                                                 "translation_m": [4, -2, 1], "base_version": state["world_version"]}, True)
        cases = []
        for label, ids, expected, holes in [
            ("whole", None, 9, 0), ("rim", list(range(8)), 8, 1),
            ("one_bar", [0, 1], 3, 0), ("cover", [8, 9], 1, 0),
        ]:
            args = {"entity_id": "fixture", "part_ids": ["fixture"], "plane_normal": [0, 0, 1],
                    "plane_point_m": [4, -2, 1],
                    "source_message": "Measure the area and interior rings of the specified faces on the common plane."}
            if ids is not None:
                args["face_ids"] = ids
            receipt = await run(name, args)
            result = receipt["result"]
            reads = result["geometry_reads"]
            count = sum(len(p["holes_uv_m"]) for p in result["covered_regions"])
            area = result["projected_area_m2"]
            passed = abs(area - expected) < 1e-9 and count == holes and reads["source_blob_reads"] == 0
            cases.append(dict(case=label, expected_area_m2=expected, projected_area_m2=area,
                              expected_holes=holes, holes=count, face_ids=ids, geometry_reads=reads,
                              execution_id=receipt["execution_id"], passed=passed))
        return {"available": True, "cases": cases}


async def main():
    logging.disable(logging.INFO)
    async with mcp_client("http://127.0.0.1:5173", profile="voxel", task_brief=True) as client:
        d = await client.call_tool("describe_tool", {"name": "geometry-measure-projection"})
        before = {"available": not d.isError, "detail": d.content[0].text if d.isError else "available"}
    server = create_server()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory(dir=MODEL_ROOT) as td:
            source = Path(td) / "probe.glb"
            source.write_bytes(frame_glb())
            result = await probe(f"http://127.0.0.1:{server.server_port}", source)
            production = {}
            if before["available"]:
                base = "http://127.0.0.1:5173"
                project = request(base, "/api/documents", {"name": "标准流程实验 · 投影校准件"})
                document = project["document"]["id"]
                production = await probe(f"{base}/project/{document}/", source)
                production["project_id"] = document
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    report = {"workbench_at_time_of_probe": before, "fresh_backend_same_workspace": result,
              "workbench_measured": production}
    Path(__file__).with_name("projection.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(before, [(c["case"], c["projected_area_m2"], c["holes"], c["passed"]) for c in result["cases"]])
    assert all(c["passed"] for c in result["cases"])
    if before["available"]:
        assert all(c["passed"] for c in production["cases"])


if __name__ == "__main__":
    asyncio.run(main())
