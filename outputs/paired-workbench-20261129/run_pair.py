"""Run both conditions with the live workbench's new-project inputs and solve action."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import sys
import time

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / ".angrid/scheduled-original-20261129"))
import batch
from experiments.contest.plan_task_packages import read_package
from summarize import SOLVE, input_manifest, report


class LiveGroup(batch.Run):
    def prepare(self, task, files):
        folder = self.folder(task)
        packet = self.packet(task)
        material = folder / "inputs.json"
        existing = batch.json.loads(material.read_text(encoding="utf-8")) if material.exists() else None
        source = input_manifest(packet["source"], packet["guidance"],
                                legacy=existing is not None and "solution_guidance" not in existing)
        if existing is None:
            batch.write_json(material, source)
        elif existing != source:
            raise ValueError("Existing project inputs differ from this run")
        if not task.get("document_id"):
            catalog = self.api.request("/api/documents")
            found = [d for d in catalog["documents"] if d["name"] == task["name"]]
            if len(found) > 1:
                raise ValueError("Multiple projects have the same run name")
            doc = found[0] if found else self.api.request("/api/documents", {
                "name": task["name"], "task_statement": packet["statement"], "task_constraints": source["task_constraints"],
                **({"solution_guidance": source["solution_guidance"]} if "solution_guidance" in source else {}),
                "task_attachments": files,
            })["document"]
            self.update(task, document_id=doc["id"], created_utc=batch.stamp(), status="planning")
        route = f"/api/documents/{task['document_id']}"
        if not task.get("config"):
            agent = self.api.request(route + "/agent")
            self.update(task, config={key: agent[key] for key in (
                "model", "reasoning_effort", "tool_profile", "project_settings", "configured", "codex_available")})
        while True:
            brief = self.api.request(route + "/task-brief")
            if brief["status"] == "ready":
                break
            if brief["status"] == "failed":
                batch.write_json(folder / "failed-brief.json", brief)
                if task.get("planning_retry"):
                    raise RuntimeError(brief["error"])
                self.update(task, planning_retry=brief["error"])
                self.api.request(route + "/task-brief", {"expected_version": brief["brief_version"]})
            elif brief["status"] not in ("running", "pending"):
                raise RuntimeError(f"Unexpected planning status: {brief['status']}")
            time.sleep(4)
        scene = brief["planning_scene"]
        expected = [(f["name"], f["sha256"]) for f in packet["source"]["attachments"]]
        actual = [(m["name"], m["sha256"]) for m in scene["models"] if m["status"] == "present"]
        if (actual != expected or scene["entity_count"] != len(expected)
                or brief["task_statement"] != packet["statement"].strip()
                or brief["task_constraints"] != source["task_constraints"]
                or brief.get("solution_guidance", "") != source.get("solution_guidance", "")):
            raise ValueError("Live planner inputs differ from supplied materials")
        batch.write_json(folder / "brief.json", brief)
        self.update(task, status="planned", planned_utc=task.get("planned_utc") or batch.stamp(),
                    plan_steps=len(brief["brief"]["steps"]), scene_step=scene["step"])

    def execute(self, task):
        self.update(task, status="starting_solver")
        self.solve(task, f"/api/documents/{task['document_id']}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    batch.START_MESSAGE = SOLVE
    api = batch.Workbench(args.url)
    packages = {i: read_package(i) for i in range(1, 11)}
    groups = {}
    for name in ("flow", "independent"):
        directory = OUT / name
        directory.mkdir(exist_ok=True)
        packets = {}
        for n, (source, _) in packages.items():
            note = ""
            if name == "flow":
                note = (OUT / "inputs" / f"flow{n:02}.md").read_text(encoding="utf-8").strip()
            packets[f"{n:02}"] = {"statement": source["statement"], "guidance": note, "source": source,
                                   "attachments": [ROOT / a["path"] for a in source["attachments"]]}
        groups[name] = LiveGroup(directory, api, packets, args.workers)
    solves = []
    with ThreadPoolExecutor(max_workers=3) as planners, ThreadPoolExecutor(max_workers=args.workers) as solvers:
        pending = {}
        for n in range(1, 11):
            order = ("flow", "independent") if n % 2 else ("independent", "flow")
            for name in order:
                group = groups[name]
                task = group.state["tasks"][n-1]
                if not group.needs_work(task):
                    continue
                future = planners.submit(group.retry_io, lambda t, g=group, f=packages[n][1]: g.prepare(t, f), task)
                pending[future] = group, task
        for future in as_completed(pending):
            group, task = pending[future]
            try:
                future.result()
            except batch.RunStateWriteError:
                raise
            except Exception as exc:
                group.update(task, status="planning_error", error=str(exc))
            else:
                solves.append(solvers.submit(group.work, task))
        for future in as_completed(solves):
            future.result()
    for group in groups.values():
        group.state["ended_utc"] = batch.stamp()
        group.state["all_archived"] = all(t.get("archived") for t in group.state["tasks"])
        batch.write_json(group.path, group.state)
    if all(g.state["all_archived"] for g in groups.values()):
        report()
        return 0
    return 1


if __name__ == "__main__":
    with batch.exclusive_run(OUT / ".batch.lock"):
        sys.exit(main())
