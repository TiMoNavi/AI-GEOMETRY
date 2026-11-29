from contextlib import closing
from copy import deepcopy

import pytest

from angrid.agent.cell_selection_evidence import link_cell_observations
from angrid.agent.project_evidence import collect_project_evidence, model_evidence
from angrid.agent.verifier import _supports
from angrid.application.documents import Documents
from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.transport.call_log import CallLog


def observation_calls():
    target = {"asset_ref": "asset-a", "entity_id": "entity-a", "part_id": "part-a"}
    parent = {"depth": 2, "morton": 15}
    child = {"depth": 4, "morton": 15 * 64 + 3}
    early = {"id": 16, "tool": "geometry-select-cells", "status": "ok",
             "started_at": "2026-10-20T05:30:21+00:00", "finished_at": "2026-10-20T05:30:22+00:00",
             "args": {"selection": target}, "result": {"branch": "main", "step": 8,
                 "selection": {**target, "regions": [parent, {"omitted_items": 10}]}}}
    followup = {"id": 18, "tool": "geometry-select-cells", "status": "ok",
                "started_at": "2026-10-20T05:30:23+00:00", "finished_at": "2026-10-20T05:30:24+00:00",
                "args": {"selection": {**target, "regions": [parent]}, "depth": 5},
                "result": {"branch": "main", "step": 8, "selection": {**target, "regions": [child]}, "cells": [child]}}
    return early, followup


def test_explicit_recursive_process_requires_both_citations_and_a_returned_descendant():
    first, second = observation_calls()
    link = link_cell_observations([second, first])[18]
    assert link == {"from": "call:16", "region": {"depth": 2, "morton": 15},
                    "observation": "descendant_cell", "child": {"depth": 4, "morton": 963}}
    records = [{**call, "kind": "tool_receipt", "record_id": f"call:{call['id']}"} for call in (first, second)]
    records[1]["observed_region_followup"] = link
    assert _supports("voxel_branch_followup", records)
    assert not _supports("voxel_branch_followup", records[:1])
    assert not _supports("voxel_branch_followup", records[1:])


@pytest.mark.parametrize("cell, expected", [
    ([4, 963, 4, 963], {"depth": 4, "morton": 963}),
    ([4, 963, 3, 120], {"depth": 3, "morton": 120}),
    ([4, 963, 2, 15], None),
    ([4, 963, None, None], None),
    ([4, 963], None),
])
def test_selected_region_and_evidence_beyond_generic_previews(cell, expected):
    first, second = observation_calls()
    target = first["args"]["selection"]
    generic_preview = [{"depth": 2, "morton": i} for i in range(6)] + [{"omitted_items": 1}]
    full = [[2, i] for i in range(6)] + [[2, 15]]
    first["result"]["selection"]["regions"] = generic_preview
    second["args"]["selection"]["regions"] = generic_preview
    second["result"]["cells"] = [{"omitted_items": 1}]
    first["cell_selections"] = [{**target, "path": "selection", "source": "result", "total": 7,
                                 "addresses": [address + address for address in full]}]
    second["cell_selections"] = [
        {**target, "path": "selection", "source": "request", "total": 7, "addresses": full},
        {**target, "path": "selection", "source": "result", "total": 1, "addresses": [cell]},
    ]
    link = link_cell_observations([first, second]).get(18)
    if expected:
        assert link["region"] == {"depth": 2, "morton": 15}
        assert link["child"] == expected
    else:
        assert link is None


def test_journal_and_project_review_link_seventh_region_without_sending_the_full_lists(tmp_path):
    target = {"entity_id": "entity-a", "part_id": "part-a", "asset_ref": "asset-a"}
    prior_regions = [{"depth": 2, "morton": i} for i in [0, 1, 2, 3, 4, 5, 15]]
    chosen_regions = [{"depth": 2, "morton": i} for i in [32, 33, 34, 35, 36, 37, 15]]
    child = {"depth": 4, "morton": 963}
    with closing(Session(new_world())) as session, closing(Documents(session, None)) as documents, \
            closing(CallLog(":memory:")) as journal:
        for chosen, returned in [(None, prior_regions), (chosen_regions, [child])]:
            args = {"selection": target if chosen is None else {**target, "regions": chosen}}
            call = journal.start("default", {"tool": "geometry-select-cells", "args": args}, "mcp", "run", None)
            cells = [{**address, "evidence_depth": address["depth"], "evidence_morton": address["morton"]}
                     for address in returned]
            call.finish({"status": "ok", "result": {"branch": "main", "step": 0,
                         "selection": {**target, "regions": returned}, "cells": cells}}, 200)
        evidence = collect_project_evidence(documents, journal, "default", ["run"], workspace=tmp_path)
        link = evidence["records"]["call:2"]["observed_region_followup"]
        assert link == {"from": "call:1", "region": prior_regions[-1], "observation": "descendant_cell",
                        "child": child}
        assert "cell_selections" not in evidence["records"]["call:2"]
        assert evidence["records"]["call:1"]["result"]["selection"]["regions"][-1] == {"omitted_items": 1}
        assert evidence["records"]["call:2"]["args"]["selection"]["regions"][-1] == {"omitted_items": 1}
        packet = model_evidence(evidence)
        assert packet["records"]["call:2"]["observed_region_followup"] == link


@pytest.mark.parametrize("change", ("other_asset", "other_part", "other_snapshot", "unscoped", "overlap",
                                    "no_evidence", "unrelated_child", "inherited_leaf", "repeated_parent",
                                    "failed", "placeholder"))
def test_totals_addresses_in_another_region_and_concurrent_reads_cannot_witness_followup(change):
    first, second = observation_calls()
    result = second["result"]
    if change == "other_asset":
        result["selection"]["asset_ref"] = "elsewhere"
    elif change == "other_part":
        result["selection"]["part_id"] = "other"
    elif change == "other_snapshot":
        result["step"] = 9
    elif change == "unscoped":
        del second["args"]["selection"]["regions"]
    elif change == "overlap":
        second["started_at"] = first["started_at"]
    elif change == "no_evidence":
        result.pop("cells")
        result["traversal"] = {"visited_nodes": 1000}
    elif change == "unrelated_child":
        result["cells"] = [{"depth": 4, "morton": 17}]
    elif change == "inherited_leaf":
        result["cells"][0].update(evidence_depth=2, evidence_morton=15)
    elif change == "repeated_parent":
        result["cells"] = deepcopy(first["result"]["selection"]["regions"])
    elif change == "failed":
        second["status"] = "failed"
    else:
        first["result"]["selection"]["regions"] = [{"omitted_items": 11}]
    assert not link_cell_observations([first, second])
