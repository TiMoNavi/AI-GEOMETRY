"""Rebuild the evidence portion of each verifier request, using read-only inputs."""
from contextlib import contextmanager, nullcontext
from hashlib import sha256
from inspect import getsource
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Lock
from types import SimpleNamespace
from unittest.mock import patch

from run_batch import OUT, ROOT, URL, batch
from angrid.agent import verifier
from angrid.agent.project_evidence import _compact_fields
from angrid.persistence.store import BranchStore
from angrid.transport.call_log import CallLog


class ReadOnlyDocuments:
    def __init__(self, folder, doc, temp):
        self.folder, self.doc, self.temp = folder, doc, temp

    @contextmanager
    def use(self, doc):
        directory = self.folder if doc == self.doc else self.folder / "children" / doc
        file = directory / "project.angrid"
        if not file.exists():
            file = self.temp / (doc + ".angrid")
            if not file.exists():
                batch.Workbench(URL).request(f"/api/documents/{doc}/file", file=file)
        store = BranchStore.__new__(BranchStore)
        store.db = sqlite3.connect(file.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
        try:
            branch, revision = store.load_state()
            head = store.head(branch)
            yield SimpleNamespace(branch=branch, revision=revision, head=head, world=store.snapshot(branch, head)[0],
                                  locked_store=lambda: nullcontext(store))
        finally:
            store.db.close()


class Packed(Exception):
    pass


def before_1835(evidence, max_chars=80_000):
    """Ordering and budgeting read from project_evidence.py before its 18:35:16 edit."""
    linked = {parent["from"] for row in evidence["records"].values()
              if (parent := row.get("observed_region_followup"))}
    def priority(item):
        record = item[1]
        if record["kind"] == "verified_export":
            return 0
        if record["kind"] == "prepared_attachment" or record["kind"] == "project_snapshot" and record.get("current"):
            return 1
        if record["kind"] == "tool_receipt" and (record.get("tool", "").startswith("motion-check-")
                or record.get("observed_region_followup") or item[0] in linked):
            return 2
        if record["kind"] == "tool_receipt" and record.get("status") == "ok":
            return 3
        return 4

    available = {}
    omitted = []
    for key, value in sorted(evidence["records"].items(), key=priority):
        encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        if len(encoded) > 10_000 and value["kind"] == "project_snapshot":
            value = {**value, "entities": [e.get("id") for e in value["entities"]]}
            encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded) > 3500 and value["kind"] == "tool_receipt":
            value = {**value, "args": _compact_fields(value.get("args")),
                     "result": _compact_fields(value.get("result")), "detail_limited": True}
            encoded = json.dumps(value, ensure_ascii=False)
        if len(encoded) > max_chars and available:
            omitted.append(key)
            continue
        max_chars -= len(encoded) + len(key)
        available[key] = value
    return {**evidence, "records": available, "omissions": [*evidence.get("omissions", []),
            *([f"{len(omitted)} records omitted to fit input"] if omitted else [])]}


def inspect_round(evidence, traces, brief, answer, requirements, request, config, ids, pack):
    captured = {}

    def capture(_request, _config, payload, *args, **kwargs):
        captured.update(payload)
        raise Packed

    with patch.object(verifier, "run_request", capture), patch.object(verifier, "model_evidence", pack):
        try:
            verifier.run_task_verifier(brief, answer, evidence, config, user_request=request,
                                       requirements=requirements, allow_exports=True)
        except Packed:
            pass
    material = json.loads(captured["input"][0]["content"][0]["text"])
    visible = material["project_evidence"]
    schema = captured["text"]["format"]["schema"]
    allowed = schema["properties"]["checks"]["items"]["properties"]["evidence"]["items"].get("enum")
    all_refs = evidence["records"]
    included = visible["records"]
    targets = []
    for item in ids:
        key = f"call:{item}"
        record = all_refs.get(key, {})
        raw = record.get("result") or {}
        view = included.get(key)
        targets.append({"id": item, "document_id": record.get("document_id"), "tool": record.get("tool"),
                        "status": record.get("status"), "in_collected_set": key in all_refs,
                        "in_model_payload": key in included,
                        "allowed_by_check_citation_schema": allowed is None or key in allowed,
                        "further_compacted_for_model": view.get("detail_limited", False) if view else None,
                        "section_area_m2": raw.get("section_area_m2"),
                        "distance_m": raw.get("distance_m", raw.get("distance_interval_m"))})
    return {"traces": list(traces), "project_heads": evidence["project_heads"],
            "record_count": len(all_refs), "input_record_count": len(included),
            "receipt_count": sum(k.startswith("call:") for k in all_refs),
            "input_receipt_count": sum(k.startswith("call:") for k in included),
            "omissions": visible["omissions"], "targets": targets,
            "input_record_ids": list(included),
            "omitted_record_ids": [k for k in all_refs if k not in included]}


