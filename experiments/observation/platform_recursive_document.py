"""Build and verify a portable AnGrid document for the B002 local-refinement experiment.

Run from the repository root with python -m experiments.observation.platform_recursive_document.
"""

from contextlib import closing
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from angrid.application.documents import Documents, EMPTY_WORLD
from angrid.application.session import Session
from angrid.core.world import read_json
from experiments.observation.octree_slice_observation import raster


SOURCE = "GLTF/AI_Geometry_Input.glb"
OUTPUT = Path(__file__).resolve().parents[2] / ".angrid/previews/B002-platform-recursive.angrid"


def call(session, name, args, message=""):
    response = session.invoke(name, args, source_message=message, expected_revision=session.revision,
                              branch=session.branch, session_id=session.session_id)
    if response["status"] != "ok":
        raise RuntimeError(f"{name}: {response.get('error')}")
    return response["result"]


def observe(session, step, **options):
    observation = call(session, "geometry-observe-cells",
                       {"step": step, "entity_id": "B002", "part_id": "B002",
                        "levels": 17, "max_nodes": 4096, **options})
    if not observation["complete"]:
        raise ValueError("The requested slice or coarse survey exceeded the observation budget.")
    return observation


def survey_region(session):
    coarse = observe(session, 2)
    occupied = [cell["bounds_m"] for cell in coarse["cells"] if cell["state"] in ("solid", "boundary")]
    lower = [min(box["min"][axis] for box in occupied) for axis in range(3)]
    upper = [max(box["max"][axis] for box in occupied) for axis in range(3)]
    z = (lower[2] + upper[2]) / 2
    return [[*lower[:2], z], [*upper[:2], z]]


def create_history(session):
    model = call(session, "import_model", {"source_path": SOURCE, "voxel_size_m": .2,
                                           "part_ids": ["B001", "B002"]})
    matrix = model["source"]["source_to_asset"]
    # The importer rebases the combined asset. Reverse just that shift so its two
    # parts are instantiated at the official scene coordinates in AnGrid's Z-up axes.
    shift = [-matrix[index] for index in (3, 7, 11)]
    call(session, "instantiate_geometry_asset",
         {"base_version": session.world["version"], "entity_id": "B001",
          "asset_ref": model["asset_ref"], "translation_m": shift},
         "将官方 GLB 的 B001 与 B002 放入场景，初始格宽 0.20 m。")
    call(session, "geometry-extract-part",
         {"base_version": session.world["version"], "entity_id": "B001",
          "new_entity_id": "B002", "part_id": "B002"},
         "按原有部件拆出 B002 平台，保留两个部件的世界位置。")
    region = survey_region(session)
    for pitch in (.1, .05):
        prior = observe(session, session.head, axis="z", slice_m=region[0][2])
        _, previous_pitch, _, components = raster(prior)
        message = (f"在 {previous_pitch:.2f} m 格宽下，平台水平切片有 {len(components)} 个封闭空区候选。"
                   f"用源面将切片相交边界格细化至 {pitch:.2f} m。")
        result = call(session, "geometry-refine-region",
                      {"base_version": session.world["version"], "entity_id": "B002", "part_id": "B002",
                       "region_m": region, "target_cell_size_m": pitch,
                       "max_child_tests": 30_000, "max_triangle_tests": 180_000}, message)
        if not result["step"]["geometry_edit"]["met_surface_resolution"]:
            raise ValueError(f"Refinement did not reach {pitch} m.")


def verify_history(session):
    history = call(session, "history_read", {})
    assert history["branch"] == "main" and history["head"] == history["tip"] == 4
    original = call(session, "state_read", {"step": 1})
    entity, = original["world"]["entities"]
    original_asset = original["geometry_assets"][entity["geometry_ref"]]
    assert [p["part_id"] for p in original_asset["parts"]] == ["B001", "B002"]
    original_bounds = {name: call(session, "query_entity_bounds",
                                  {"step": 1, "entity_id": "B001", "part_id": name})["source_geometry_bounds_world_m"]
                       for name in ("B001", "B002")}
    region = survey_region(session)
    observations = []
    platform_refs = []
    rocket_refs = set()
    for step in (2, 3, 4):
        snapshot = call(session, "state_read", {"step": step})
        entities = {item["id"]: item for item in snapshot["world"]["entities"]}
        assert set(entities) == {"B001", "B002"}
        assert snapshot["world_version"] == step
        for name, item in entities.items():
            asset = snapshot["geometry_assets"][item["geometry_ref"]]
            assert [p["part_id"] for p in asset["parts"]] == [name]
            assert entity["translation_m"] == item["translation_m"]
            bounds = call(session, "query_entity_bounds", {"step": step, "entity_id": name, "part_id": name})
            assert bounds["source_geometry_bounds_world_m"] == original_bounds[name]
        rocket_refs.add(entities["B001"]["geometry_ref"])
        platform_refs.append(entities["B002"]["geometry_ref"])
        assert entities["B002"]["geometry_version"] == step - 2
        entry = snapshot["entry"]
        report = entry["geometry_edit"]
        if step == 2:
            assert entry["tool"] == "geometry-extract-part" and report["part_id"] == "B002"
        else:
            assert entry["tool"] == "geometry-refine-region"
            assert report["input_asset_ref"] == platform_refs[-2]
            assert report["asset_ref"] == platform_refs[-1] and report["met_surface_resolution"]
            assert entry["args"]["region_m"] == region
        observed = observe(session, step, axis="z", slice_m=region[0][2])
        _, pitch, _, components = raster(observed)
        assert observed["asset_ref"] == platform_refs[-1]
        observations.append((step, pitch, len(components), observed["returned_nodes"]))
    assert len(rocket_refs) == 1 and len(set(platform_refs)) == 3
    assert [row[1:3] for row in observations] == [(.2, 0), (.1, 2), (.05, 3)]
    return {"observations": observations, "platform_refs": platform_refs, "region_m": region,
            "translation_m": entity["translation_m"], "source_bounds_world_m": original_bounds}


def build(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as directory:
        staged = Path(directory) / output.name
        with closing(Documents(Session(read_json(EMPTY_WORLD)), None)) as documents:
            doc_id = documents.create("B001 火箭与 B002 发射台 · 递归观察")["id"]
            with documents.use(doc_id) as session:
                create_history(session)
            with documents.export_file(doc_id) as exported:
                copyfile(exported, staged)
        # Reopen in a new workspace through the same validated import as the workbench.
        with closing(Documents(Session(read_json(EMPTY_WORLD)), None)) as reopened:
            with staged.open("rb") as handle:
                restored = reopened.import_file(handle, staged.stat().st_size)
            with reopened.use(restored["id"]) as session:
                result = verify_history(session)
        staged.replace(output)
    return result


if __name__ == "__main__":
    report = build(OUTPUT)
    print(f"{OUTPUT} ({OUTPUT.stat().st_size:,} bytes)")
    for field, value in report.items():
        print(f"{field}: {value}")
