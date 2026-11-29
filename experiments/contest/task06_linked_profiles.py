"""Verify split-asset width/profile edits against exported triangles, including a reopened width change."""

import base64
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from angrid.application.documents import EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.protocol.tool_discovery import search_tools
from angrid.protocol.tool_profiles import VOXEL_TOOLS
from angrid.protocol.tools import tool_definitions
from experiments.contest.task06_acceptance import measure, read_geometry


ROOT = Path(__file__).resolve().parents[2]
SOURCES = {"fixed": "C-room-fixed-left", "floor": "C-floor", "back": "C-wall-back",
           "right": "C-wall-right", "art": "C-art", "frame": "C-window-frame", "pane": "C-window-pane"}
TOOL = "geometry-edit-linked-profiles"


def call(session, name, **args):
    receipt = session.invoke(name, args, expected_revision=session.revision)
    assert receipt["status"] == "ok", receipt.get("error")
    return receipt["result"]


def run():
    inputs = ROOT / "competition/比赛制作题目和文件路径描述/模型"
    catalog = [tool for tool in tool_definitions() if tool["name"] in VOXEL_TOOLS]
    assert search_tools(catalog, "等面积通孔和多个拆件轮廓联动")[0]["name"] == TOOL
    binding = {"reference_width_m": 4.8, "axis_u": [1, 0, 0], "axis_v": [0, 0, 1],
               "stretches": ["floor"], "translations": [{"part_id": "right", "factor": 1},
                                                        {"part_id": "art", "factor": 1},
                                                        {"part_id": "fixed", "factor": 0}],
               "rings": [{"id": "boundary", "part_id": "back", "ring_index": 0, "stretch_factor": 1},
                         {"id": "hole", "part_id": "back", "ring_index": 1, "move_factor": .5, "circle_source": "hole"},
                         {"id": "inside", "part_id": "frame", "ring_index": 1, "move_factor": .5,
                          "circle_source": "hole", "radial_offset_m": -.06}],
               "extrusions": [{"part_id": "back", "outer": "boundary", "holes": ["hole"]},
                              {"part_id": "frame", "outer": "hole", "holes": ["inside"]},
                              {"part_id": "pane", "outer": "inside"}],
               "profile_tolerance_m": .000002, "circle_sides": 128}
    results = []
    with TemporaryDirectory() as tmp:
        db, output = Path(tmp)/"room.angrid", Path(tmp)/"room.glb"
        with closing(Session(read_json(EMPTY_WORLD), db_path=db)) as session:
            members, placements = [], []
            for role, filename in SOURCES.items():
                imported = call(session, "import_model", source_path=str(inputs/(filename+".glb")), voxel_size_m=.1)
                ref = imported["asset_ref"]
                shift = [-imported["source"]["source_to_asset"][i] for i in (3, 7, 11)]
                placements.append(dict(entity_id=role, asset_ref=ref, translation_m=shift))
                members.append(dict(role=role, entity_id=role, asset_ref=ref))
            call(session, "model-instantiate-geometry-assets", base_version=0, instances=placements)
            initial = call(session, "model-export-geometry", mode="parts", surface="indexed")
            output.write_bytes(base64.b64decode(initial["content_base64"]))
            baseline = read_geometry(output)
        for width, shape in [(6., "source"), (6., "circle"), (5.4, "circle"), (5.73, "circle")]:
            with closing(Session.from_record(None, db_path=db)) as session:
                args = dict(binding=binding, members=members) if not results else {}
                started = perf_counter()
                receipt = call(session, TOOL, base_version=session.world["version"], owner_id="back",
                               width_m=width, profile_mode=shape, **args)
                elapsed = perf_counter()-started
                exported = call(session, "model-export-geometry", mode="parts", surface="indexed", verify_mesh=True)
                output.write_bytes(base64.b64decode(exported["content_base64"]))
                observed = measure(output, baseline, width, "square" if shape == "source" else "circle")
                assert len(exported["meshes"]) == 14
                results.append({"width_m": width, "mode": shape, "elapsed_s": elapsed,
                                "mesh_count": len(exported["meshes"]), "triangle_count": exported["triangle_count"],
                                "step": receipt["step"]["step"], "changes": receipt["step"]["geometry_edit"],
                                "reads": receipt["geometry_reads"], "export_measurement": observed})
    return {"status": "passed", "method": "Seven fixed split inputs, .1 m import pitch. Scripted public AnGrid "
            "tool edits with supplied role bindings. Each step reopens the project, exports its indexed triangles "
            "and independently measures the resulting model. Timings cover each edit call only.", "states": results}


if __name__ == "__main__":
    report = run()
    path = ROOT/"outputs/geometry-optimization-20261129/profiles.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    print([(state["width_m"], state["mode"], state["mesh_count"]) for state in report["states"]])