def main(output):
    catalog = json.loads((OUT / "run.json").read_text(encoding="utf-8"))
    api = batch.Workbench(URL)
    database = ROOT / ".angrid/standard-flow-timeouts-20261129/workbench.sqlite3.documents/calls.sqlite3"
    calls = CallLog.__new__(CallLog)
    calls.db = sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)
    calls.lock = Lock()
    results, current = {}, {}
    try:
        with TemporaryDirectory() as temp:
            for i, ids in [
                (1, [92, 106, 107]),
                (2, [209, 212, 215, 218, 221, *range(380, 400)]),
                (3, [93, 94, 96, 97, 121, 122]),
            ]:
                t = catalog["tasks"][i-1]
                folder = OUT / f"task{i:02}"
                doc = t["document_id"]
                agent_path = folder / "agent.json"
                agent = (json.loads(agent_path.read_text(encoding="utf-8")) if agent_path.is_file()
                         else api.request(f"/api/documents/{doc}/agent"))
                job = agent["verification"]
                reports = {e["trace_id"]: e["content"] for e in agent["events"]
                           if e.get("role") == "assistant" and e.get("kind", e.get("type")) in {"final", "answer"}}
                brief = json.loads((folder / "brief.json").read_text(encoding="utf-8"))
                packet = json.loads((folder / "inputs.json").read_text(encoding="utf-8"))
                documents = ReadOnlyDocuments(folder, doc, Path(temp))
                config = SimpleNamespace(model=agent["model"], reasoning_effort=agent["reasoning_effort"])
                traces = []
                results[f"task{i:02}"], current[f"task{i:02}"] = [], []
                for turn in agent["turns"]:
                    if turn["status"] != "completed":
                        continue
                    traces.append(turn["trace_id"])
                    # Only the evidence field is under comparison; its budget is independent of solver_claim.
                    answer = reports.get(turn["trace_id"], "证据部分的本地复现")
                    evidence = verifier.collect_project_evidence(documents, calls, doc, traces)
                    for sink, pack in ((results, before_1835), (current, verifier.model_evidence)):
                        sink[f"task{i:02}"].append(inspect_round(evidence, traces, brief, answer, job["requirements"],
                                                   packet["execution_request"], config, ids, pack))
    finally:
        calls.db.close()
    batch.write_json(output,
                     {"source": "collect_project_evidence -> run_task_verifier; capture before network",
                      "snapshot_scope": "Archived final project files; trace sets cumulative as in the runtime.",
                      "stages": results, "checkout_comparison": current,
                      "historical_packer": "before_1835, transcribed from the pre-edit source first read",
                      "checkout_packer_sha256": sha256(getsource(verifier.model_evidence).encode()).hexdigest()})


if __name__ == "__main__":
    if len(sys.argv) == 2:
        main(Path(sys.argv[1]))
    else:
        with TemporaryDirectory() as directory:
            processes = []
            for seed in ("1", "42", "314159"):
                path = Path(directory) / (seed + ".json")
                process = subprocess.Popen([sys.executable, __file__, str(path)],
                                           env={**os.environ, "PYTHONHASHSEED": seed})
                processes.append((seed, process, path))
            comparisons = {}
            baseline = None
            for seed, process, path in processes:
                if process.wait() != 0:
                    raise RuntimeError("Replay failed for seed " + seed)
                result = json.loads(path.read_text(encoding="utf-8"))
                if baseline is None:
                    baseline = result
                comparisons[seed] = {
                    key: sha256(json.dumps(result[key], sort_keys=True).encode()).hexdigest()
                    for key in ("stages", "checkout_comparison")}
                if baseline != result:
                    comparisons[seed]["different_result"] = result
            baseline["hash_seed_comparisons"] = comparisons
            batch.write_json(OUT / "review-evidence-replay.json", baseline)
