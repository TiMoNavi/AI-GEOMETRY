from contextlib import closing
from pathlib import Path

import pytest

from angrid.application.session import Session
from angrid.core.world import read_json
from angrid.persistence.records import replay
from angrid.protocol.tool_discovery import search_tools
from angrid.protocol.tools import tool_definitions


SINGLE = "instantiate_geometry_asset"
BATCH = "model-instantiate-geometry-assets"
EMPTY = Path(__file__).resolve().parents[1] / "examples/m1/empty.json"


@pytest.mark.parametrize("literal_only", [False, True])
def test_search_consolidates_placement_but_preserves_exact_and_legacy_catalogs(literal_only):
    catalog = tool_definitions()

    def names(definitions, query):
        return [item["name"] for item in search_tools(definitions, query, limit=20, literal_only=literal_only)]

    for query in ("instantiate asset", "place a geometry asset", "放置一个几何资产"):
        results = names(catalog, query)
        assert results[0] == BATCH
        assert SINGLE not in results
    assert names(catalog, SINGLE) == [SINGLE]
    legacy = [definition for definition in catalog if definition["name"] != BATCH]
    assert names(legacy, "instantiate asset")[0] == SINGLE
    assert names(legacy, BATCH) == []


def test_single_instance_and_one_batch_row_commit_equivalent_replayable_worlds():
    worlds = []
    for name in (SINGLE, BATCH):
        with closing(Session(read_json(EMPTY))) as session:
            created = session.invoke("geometry-create-plate", {}, expected_revision=session.revision)
            row = {"asset_ref": created["result"]["asset_ref"], "entity_id": "plate", "translation_m": [-1, 2, 0]}
            args = {"base_version": 0, **(row if name == SINGLE else {"instances": [row]})}
            reply = session.invoke(name, args, expected_revision=session.revision)
            assert reply["status"] == "ok", reply
            step = reply["result"]["step"]
            assert step["tool"] == name and step["args"] == args
            assert reply["state"]["selection"] == step["hit_ids"] == ["plate"]
            assert replay(session.record)[0] == session.world
            worlds.append(session.world)
    assert worlds[0] == worlds[1]
