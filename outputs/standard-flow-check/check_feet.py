"""Assessor follow-up: measure each contact patch using the live solver's own MCP profile."""
import asyncio
import json
from pathlib import Path

import numpy as np
from tests.test_mcp import call_operation, mcp_client


async def measure(doc, step):
    async with mcp_client(f"http://127.0.0.1:5173/project/{doc}/", profile="voxel", task_brief=True) as client:
        async def run(tool, obj, part, **args):
            response = await call_operation(client, tool, {"branch": "main", "step": step, "entity_id": obj,
                "part_id": part, "surface_policy": "indexed_only", **args})
            assert not response.isError, response.content
            receipt = response.structuredContent
            return receipt["execution_id"], receipt["result"]

        async def patches(obj, part):
            section_id, section = await run("geometry-measure-section", obj, part,
                plane_point_m=[0, 0, 0], plane_normal=[0, 0, 1])
            pending = set(section["coplanar_face_ids"])
            found = []
            while pending:
                face = min(pending)
                call, patch = await run("geometry-inspect-planar-patch", obj, part, seed_face_id=face)
                assert not patch["selected_face_ids_truncated"] and face in patch["selected_face_ids"]
                assert patch["rotation_axes"] == [1, 2, 3]
                pending.difference_update(patch["selected_face_ids"])
                shift = np.asarray(patch["translation_m"])
                found.append({"call": call, "faces": patch["selected_face_ids"], "area_m2": patch["patch_area_m2"],
                    "normal": patch["normal"], "world_bounds_m":
                        [(np.asarray(patch["bounds_m"][key]) + shift).tolist() for key in ("min", "max")]})
            return {"section_call": section_id, "patches": found}

        floor = await patches("C-room-static-open", "C001")
        chair = await patches("C-chair", "C040")
        assert len(floor["patches"]) == 1 and len(chair["patches"]) == 4
        slab = floor["patches"][0]
        lo, hi = np.asarray(slab["world_bounds_m"])
        assert slab["normal"] == [0, 0, 1] and lo[2] == hi[2]
        # A full rectangular top provides support everywhere within these XY bounds.
        assert abs(slab["area_m2"] - np.prod((hi - lo)[:2])) < 1e-7
        for foot in chair["patches"]:
            foot_lo, foot_hi = np.asarray(foot["world_bounds_m"])
            assert foot["normal"] == [0, 0, -1] and foot["area_m2"] > 0
            assert np.all(foot_lo[:2] >= lo[:2]) and np.all(foot_hi[:2] <= hi[:2])
            foot["gap_m"] = float(foot_lo[2] - hi[2])
            assert foot["gap_m"] == 0 and foot_lo[2] == foot_hi[2]
        return {"document": doc, "branch": "main", "step": step, "floor": floor, "chair": chair}


async def main():
    cases = [("91bd87b7d10d59b485f31cfef8c8dbfc", 3), ("ef4f82eb296a55fdbc967c3a0df2b299", 4)]
    reports = [await measure(doc, step) for doc, step in cases]
    path = Path(__file__).parent / "task08" / "foot-contact-check.json"
    path.write_text(json.dumps(reports, indent=2), encoding="utf-8")
    print([[p["gap_m"] for p in r["chair"]["patches"]] for r in reports])


if __name__ == "__main__":
    asyncio.run(main())
