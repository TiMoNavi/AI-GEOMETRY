"""Solve 07 inside a new workbench document, through the same MCP tools the UI uses."""

import argparse
from pathlib import Path

import numpy as np

from experiments.replay.contest_mesh_edits import SOURCE, UP, call, cut_sphere, export_part, raise_cube
from experiments.workbench.workbench_mcp_client import open_project


def descend_to_top(session, part, bounds):
    top = bounds["max"][2]
    center = (np.array(bounds["min"][:2]) + bounds["max"][:2]) / 2
    pending = [(0, 0)]
    while pending:
        depth, morton = pending.pop()
        page = call(session, "geometry-observe-cells", **part, axis="z", slice_m=top, depth=depth,
                    morton=morton, levels=1, max_nodes=9,
                    note=f"沿顶面所在的水平切片，展开深度 {depth}、Morton {morton} 的一层子格。")
        assert page["complete"]
        children = [c for c in page["cells"] if c["depth"] == depth + 1
                    and c["state"] in ("mixed", "boundary")]
        children.sort(key=lambda c: np.linalg.norm(np.array(c["origin_m"][:2]) + c["size_m"] / 2 - center))
        pending.extend((c["depth"], c["morton"]) for c in reversed(children))
        root = page["cells"][0]
        if root["state"] != "boundary":
            continue
        offset = 0
        while offset is not None:
            leaf = call(session, "geometry-read-cell-surface", **part, depth=depth, morton=morton,
                        offset=offset, note="在最底层边界叶读取实际裁剪面片，核对面法向、维度和高度。")
            assert leaf["evidence"]["patch_coverage"] == "complete_for_source_mesh"
            for patch in leaf["patches"]:
                if (patch["dimension"] == 2 and np.allclose(patch["normal"], UP)
                        and np.allclose(np.array(patch["vertices_m"])[:, 2], top, atol=1e-9, rtol=0)):
                    print(f"  leaf ({depth},{morton}) at {root['size_m']} m, seed {patch['face_id']}")
                    return patch["face_id"]
            offset = leaf["next_offset"]
    raise RuntimeError("No top-facing source triangle in this slice.")


def solve(session, directory):
    if session.head != 0:
        raise ValueError("Select a new blank document for this two-part experiment.")
    asset = call(session, "import_model", source_path=SOURCE, part_ids=["A001", "A002"], voxel_size_m=.25,
                 note="从官方 GLB 读取原球与方体，建立 0.25 m 八叉树并保存叶格源面索引。")
    matrix = asset["source"]["source_to_asset"]
    call(session, "instantiate_geometry_asset", base_version=0, entity_id="model-A",
         asset_ref=asset["asset_ref"], translation_m=[-matrix[i] for i in (3, 7, 11)],
         note="在官方世界坐标放置模型 A，以此快照复查原网格。")
    cube = export_part(session, "model-A", "A002")
    sphere = export_part(session, "model-A", "A001")
    raise_cube(session, cube, directory, locate_seed=descend_to_top)
    cut_sphere(session, sphere, directory, keep_upper=True)
    for entity, part, expected in (("cube", "A002", 18.75), ("model-A", "A001", 3.530973694)):
        result = call(session, "geometry-measure-volume", branch="main", step=session.head,
                      entity_id=entity, part_id=part, method="source_mesh",
                      note="从成品历史步的闭合实体独立复测体积。")
        np.testing.assert_allclose(result["volume_m3"], expected, rtol=0, atol=1e-6)
    assert session.head == 4


def verify_independent_copy(session):
    """Fork at the original two-part model, cut only the sphere, then restore the display branch."""
    state = session.state
    assert (state["branch"], state["head"], state["tip"]) == ("main", 4, 4)
    try:
        for _ in range(3):
            call(session, "history_undo", note="回到原模型，建立只切球的独立实验分支。")
        assert session.head == 1
        original_cube = export_part(session, "model-A", "A002")
        original_sphere = export_part(session, "model-A", "A001")
        edit = cut_sphere(session, original_sphere, None, keep_upper=True)
        assert session.state["branch"] != "main" and session.head == 2
        cube = export_part(session, edit["remaining_entity_id"], "A002")
        np.testing.assert_array_equal(cube.triangles, original_cube.triangles)
        assert cube.volume == 15.625
        print(f"Sphere-only trial: {session.state['branch']}/{session.head}, cube stays at {cube.volume} m3.")
    finally:
        call(session, "history_switch", branch="main", note="返回同时展示两个成品的主线。")
        while session.head < 4 and session.state["can_redo"]:
            call(session, "history_redo", note="恢复主线成品展示。")
        assert session.head == 4


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5173")
    parser.add_argument("--document", required=True, help="empty document created in the workbench")
    parser.add_argument("--trace", default="official-07-mesh-edits")
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args()
    if args.output_dir:
        args.output_dir.mkdir(parents=True, exist_ok=True)
    with open_project(args.url, args.document, args.trace, "07 官方模型 A 网格编辑实测", tool_profile="full") as project:
        solve(project, args.output_dir)
        verify_independent_copy(project)
