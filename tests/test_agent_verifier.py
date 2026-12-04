from contextlib import closing
from copy import deepcopy
from hashlib import sha256
import json
from types import SimpleNamespace

import httpx
import pytest

from angrid.agent.config import AgentConfig
from angrid.agent.project_evidence import model_evidence
from angrid.agent.slice_evidence import slice_cell_evidence
from angrid.agent.verifier import _supports, collect_project_evidence, run_task_verifier
from angrid.application.documents import Documents
from angrid.application.session import Session
from angrid.core.world import new_world
from angrid.transport.call_log import CallLog


SNAPSHOT = {"document_id": "default", "branch": "main", "step": 1}
REF = "snapshot:default:main:1"
EVIDENCE = {"snapshots": [{**SNAPSHOT, "record": REF}], "project_heads": {"default": {"head": 1}},
            "records": {REF: {"kind": "project_snapshot", "current": True, "entity_count": 1},
                        "call:5": {"kind": "solver_note", "status": "ok"},
                        "call:7": {"kind": "tool_receipt", "status": "failed"}}}
REQ = {"requirement_id": "R1", "requirement": "项目包含一个部件", "source": "核对工程部件", "evidence_kind": "state"}
CHECK = {"requirement_id": "R1", "requirement": "项目包含一个部件", "status": "passed", "evidence": [REF], "reason": "快照有 1 个部件"}
PASS = {"status": "passed", "summary": "通过", "checks": [CHECK], "feedback": "",
        "requires_model_export": False, "exports": []}
JOB = {**SNAPSHOT, "entity_ids": [], "part_ids": [], "filename": "model.glb", "surface": "exact"}


def test_truncated_ascii_preview_keeps_all_journalled_cells_for_verifier():
    scope = {"branch": "main", "step": 1, "geometry_version": 0, "world_version": 1}
    subject = {"entity_id": "p", "part_id": "mesh", "asset_ref": "sha256:a"}
    trace = {**scope, **subject, "operation": "geometry-select-cells", "call_id": 17, "capture_complete": True,
             "traversal_complete": True, "selected_count": 16, "event_count": 16}
    call = {"id": 17, "tool": trace["operation"], "status": "ok", "visualization": {"operation_trace": trace},
            "result": {**scope, "subject": subject, "ascii_slice": {"rows": ["~"] * 6 + [{"omitted_items": 10}]}}}
    events = [{"action": "select", "depth": 4, "morton": sum(((y >> i) & 1) << (3*i + 1) for i in range(4)),
               "state": "boundary"} for y in range(16)]
    page = {"events": events, "total": 16}
    calls = SimpleNamespace(event_page=lambda doc, call_id, offset, limit: page)
    cells = slice_cell_evidence(calls, "project", call)
    record = {"kind": "tool_receipt", **call, "args": {"long": "x" * 3600}}
    assert not _supports("geometry", [record])
    record["slice_cells"] = cells
    assert _supports("geometry", [record])
    assert not _supports("face_contact", [record])
    compact = model_evidence({"records": {"call:17": record}})["records"]["call:17"]
    assert compact["detail_limited"]
    assert compact["slice_cells"]["selected_cells_xyz"]["D4 boundary"].split() == [
        f"(0,{y},0)" for y in range(16)]
    events.pop(8)
    assert slice_cell_evidence(calls, "project", call) is None
    page["events"] = [*events, events[0]]
    trace["capture_complete"] = False
    assert slice_cell_evidence(calls, "project", call) is None


def test_committed_motion_supports_reported_transform_but_not_contact():
    from angrid.agent.verifier import _supports
    edit = {"kind": "tool_receipt", "tool": "translate", "status": "ok",
            "before": {"head": 2, "world_version": 2}, "after": {"head": 3, "world_version": 3},
            "result": {"step": {"step": 3, "tool": "translate", "status": "ok", "version_before": 2,
                                "version_after": 3, "changes": {"count": 1},
                                "args": {"ids": ["part"], "delta": [0, 0, -.25], "unit": "m"}}}}
    assert _supports("geometry", [edit])
    assert not _supports("face_contact", [edit])
    edit["after"]["head"] = 2
    assert not _supports("geometry", [edit])


def test_state_read_with_selected_entity_list_is_not_a_measured_pose():
    from angrid.agent.verifier import _supports
    receipt = {"kind": "tool_receipt", "status": "ok", "tool": "state_read",
               "result": {"selection": ["part"], "step": 2}}
    assert not _supports("change", [receipt])
    assert not _supports("unchanged_geometry", [receipt])


