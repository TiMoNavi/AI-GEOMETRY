from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from angrid.agent.planning_scene import prepare_planning_scene, solver_start_snapshot
from angrid.agent.project_evidence import collect_project_evidence
from angrid.agent.verifier import _supports
from angrid.application.documents import Documents
from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.importers.gltf import FIXED_INPUT_MODEL_ROOT
from angrid.importers.task_attachments import inspect_attachment
from angrid.persistence.project_data import DEFAULT_PROJECT_SETTINGS, create_task, read_task, save_task


@pytest.fixture
def documents(tmp_path):
    root = Path(__file__).resolve().parents[1]
    session = Session(read_json(root / "examples/m1/empty.json"), db_path=tmp_path / "default.db")
    docs = Documents(session, tmp_path / "default.db")
    try:
        yield docs
    finally:
        docs.close()
        session.close()


def test_two_uploads_at_file_pose_and_replanning_at_user_pose(documents):
    models = [(name, FIXED_INPUT_MODEL_ROOT / name) for name in ("A-cube.glb", "C-chair.glb")]
    def prepare():
        return prepare_planning_scene(documents, "default", models, DEFAULT_PROJECT_SETTINGS)

    with ThreadPoolExecutor(max_workers=2) as threads:
        first, repeat = threads.map(lambda _: prepare(), range(2))
    assert repeat == first
    assert first["entity_count"] == 2
    cube, chair = first["entities"]
    assert cube["parts"][0]["part_id"] == "A002"
    assert cube["world_translation_m"] == pytest.approx([-6.5, -1.25, 0])
    assert cube["parts"][0]["world_bounds_m"]["max"] == pytest.approx([-4, 1.25, 2.5])
    assert cube["parts"][0]["voxel_size_m"] == cube["parts"][0]["finest_cell_size_m"] == .1
    assert cube["parts"][0]["occupancy_semantics"] == "solid_volume"
    assert cube["parts"][0]["closed_mesh"] is True
    assert cube["parts"][0]["bounds_basis"] == "source_geometry_bounds_m"
    assert chair["parts"]
    with documents.use("default") as session:
        response = session.invoke("translate", {"ids": [cube["id"]], "unit": "m", "delta": [1, 0, 0],
                                  "base_version": session.world["version"]}, expected_revision=session.revision)
        assert response["status"] == "ok"
    moved = prepare()
    assert moved["step"] == first["step"] + 1
    assert moved["entities"][0]["world_translation_m"][0] == pytest.approx(-5.5)
    assert moved["entities"] == prepare_planning_scene(documents, "default", [], DEFAULT_PROJECT_SETTINGS)["entities"]


def test_solver_start_binds_live_cursor_and_refreshes_stale_or_absent_inventory(documents):
    cube = FIXED_INPUT_MODEL_ROOT / "A-cube.glb"
    scene = prepare_planning_scene(documents, "default", [(cube.name, cube)], DEFAULT_PROJECT_SETTINGS)
    with documents.use("default") as session, session.locked_store() as store:
        current = solver_start_snapshot(session, store, scene)
        assert current["inventory"] == "planning_scene"
        assert current["session_id"] == session.session_id
        assert current["revision"] == session.revision
        ref = scene["entities"][0]["asset_ref"]
        for other in (None, {**scene, "branch": "another"}):
            refreshed = solver_start_snapshot(session, store, other)
            assert refreshed["entities"] == [{"entity_id": scene["entities"][0]["id"], "asset_ref": ref}]
            assert refreshed["assets"][ref] == {"part_ids": ["A002"], "parts_omitted": 0}
        assert session.invoke("history_undo", {}, expected_revision=session.revision)["status"] == "ok"
        after_undo = solver_start_snapshot(session, store, scene)
        assert (after_undo["step"], after_undo["entities"], after_undo["assets"]) == (0, [], {})


