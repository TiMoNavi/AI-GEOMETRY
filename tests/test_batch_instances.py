from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from math import cos, radians, sin
from pathlib import Path
from unittest.mock import patch

import pytest

from angrid.application.session import Session
from angrid.core.rotation import rotation_matrix
from angrid.core.world import read_json, world_poses
from angrid.geometry.editing.operations import MAX_BATCH_INSTANCES
from angrid.persistence.records import replay


BATCH = "model-instantiate-geometry-assets"
EMPTY = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"


def invoke(session, name, **args):
    reply = session.invoke(name, args, expected_revision=session.revision)
    assert reply["status"] == "ok", reply
    return reply


def test_batch_mixed_assets_and_rotated_parent_persist_in_one_history_step(tmp_path):
    path = tmp_path / "assembly.angrid"
    with closing(Session(read_json(EMPTY), db_path=path)) as session:
        assets = [invoke(session, "geometry-create-plate", width_m=w)["result"]["asset_ref"]
                  for w in (.0625, .09375, .125)]
        invoke(session, "geometry-create-assembly", base_version=0, entity_id="frame", translation_m=[2, 4, 0])
        invoke(session, "geometry-rotate", base_version=1, ids=["frame"], pivot_m=[2, 4, 0],
               axis="z", angle_deg=90)
        rows = []
        for i in range(180):
            theta = radians(2 * i)
            rows.append({"entity_id": f"member-{i}", "asset_ref": assets[i % 3], "parent_id": "frame",
                         "translation_m": [cos(theta), sin(theta), .25],
                         "rotation": {"axis": "z", "angle_deg": 2 * i}})
        request = {"base_version": 2, "instances": rows}
        revision = session.revision
        with patch.object(session._store, "get_asset", wraps=session._store.get_asset) as reads:
            reply = session.invoke(BATCH, request, expected_revision=revision, call_id="place")
            assert reads.call_count == 3
        assert reply["status"] == "ok", reply
        assert reply["state"]["head"] == reply["state"]["world_version"] == 3
        assert reply["state"]["revision"] == revision + 1
        assert len(reply["result"]["step"]["changes"]) == len(reply["state"]["selection"]) == 180
        assert session.invoke(BATCH, request, expected_revision=revision, call_id="place") == reply
        poses = world_poses(session.world)
        for i, row in enumerate(rows):
            theta = radians(2 * i)
            axes, origin = poses[row["entity_id"]]
            assert origin == pytest.approx((2 - sin(theta), 4 + cos(theta), .25))
            assert rotation_matrix(axes)[0] == pytest.approx((-sin(theta), -cos(theta), 0))
        placed = session.world
        assert replay(session.record)[0] == placed
        assert invoke(session, "history_undo")["state"]["head"] == 2
        assert len(session.world["entities"]) == 1
        invoke(session, "history_redo")
        assert session.world == placed
    with closing(Session(read_json(EMPTY), db_path=path)) as reopened:
        assert reopened.world == placed


def test_world_pose_batch_and_rejected_rows_leave_no_partial_placements():
    with closing(Session(read_json(EMPTY))) as session:
        ref = invoke(session, "geometry-create-plate")["result"]["asset_ref"]
        invoke(session, "geometry-create-assembly", base_version=0, entity_id="parent", translation_m=[3, 4, 1])
        invoke(session, "geometry-rotate", base_version=1, ids=["parent"], pivot_m=[3, 4, 1],
               axis="z", angle_deg=37)
        row = {"entity_id": "placed", "asset_ref": ref, "parent_id": "parent", "translation_m": [-1, 2, 0],
               "rotation": {"axis": [1, 0, 0], "angle_deg": 90}}
        invoke(session, BATCH, base_version=2, pose_space="world", instances=[row])
        axes, shift = world_poses(session.world)["placed"]
        assert shift == pytest.approx([-1, 2, 0])
        for actual, expected in zip(rotation_matrix(axes), [(1, 0, 0), (0, 0, -1), (0, 1, 0)]):
            assert actual == pytest.approx(expected, abs=1e-12)

        before, selected = session.world, session.selection
        new = {**row, "entity_id": "new"}
        for rejected in ([new, row], [new, new], [new, {**row, "entity_id": "b", "parent_id": "missing"}],
                         [new, {**row, "entity_id": "b", "asset_ref": "invalid"}], [],
                         [new] * (MAX_BATCH_INSTANCES + 1)):
            reply = session.invoke(BATCH, {"base_version": 3, "instances": rejected},
                                   expected_revision=session.revision)
            assert reply["status"] == "failed"
            assert reply["result"]["step"]["changes"] == []
            assert session.world == before and session.selection == selected


def test_competing_batches_use_one_revision():
    with closing(Session(read_json(EMPTY))) as session:
        ref = invoke(session, "geometry-create-plate")["result"]["asset_ref"]
        revision = session.revision

        def place(label):
            row = {"asset_ref": ref, "entity_id": label, "translation_m": [0, 0, 0]}
            return session.invoke(BATCH, {"base_version": 0, "instances": [row]},
                                  call_id=label, expected_revision=revision)

        with ThreadPoolExecutor(max_workers=2) as workers:
            a, b = workers.map(place, ["a", "b"])
        assert {a["status"], b["status"]} == {"failed", "ok"}
        assert (a if a["status"] == "failed" else b)["error_code"] == "revision_conflict"
        assert session.head == 1 and len(session.world["entities"]) == 1