def test_numeric_observations_and_relations_need_matching_evidence():
    receipt = {"kind": "tool_receipt", "status": "ok", "tool": "import_model", "result": {"asset_ref": "ref"}}
    assert not _supports("geometry", [receipt])
    area = {**receipt, "tool": "geometry-measure-section", "result": {"section_area_m2": 1}}
    assert _supports("geometry", [area])
    assert not _supports("relation", [area])
    located = {"kind": "tool_receipt", "status": "ok", "tool": "geometry-locate-cell-anchor", "document_id": "d"}
    pose = {"branch": "main", "step": 1, "point_world_m": [0, 0, 0]}
    first = {**located, "result": pose}
    second = {**located, "result": {**pose, "point_world_m": [2, 0, 0]}}
    assert _supports("relation", [first, second])
    second["result"]["step"] = 2
    assert not _supports("relation", [first, second])


def test_change_from_complete_sections_in_one_part_history():
    def section(step, width):
        return {"kind": "tool_receipt", "status": "ok", "tool": "geometry-measure-section", "document_id": "doc",
                "result": {"entity_id": "wall", "part_id": "panel", "branch": "main", "step": step,
                           "coordinate_space": "world", "complete_for_section": True,
                           "plane_point_m": [0, 0, 1], "plane_normal": [0, 0, 1]},
                "world_witness": {"partial_replay": False, "segments": [[[0, 0, 1], [width, 0, 1]]]}}

    before, after = section(1, 3), section(2, 4)
    assert _supports("change", [before, after])
    assert not _supports("change", [before, section(2, 3)])
    for key, value in (("step", 1), ("branch", "other"), ("part_id", "other"),
                       ("plane_point_m", [0, 0, 2]), ("complete_for_section", False)):
        changed = {**after, "result": {**after["result"], key: value}}
        assert not _supports("change", [before, changed])
    assert not _supports("change", [before, {**after, "document_id": "copy"}])
    after["world_witness"]["partial_replay"] = True
    assert not _supports("change", [before, after])


def test_complete_and_partial_sweeps_as_angle_measurements():
    receipt = {"kind": "tool_receipt", "status": "ok", "tool": "motion-check-rotation",
               "result": {"complete": True, "angle_range_deg": [0, 90], "overlap_intervals_deg": [],
                          "unresolved_intervals_deg": []}}
    assert _supports("geometry", [receipt])
    assert not _supports("change", [receipt])
    receipt["result"]["unresolved_intervals_deg"] = [[15, 20]]
    assert not _supports("geometry", [receipt])


def test_measurements_in_other_copies_get_a_bounded_review_summary():
    def receipt(tool, data):
        return {"kind": "tool_receipt", "document_id": "d", "status": "ok", "tool": tool, "result": data}
    anchor = receipt("geometry-locate-cell-anchor", {"point_world_m": [2, 3, 0], "text": "x" * 1700})
    patch = receipt("geometry-inspect-planar-patch", {"patch_area_m2": .003, "normal": [0, 0, -1], "large": "x" * 1200})
    evidence = {"records": {"call:1": anchor, "call:2": patch}}
    visible = model_evidence(evidence, max_chars=2000)["records"]
    assert visible["call:1"] == anchor
    assert visible["call:2"]["detail_limited"] and visible["call:2"]["result"] == {
        "patch_area_m2": .003, "normal": [0, 0, -1]}


def test_two_projection_boundaries_must_use_the_same_frame_and_snapshot():
    base = {"kind": "tool_receipt", "status": "ok", "tool": "geometry-measure-projection", "document_id": "p"}
    result = {"entity_id": "scene", "part_ids": ["floor"], "source_complete": True, "covered_regions": [{"area_m2": 3}],
              "plane_point_m": [0, 0, 0], "axis_u": [1, 0, 0], "axis_v": [0, 1, 0], "branch": "main", "step": 1}
    floor = {**base, "result": result}
    chair = {**base, "result": {**result, "part_ids": ["chair"]}}
    assert _supports("relation", [floor, chair])
    assert not _supports("relation", [floor, floor])
    for patch in ({"axis_v": [0, 0, 1]}, {"step": 2}, {"source_complete": False}, {"coverage_window_uv_m": [0, 1]}):
        assert not _supports("relation", [floor, {**chair, "result": {**chair["result"], **patch}}])


def test_separation_requires_two_distinct_source_bounds_in_one_snapshot():
    base = {"kind": "tool_receipt", "status": "ok", "tool": "query_entity_bounds", "document_id": "copy"}
    a = {"branch": "main", "step": 3, "entity_id": "room", "part_id": "wall", "unit": "m",
         "source_geometry_bounds_world_m": {"min": [0, 0, 0], "max": [1, 2, 3]}}
    b = {**a, "part_id": "chair", "source_geometry_bounds_world_m": {"min": [2, 0, 0], "max": [3, 1, 1]}}
    def supported(other, doc="copy"):
        return _supports("relation", [{**base, "result": a}, {**base, "document_id": doc, "result": other}])
    assert supported(b)
    assert not supported(b, doc="other")
    for change in ({"step": 2}, {"part_id": "wall"}, {"unit": "mm"}, {"source_geometry_bounds_world_m": None},
                   {"source_geometry_bounds_world_m": a["source_geometry_bounds_world_m"]}):
        assert not supported({**b, **change})