def test_existing_instance_keeps_pose_and_absent_upload_stays_undone(documents):
    path = FIXED_INPUT_MODEL_ROOT / "A-cube.glb"
    with documents.use("default") as session:
        asset = session.invoke("import_model", {"source_path": str(path), "voxel_size_m": .25},
                               expected_revision=session.revision)["result"]
        session.invoke("instantiate_geometry_asset", {"asset_ref": asset["asset_ref"], "entity_id": "C-chair",
                       "translation_m": [1, 2, 3], "base_version": 0}, expected_revision=session.revision)
    models = [(path.name, path), ("C-chair.glb", FIXED_INPUT_MODEL_ROOT / "C-chair.glb")]
    scene = prepare_planning_scene(documents, "default", models, DEFAULT_PROJECT_SETTINGS)
    assert [m["entity_ids"] for m in scene["models"]] == [["C-chair"], ["C-chair-2"]]
    assert scene["entities"][0]["world_translation_m"] == [1, 2, 3]
    assert scene["entities"][0]["parts"][0]["finest_cell_size_m"] == .25
    with documents.use("default") as session:
        session.invoke("history_undo", {}, expected_revision=session.revision)
    after = prepare_planning_scene(documents, "default", models, DEFAULT_PROJECT_SETTINGS)
    assert after["step"] == 1
    assert after["models"][1]["status"] == "absent_from_current_snapshot"
    assert after["entity_count"] == 1
    with documents.use("default") as session:
        result = session.invoke("instantiate_geometry_asset", {"asset_ref": asset["asset_ref"], "entity_id": "C-chair-2",
                                "translation_m": [0, 0, 0], "base_version": session.world["version"]},
                                expected_revision=session.revision)
        assert result["status"] == "ok"
    replaced = prepare_planning_scene(documents, "default", models, DEFAULT_PROJECT_SETTINGS)
    assert replaced["entity_count"] == 2
    assert replaced["models"][1]["status"] == "geometry_changed"
    assert replaced["models"][1]["asset_ref"] != replaced["entities"][1]["asset_ref"]


def test_planning_scene_preserves_available_fields_of_older_part_inventory(documents, monkeypatch):
    path = FIXED_INPUT_MODEL_ROOT / "A-cube.glb"
    prepare_planning_scene(documents, "default", [(path.name, path)], DEFAULT_PROJECT_SETTINGS)
    with documents.use("default") as session, session.locked_store() as store:
        part_id = "A002"
        old_part = {"part_id": part_id, "voxel_size_m": .1, "closed_mesh": False,
                    "occupied_representation_bounds_m": {"min": [0, 0, 0], "max": [1, 1, 1]}}
        monkeypatch.setattr(store, "inventory_page", lambda *args: {"part_count": 1, "parts": [old_part]})
    scene = prepare_planning_scene(documents, "default", [], DEFAULT_PROJECT_SETTINGS)
    part = scene["entities"][0]["parts"][0]
    assert part["bounds_basis"] == "occupied_representation_bounds_m"
    assert part["world_bounds_m"]["min"] == pytest.approx(scene["entities"][0]["world_translation_m"])
    assert part["voxel_size_m"] == .1 and part["closed_mesh"] is False
    assert "finest_cell_size_m" not in part and "occupancy_semantics" not in part


def test_retry_and_independent_attachment_identity(documents, tmp_path):
    cube = FIXED_INPUT_MODEL_ROOT / "A-cube.glb"
    broken = tmp_path / "missing.glb"
    broken.write_bytes(b"invalid GLB")
    with pytest.raises(ValueError, match="missing.glb"):
        prepare_planning_scene(documents, "default", [(cube.name, cube), (broken.name, broken)], DEFAULT_PROJECT_SETTINGS)
    data = cube.read_bytes()
    broken.write_bytes(data)
    models = [(cube.name, cube), (broken.name, broken)]
    scene = prepare_planning_scene(documents, "default", models, DEFAULT_PROJECT_SETTINGS)
    assert scene["step"] == 2
    assert [m["entity_ids"] for m in scene["models"]] == [["A-cube"], ["missing"]]
    assert prepare_planning_scene(documents, "default", models, DEFAULT_PROJECT_SETTINGS) == scene
    with documents.use("default") as session, session.locked_store() as store:
        materials = [({"name": name, "file": f"{i}.glb", **inspect_attachment(name, data)}, data)
                     for i, (name, _) in enumerate(models)]
        create_task(store.db, "Verify the uploaded geometry", "", materials)
        state = read_task(store.db)
        state["planning_scene"] = scene
        save_task(store.db, state)
    records = collect_project_evidence(documents, None, "default", [], workspace=tmp_path)["records"]
    source = records["input:default:0.glb"]
    snapshot = records["snapshot:default:main:2"]
    assert source["source_sha256"] == scene["models"][0]["sha256"]
    assert _supports("unchanged_geometry", [source, snapshot])
    assert not _supports("unchanged_geometry", [source, {**snapshot, "entities": [snapshot["entities"][1]]}])
    assert not _supports("geometry", [source])
    assert not _supports("relation", [source])
    with documents.use("default") as session, session.locked_store() as store:
        store.db.execute("UPDATE project_attachments SET data=? WHERE file='0.glb'", (b"different",))
    records = collect_project_evidence(documents, None, "default", [], workspace=tmp_path)["records"]
    assert "input:default:0.glb" not in records
