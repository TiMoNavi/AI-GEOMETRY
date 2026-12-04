"""Run a fresh official task through the live planner, solver and automatic verifier."""
import argparse
import importlib.util
import sys
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
from angrid.geometry.assets.source_mesh import prepare_importer_runtime
from angrid.transport.server import create_server
from experiments.contest.plan_task_packages import read_package
from usage_probe import capture_structured_usage


def main(number):
    source, files = read_package(number)
    folder = HERE / f"task{number:02}"
    folder.mkdir(exist_ok=True)
    spec = importlib.util.spec_from_file_location("workbench_batch", ROOT / ".angrid/scheduled-original-20261129/batch.py")
    batch = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(batch)
    batch.START_MESSAGE = "请根据本工程的原始题面、补充说明和第 1 版拆题清单开始解题。"
    state_dir = folder / "state"
    state_dir.mkdir(exist_ok=True)
    status_path = folder / "status.json"
    if status_path.exists():
        raise RuntimeError(f"Existing run retained: {status_path}")

    class Run(batch.Run):
        def folder(self, task):
            return folder

        def update(self, task, **changes):
            task.update(changes, updated_utc=batch.stamp())
            batch.write_json(status_path, task)

    batch.write_json(folder / "inputs.json", {"source": source, "task_constraints": "", "solution_guidance": "",
                                              "execution_request": batch.START_MESSAGE})
    prepare_importer_runtime()
    with capture_structured_usage(folder / "structured_usage.jsonl"), create_server(db_path=state_dir / "work.sqlite3") as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            api = batch.Workbench(f"http://127.0.0.1:{server.server_port}")
            start = monotonic()
            response = api.request("/api/documents", {"name": f"重点题复测 {number:02}", "task_statement": source["statement"],
                                                     "task_constraints": "", "task_attachments": files})
            doc = response["document"]["id"]
            route = f"/api/documents/{doc}"
            run = object.__new__(Run)
            run.api = api
            task = {"number": number, "document_id": doc, "started_utc": batch.stamp(), "url": api.url}
            run.update(task, status="planning")
            while True:
                brief = api.request(route + "/task-brief")
                batch.write_json(folder / "brief.json", brief)
                if brief["status"] == "ready":
                    break
                if brief["status"] == "failed":
                    if not task.get("planner_retry"):
                        batch.write_json(folder / "planner_failure.json", brief)
                        run.update(task, planner_retry=True)
                        api.request(route + "/task-brief", {"expected_version": brief["brief_version"]})
                    else:
                        run.update(task, status="planning_failed", error=brief.get("error"))
                        return
                sleep(3)
            agent = api.request(route + "/agent")
            run.update(task, status="starting_solver", planning_wall_seconds=round(monotonic() - start, 3),
                       config={key:agent.get(key) for key in ("model","reasoning_effort","tool_profile","project_settings")})
            run.solve(task, route)
            run.archive(task)
            batch.write_json(folder / "verification.json", api.request(route + "/agent").get("verification"))
            run.update(task, end_to_end_wall_seconds=round(monotonic() - start, 3))
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("number", type=int, choices=(5, 7))
    main(parser.parse_args().number)