def test_projection_and_section_keep_world_coordinates_and_scope():
    from angrid.agent.project_evidence import _world_witness
    address = {"branch": "main", "step": 1, "entity_id": "room", "coordinate_space": "world",
               "plane_point_m": [0, 0, 0], "plane_normal": [0, 0, 1]}
    edges = [[[0, i, 0], [1, i, 0]] for i in range(8)]
    ring = [[[2, 0, 0], [2, 1, 0], [3, 1, 0], [2, 0, 0]]]
    def receipt(tool, result, replay):
        row = {"kind": "tool_receipt", "tool": tool, "status": "ok", "document_id": "doc", "result": result,
               "visualization": {"evidence": replay}}
        row["world_witness"] = _world_witness(row)
        return row
    wall = receipt("geometry-measure-section", {**address, "part_id": "wall", "complete_for_section": True},
                   {"segments": edges})
    seat = receipt("geometry-measure-projection", {**address, "part_ids": ["chair"], "source_complete": True,
                   "covered_regions": [{"holes_uv_m": []}], "axis_u": [1, 0, 0], "axis_v": [0, 1, 0]}, {"polygons": ring})
    assert wall["world_witness"]["segments"] == edges
    assert _supports("relation", [seat, wall])
    assert not _supports("relation", [seat, {**wall, "document_id": "unrelated"}])
    for change in ({"step": 2}, {"part_id": "chair"}, {"complete_for_section": False},
                   {"coordinate_space": "asset_local"}, {"plane_normal": [0, 1, 0]}):
        other = receipt(wall["tool"], {**wall["result"], **change}, {"segments": edges})
        assert not _supports("relation", [seat, other])
    for bad in ({"segments": edges, "omitted_vertices": 10}, {"segments": edges * 10},
                {"segments": [[[0, 0, 0], [0, float("nan"), 0]]]}):
        assert not _supports("relation", [seat, receipt(wall["tool"], wall["result"], bad)])


def test_whole_minimum_and_repeated_seed_on_same_foot_do_not_witness_face_contact():
    minimum = {"kind": "tool_receipt", "tool": "geometry-locate-bounds", "status": "ok",
               "result": {"world_bounds_m": [[0, 0, 0], [1, 1, 1]]}}
    patch = {"kind": "tool_receipt", "tool": "geometry-inspect-planar-patch", "status": "ok",
             "args": {"seed_face_id": 58}, "result": {"entity_id": "chair", "part_id": "legs",
             "selected_face_ids": [58, 59], "normal": [0, 0, -1], "plane_point_m": [1, 1, 0], "patch_area_m2": .003}}
    again = {**patch, "args": {"seed_face_id": 59}, "result": {**patch["result"], "selected_face_ids": [59, 58]}}
    assert not _supports("face_contact", [minimum])
    assert not _supports("face_contact", [minimum, patch, again])


def test_citation_selection_distinguishes_receipts_from_measurements_and_follows_note_links():
    records = {f"call:{i}": {"kind": "tool_receipt", "status": "ok", "tool": "example", "result": {"v": i}}
               for i in range(1, 21)}
    records["call:18"] = {"kind": "solver_note", "tool": "project-save-finding", "status": "ok",
                          "result": {"evidence_call_ids": ["12", "999", {"omitted_items": 1}]}}
    claim = ("3.0 m，回执 **8–10、15**。工程事实 **17**。 `call:14`。\n"
             "| 状态 | 验收事实回执 |\n|---|---|\n| 1 | **18** |")
    packet = model_evidence({"records": records}, max_chars=800, solver_claim=claim)
    expected = {f"call:{i}" for i in (8, 9, 10, 12, 14, 15, 17, 18)}
    assert expected <= packet["records"].keys()
    assert "call:3" in packet["record_catalog"] and "call:999" not in packet["record_catalog"]


def test_nested_note_citations_handle_cycles_and_ignore_links_from_failed_notes():
    from angrid.agent.project_evidence import _cited_calls

    records = {f"call:{i}": {"kind": "solver_note", "status": "ok", "result": {"evidence_call_ids": refs}}
               for i, refs in [(1, ["2"]), (2, ["1", "3", "4"]), (4, ["5"])]}
    records["call:3"] = {"kind": "tool_receipt", "status": "ok"}
    records["call:4"]["status"] = "failed"
    records["call:5"] = {"kind": "tool_receipt", "status": "ok"}
    assert _cited_calls("call:1", records) == ({"call:1"}, {"call:2", "call:3", "call:4"})


def test_slash_separated_receipts_in_measurement_table():
    from angrid.agent.project_evidence import _cited_calls

    refs = {f"call:{i}": {"kind": "tool_receipt"} for i in (7, 8, 11, 12, 21, 22)}
    table = "| 快照 | 面片回执（框／墙） | 间隙／覆盖回执 |\n|---|---|---|\n| 7/8 | `11`／`12` | 21/22 |"
    cited, _ = _cited_calls(table, refs)
    assert cited == {"call:11", "call:12", "call:21", "call:22"}


def test_fork_pose_and_source_shape_need_linked_instances():
    source = {"kind": "project_snapshot", "current": True, "document_id": "p", "branch": "main", "step": 3,
              "entities": [{"id": "chair", "geometry_ref": "asset", "translation_m": [1, 0, 0]}]}
    child = {**source, "document_id": "c", "step": 4}
    assert not _supports("preserved_pose", [source, child])
    child["fork_source"] = {"document_id": "p", "branch": "main", "step": 3}
    assert _supports("preserved_pose", [source, child])
    assert not _supports("change", [source, child])
    prepared = {"kind": "prepared_attachment", "document_id": "p", "branch": "main", "step": 2,
                "entity_id": "chair", "asset_ref": "asset", "source_placement_m": [1, 0, 0]}
    assert _supports("preserved_pose", [prepared, source])
    assert _supports("unchanged_geometry", [prepared, child])
    child["entities"] = [{**source["entities"][0], "translation_m": [0, 0, 0]}]
    assert not _supports("preserved_pose", [source, child])
    assert _supports("change", [source, child])
    assert _supports("preserved_orientation", [source, child])
    child["entities"][0]["geometry_ref"] = "replacement"
    assert not _supports("unchanged_geometry", [prepared, child])


def verify(monkeypatch, answer, *, evidence=None, allow_exports=True, requirements=None):
    if requirements is None:
        requirements = [REQ]
    def service(request):
        payload = json.loads(request.content)
        assert payload["store"] is False and payload["tools"] == [] and "previous_response_id" not in payload
        material = json.loads(payload["input"][0]["content"][0]["text"])
        assert material["original_task"] == "核对工程部件。"
        assert material["solver_claim"] == "全部成功" and material["user_constraints"] == "单位 m"
        assert material["can_request_model_exports"] is allow_exports
        assert ("exports" in payload["text"]["format"]["schema"]["properties"]) is allow_exports
        item = payload["text"]["format"]["schema"]["properties"]["checks"]["items"]
        assert REF in item["properties"]["evidence"]["items"]["enum"]
        assert "solver_image_paths" not in material
        assert "OPTIONAL_METHOD" not in str(material)
        response = {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(answer, ensure_ascii=False)}]}]}
        return httpx.Response(200, json=response)

    original = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(service), **kwargs))
    return run_task_verifier({"task_statement": "核对工程部件。", "task_constraints": "单位 m",
                              "solution_guidance": "OPTIONAL_METHOD", "brief": {"steps": ["OPTIONAL_METHOD"]}}, "全部成功",
                             evidence or EVIDENCE, AgentConfig("http://127.0.0.1", "test", "low", "key"),
                             allow_exports=allow_exports, requirements=requirements)


@pytest.mark.parametrize("refs", [[], ["call:5"], ["call:7"], ["call:999"], [REF, "call:999"]])
def test_solver_notes_failures_and_invented_citations_cannot_support_a_pass(monkeypatch, refs):
    result = verify(monkeypatch, {**PASS, "checks": [{**CHECK, "evidence": refs}]})
    assert result["status"] == result["checks"][0]["status"] == "needs_revision"
    assert result["feedback"]


@pytest.mark.parametrize("mode", ["read", "skip", "unknown", "note", "failed"])
def test_review_reads_scoped_omitted_evidence_before_acceptance(monkeypatch, mode):
    import angrid.agent.verifier as verifier
    extra = {"kind": "tool_receipt", "tool": "geometry-locate-bounds", "status": "ok",
             "document_id": "copy", "result": {"world_bounds_m": [[0, 0, 0], [1, 1, 1]]}}
    if mode == "note":
        extra.update(kind="solver_note", tool="project-save-finding")
    if mode == "failed":
        extra.update(status="failed", error="measurement failed")
    evidence = deepcopy(EVIDENCE)
    evidence["records"]["call:29"] = extra
    packets = []

    def pack(source, *, solver_claim):
        return {**source, "records": {REF: source["records"][REF]},
                "record_catalog": {"call:29": {"kind": extra["kind"], "status": extra["status"]}}}

    async def respond(_config, payload, _timeout):
        content = payload["input"][0]["content"]
        schema = payload["text"]["format"]["schema"]["properties"]
        packets.append(len(content))
        if len(packets) == 1:
            assert schema["evidence_requests"]["items"]["enum"] == ["call:29"]
            assert "call:29" not in schema["checks"]["items"]["properties"]["evidence"]["items"]["enum"]
            if mode != "skip":
                return {**PASS, "status": "request_evidence", "checks": [],
                        "evidence_requests": ["call:999" if mode == "unknown" else "call:29"]}
        else:
            assert json.loads(content[-1]["text"])["requested_records"] == {"call:29": extra}
            assert "call:29" in schema["checks"]["items"]["properties"]["evidence"]["items"]["enum"]
        return {**PASS, "checks": [{**CHECK, "evidence": ["call:29"]}]}

    monkeypatch.setattr(verifier, "model_evidence", pack)
    monkeypatch.setattr(verifier, "_request_review", respond)
    args = ({"task_statement": "check"}, "claim", evidence, AgentConfig("http://localhost", "m", "low", "key"))
    if mode == "unknown":
        with pytest.raises(ValueError, match="目录外"):
            run_task_verifier(*args, requirements=[REQ])
    else:
        verdict = run_task_verifier(*args, requirements=[REQ])
        assert verdict["status"] == ("passed" if mode == "read" else "needs_revision")
        assert packets == ([1] if mode == "skip" else [1, 2])


def test_snapshot_can_verify_read_only_question(monkeypatch):
    result = verify(monkeypatch, PASS)
    assert result["status"] == "passed" and result["checks"] == [{**CHECK, **REQ}]


@pytest.mark.parametrize("case", ["translated", "rotated", "different_asset", "unrelated", "failed_receipt"])
def test_orientation_receipts_resolve_the_measured_instance_across_a_fork(monkeypatch, case):
    evidence = deepcopy(EVIDENCE)
    records = evidence["records"]
    chair = {"id": "chair", "geometry_ref": "chair-mesh", "translation_m": [0, 0, 0]}
    wall = {**chair, "id": "wall"}
    records[REF].update(**SNAPSHOT, entities=[chair, wall])
    moved = {**chair, "translation_m": [1, 0, 0]}
    if case == "rotated":
        moved["rotation_axes"] = [-2, 1, 3]
    if case == "different_asset":
        moved["geometry_ref"] = "replacement"
    child = {"kind": "project_snapshot", "document_id": "copy", "branch": "main", "step": 2,
             "entities": [moved, wall]}
    if case != "unrelated":
        child["fork_source"] = SNAPSHOT
    child_ref = "snapshot:copy:main:2"
    records[child_ref] = child
    for ref, snap in [("call:1", records[REF]), ("call:2", child)]:
        records[ref] = {"kind": "tool_receipt", "tool": "geometry-transform-datum",
                        "status": "failed" if ref == "call:2" and case == "failed_receipt" else "ok",
                        "document_id": snap["document_id"], "result": {"branch": "main", "step": snap["step"],
                        "source_entity_id": "chair", "target_entity_id": None,
                        "datum": {"kind": "direction", "direction": [0, 0, 1]}}}
    result = verify(monkeypatch, {**PASS, "feedback": "无需返工。",
                                  "checks": [{**CHECK, "evidence": ["call:1", "call:2"]}]},
                    requirements=[{**REQ, "evidence_kind": "preserved_orientation"}], evidence=evidence)
    if case == "translated":
        assert result["status"] == "passed" and {REF, child_ref} <= set(result["checks"][0]["evidence"])
    else:
        assert result["status"] == "needs_revision"
        assert "R1" in result["feedback"] and "无需返工" not in result["feedback"]


@pytest.mark.parametrize("filename,kind,expected", [
    ("room.py", "model_or_generator", "passed"), ("room.py", "model_file", "needs_revision"),
    ("notes.md", "model_or_generator", "needs_revision")])
def test_generator_alternative_keeps_model_only_deliveries_strict(monkeypatch, filename, kind, expected):
    ref = "file:" + filename
    evidence = deepcopy(EVIDENCE)
    evidence["records"][ref] = {"kind": "workspace_file", "file": filename, "bytes": 108}
    report = {**PASS, "checks": [{**CHECK, "evidence": [ref]}]}
    assert verify(monkeypatch, report, evidence=evidence, requirements=[{**REQ, "evidence_kind": kind}])["status"] == expected


@pytest.mark.parametrize(("extra_ref", "decision", "expected"), [
    ("call:5", "passed", "passed"), ("call:987654", "passed", "needs_revision"),
    ("call:5", "needs_revision", "needs_revision")])
def test_annotated_evidence_enforces_every_citation(monkeypatch, extra_ref, decision, expected):
    annotated = f"{REF}、{extra_ref}：已有记录和补充说明。"
    report = {**PASS, "status": decision,
              "checks": [{**CHECK, "status": decision, "evidence": [annotated, REF + "：工程原始记录。"]}]}
    result = verify(monkeypatch, report)
    assert result["status"] == expected and result["checks"][0]["evidence"] == [REF, extra_ref]


@pytest.mark.parametrize(("allow", "step", "status"), [(True, 1, "request_exports"), (True, 99, "needs_revision"),
                                                        (False, 1, "needs_revision")])
def test_verifier_must_select_known_snapshot_and_only_once(monkeypatch, allow, step, status):
    report = {**PASS, "status": "request_exports", "requires_model_export": True, "exports": [{**JOB, "step": step}]}
    assert verify(monkeypatch, report, allow_exports=allow)["status"] == status


@pytest.mark.parametrize(("ref", "status"), [(REF, "needs_revision"), ("export:model.glb", "passed")])
def test_model_delivery_requires_citing_independent_readback(monkeypatch, ref, status):
    evidence = deepcopy(EVIDENCE)
    evidence["records"]["export:model.glb"] = {"kind": "verified_export", "triangle_count": 12,
                                               "document_id": "default", "branch": "main", "step": 1}
    review = {**PASS, "requires_model_export": True, "checks": [{**CHECK, "evidence": [ref]}]}
    assert verify(monkeypatch, review, evidence=evidence, allow_exports=False)["status"] == status


@pytest.mark.parametrize(("status", "expected"), [("passed", "request_exports"), ("needs_revision", "needs_revision")])
def test_status_with_export_targets_before_export(monkeypatch, status, expected):
    result = verify(monkeypatch, {**PASS, "status": status, "exports": [JOB]})
    assert result["status"] == expected and bool(result["exports"]) == (expected == "request_exports")


@pytest.mark.parametrize(("exports", "expected"), [(None, "passed"), ([JOB], "passed"),
                                                    ([{**JOB, "step": 2}], "needs_revision"),
                                                    ([{**JOB, "filename": "missing.glb"}], "needs_revision")])
def test_final_schema_works_with_providers_echoing_finished_exports(monkeypatch, exports, expected):
    evidence = deepcopy(EVIDENCE)
    evidence["records"]["export:model.glb"] = {**JOB, "kind": "verified_export"}
    review = {**PASS, "requires_model_export": True, "checks": [{**CHECK, "evidence": ["export:model.glb"]}]}
    if exports is None:
        del review["exports"]
    else:
        review["exports"] = exports
    result = verify(monkeypatch, review, evidence=evidence, allow_exports=False)
    assert result["status"] == expected and not result["exports"]


def test_malformed_provider_response_remains_an_operational_error(monkeypatch):
    with pytest.raises(ValueError, match="验收报告"):
        verify(monkeypatch, {"status": "passed"})


def test_omitted_acceptance_item_is_an_explicit_unmet_requirement(monkeypatch):
    motion = {**REQ, "requirement_id": "R2", "requirement": "判定全程干涉", "evidence_kind": "continuous_collision"}
    result = verify(monkeypatch, PASS, requirements=[REQ, motion])
    assert result["status"] == "needs_revision"
    assert result["checks"][1] == {**motion, "status": "needs_revision", "reason": "未逐项验收。", "evidence": []}


@pytest.mark.parametrize(("kind", "receipt", "expected"), [
    ("continuous_clear", {"complete": True, "penetration": None}, "needs_revision"),
    ("continuous_clear", {"complete": True, "penetration": True}, "needs_revision"),
    ("continuous_clear", {"complete": True, "penetration": False}, "passed"),
    ("continuous_collision", {"complete": True, "penetration": True}, "passed"),
    ("motion_observation", {"complete": False, "penetration": None}, "passed"),
    ("face_contact", {"complete": True, "end_support_contact": None, "penetration": False}, "needs_revision"),
    ("face_contact", {"complete": True, "end_support_contact": True}, "passed"),
])
def test_motion_requires_conclusion_for_the_requested_predicate(monkeypatch, kind, receipt, expected):
    evidence = deepcopy(EVIDENCE)
    evidence["records"]["call:9"] = {"kind": "tool_receipt", "tool": "motion-check-translation",
                                     "status": "ok", "result": receipt}
    req = {**REQ, "evidence_kind": kind}
    report = {**PASS, "checks": [{**CHECK, "evidence": ["call:9"]}]}
    assert verify(monkeypatch, report, evidence=evidence, requirements=[req])["status"] == expected


@pytest.mark.parametrize("kind", ["change", "face_contact", "continuous_collision", "relation"])
def test_static_glb_cannot_prove_motion_or_pairwise_constraints(monkeypatch, kind):
    evidence = deepcopy(EVIDENCE)
    evidence["records"]["export:done.glb"] = {**JOB, "kind": "verified_export", "triangle_count": 12}
    report = {**PASS, "checks": [{**CHECK, "evidence": ["export:done.glb", REF]}]}
    result = verify(monkeypatch, report, evidence=evidence, requirements=[{**REQ, "evidence_kind": kind}])
    assert result["status"] == "needs_revision"


@pytest.mark.parametrize(("source_ref", "final_ref", "expected"), [
    ("asset:before", "asset:before", "passed"), ("asset:before", "asset:new", "needs_revision")])
def test_original_asset_identity_can_witness_unchanged_shape(monkeypatch, source_ref, final_ref, expected):
    evidence = deepcopy(EVIDENCE)
    evidence["records"][REF]["entities"] = [{"id": "piece", "geometry_ref": final_ref}]
    evidence["records"]["call:13"] = {"kind": "tool_receipt", "status": "ok", "tool": "import_model",
                                      "result": {"asset_ref": source_ref}}
    result = verify(monkeypatch, {**PASS, "checks": [{**CHECK, "evidence": [REF, "call:13"]}]},
                    requirements=[{**REQ, "evidence_kind": "unchanged_geometry"}], evidence=evidence)
    assert result["status"] == expected


@pytest.mark.parametrize("committed", [True, False])
def test_forked_edit_requires_actual_version_transition(monkeypatch, committed):
    before = {"branch": "main", "head": 1, "world_version": 1}
    after = {"branch": "alternative", "head": 2, "world_version": 2} if committed else before
    evidence = deepcopy(EVIDENCE)
    tool = "geometry-rotate"
    step = {"step": 2, "status": "ok", "tool": tool, "version_before": 1, "version_after": 2,
            "changes": {"count": 1}}
    evidence["records"]["call:5"] = {"kind": "tool_receipt", "status": "ok", "tool": tool,
                                    "before": before, "after": after, "result": {"step": step}}
    result = verify(monkeypatch, {**PASS, "checks": [{**CHECK, "evidence": [REF, "call:5"]}]},
                    requirements=[{**REQ, "evidence_kind": "change"}], evidence=evidence)
    assert result["status"] == ("passed" if committed else "needs_revision")


@pytest.mark.parametrize(("surface", "material", "expected"), [
    ("indexed", "source", "passed"), ("voxel", "source", "needs_revision"),
    ("voxel", "whole_occupancy", "passed"), ("voxel", "earlier", "needs_revision"),
    ("voxel", "different_part", "needs_revision")])
def test_final_voxel_geometry_needs_matching_material_proof(monkeypatch, surface, material, expected):
    evidence = deepcopy(EVIDENCE)
    evidence["records"]["export:model.glb"] = {
        **JOB, "kind": "verified_export", "surface": surface,
        "sources": [{"entity_id": "piece", "part_id": part,
                     "geometry_basis": "occupied_octree" if surface == "voxel" else "indexed_surface_triangles"}
                    for part in ("A", "B")]}
    if material == "source":
        tool = "motion-check-translation"
        data = {"complete": True, "penetration": False}
    else:
        tool = "geometry-compare-cell-material"
        data = {"branch": "main", "step": 0 if material == "earlier" else 1,
                "intersection_dimension_interval": [-1, -1], "overlap_volume_interval_m3": [0., 0.],
                "left": {"selection": {"entity_id": "piece", "part_id": "A", "regions": None}},
                "right": {"selection": {"entity_id": "piece", "part_id": "X" if material == "different_part" else "B",
                                        "regions": None}}}
    evidence["records"]["call:3"] = {"kind": "tool_receipt", "document_id": "default", "tool": tool,
                                     "status": "ok", "result": data}
    result = verify(monkeypatch, {**PASS, "checks": [{**CHECK, "evidence": ["call:3", "export:model.glb"]}]},
                    requirements=[{**REQ, "evidence_kind": "delivered_no_overlap"}], evidence=evidence, allow_exports=False)
    assert result["status"] == expected
    if expected == "needs_revision":
        assert result["checks"][0]["model_reason"] == CHECK["reason"]


def test_original_task_checklist_resolves_only_original_sources(monkeypatch, tmp_path):
    from angrid.agent.review_requirements import build_review_requirements
    config = AgentConfig("http://127.0.0.1", "test", "low", "key")
    req = {"requirement": "核对对象清单", "source_id": "T2", "evidence_kind": "state"}
    image_req = {"requirement": "确认图中半径", "source_id": "A1", "evidence_kind": "geometry"}
    photo = tmp_path / "view.png"
    photo.write_bytes(b"x")
    brief = {"task_statement": "第一行\n\n2. 核对工程部件（单位：米）。", "task_constraints": "使用米",
             "brief": {"tasks": ["solver strategy"]}, "solver_image_paths": [str(photo)],
             "attachment_names": ["view.png"], "solution_guidance": "OPTIONAL_METHOD"}

    async def respond(_config, payload, _timeout):
        content = payload["input"][0]["content"]
        packet = json.loads(content[0]["text"])
        assert packet["original_task"] == {"T1": "第一行", "T2": "2. 核对工程部件（单位：米）。"}
        assert packet["user_constraints"] == {"C1": "使用米"} and packet["user_request"] == {"U1": "执行"}
        assert packet["attachment_sources"] == {"A1": "view.png"}
        assert "solver strategy" not in content[0]["text"]
        assert "OPTIONAL_METHOD" not in content[0]["text"]
        assert content[-1]["image_url"] == "data:image/png;base64,eA=="
        fields = payload["text"]["format"]["schema"]["properties"]["requirements"]["items"]["properties"]
        assert set(fields["source_id"]["enum"]) == {"T1", "T2", "C1", "U1", "A1"}
        return {"requirements": [req, image_req]}

    monkeypatch.setattr("angrid.agent.review_requirements._request", respond)
    assert build_review_requirements(brief, "执行", config) == [
        {"requirement_id": "R1", "requirement": "核对对象清单", "source": "2. 核对工程部件（单位：米）。",
         "evidence_kind": "state"},
        {"requirement_id": "R2", "requirement": "确认图中半径", "source": "view.png", "evidence_kind": "geometry"}]
    req["source_id"] = "T3"
    with pytest.raises(ValueError, match="原题以外"):
        build_review_requirements(brief, "执行", config)


def test_checklist_retries_a_timeout_without_restarting_solver(monkeypatch):
    from angrid.agent.review_requirements import build_review_requirements
    from angrid.agent.structured_response import TransientModelError
    attempts = []

    async def respond(_config, payload, timeout):
        attempts.append(timeout)
        if len(attempts) == 1:
            raise TransientModelError("模型请求超时")
        return {"requirements": [{"requirement": "核对工程部件", "source_id": "T1", "evidence_kind": "state"}]}

    monkeypatch.setattr("angrid.agent.review_requirements._request", respond)
    result = build_review_requirements({"task_statement": "核对工程部件"}, "",
                                       AgentConfig("http://127.0.0.1", "test", "low", "key"))
    assert result[0]["source"] == "核对工程部件"
    assert attempts == [360, 360]


def test_evidence_reads_registered_child_and_files_without_including_unrelated_runs(tmp_path):
    with closing(Session(new_world())) as session, closing(Documents(session, None)) as documents, \
            closing(CallLog(":memory:")) as journal:
        child = documents.create("本轮副本")
        other = documents.create("其他副本")
        def record(doc, trace, tool, result):
            row = journal.start(doc, {"tool": tool, "args": {}}, "mcp", trace, None)
            row.finish({"status": "ok", "result": result}, 200)
            return f"call:{row.row_id}"

        linked = record("default", "original", "branch_project", {"document": child})
        omitted = record("default", "other", "branch_project", {"document": other})
        measurement = record(child["id"], "retry", "geometry-measure-cells", {"height_m": 1.4})
        note = record(child["id"], "retry", "project-save-finding", {"claim": "通过"})
        (tmp_path / "delivery.mjs").write_bytes(b"export const size = 1.4;")
        (tmp_path / ".local.json").write_text("hidden")
        result = collect_project_evidence(documents, journal, "default", ["original", "retry"], workspace=tmp_path)
        assert set(result["project_heads"]) == {"default", child["id"]}
        assert result["project_heads"]["default"] == {"branch": session.branch, "head": 0, "revision": 0}
        assert {s["document_id"] for s in result["snapshots"]} == {"default", child["id"]}
        assert omitted not in result["records"] and "file:.local.json" not in result["records"]
        assert result["records"][linked]["kind"] == "tool_receipt"
        assert result["records"][note]["kind"] == "solver_note"
        assert result["records"][measurement]["result"]["height_m"] == 1.4
        assert result["records"]["file:delivery.mjs"]["sha256"] == sha256(b"export const size = 1.4;").hexdigest()
