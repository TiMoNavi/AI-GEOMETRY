"""Run and archive all ten detailed packages concurrently in the requested result directory."""
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import shutil
import sys

ROOT = Path(__file__).resolve().parents[2]
DIRECTORY = ROOT / "result"
sys.path.insert(0, str(ROOT / "outputs/paired-workbench-20261129"))
from run_pair import LiveGroup, SOLVE, batch, read_package


class DeliveryAPI(batch.Workbench):
    skip_route = None

    def request(self, path, body=None, *, file=None):
        if path == self.skip_route and isinstance(body, dict) and "message" in body:
            body = {**body, "skip_review": True}
        return super().request(path, body, file=file)


def main():
    batch.START_MESSAGE = SOLVE
    packages = {n: read_package(n) for n in range(1, 11)}
    packets = {f"{n:02}": {"source": source, "statement": source["statement"], "guidance": ""}
               for n, (source, _) in packages.items()}
    api = DeliveryAPI("http://127.0.0.1:8563")
    group = LiveGroup(DIRECTORY, api, packets, 10)

    def run_task(task):
        folder = group.folder(task)
        n = task["number"]
        source, files = packages[n]
        sheet = ROOT / source["path"]
        shutil.copyfile(sheet, folder / sheet.name)
        for a in source["attachments"]:
            model = ROOT / a["path"]
            target = folder / model.relative_to(sheet.parent)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(model, target)
            assert batch.sha(target) == a["sha256"]
        if group.needs_work(task):
            group.retry_io(lambda t: group.prepare(t, files), task)
            route = "/api/documents/" + task["document_id"]
            if n == 6:
                api.skip_route = route + "/agent"
            start_file = folder / "solver-start.json"
            if not start_file.exists():
                brief = api.request(route + "/task-brief")
                batch.write_json(start_file, {"document_id": task["document_id"], "config": task["config"],
                    "prepared_utc": task["planned_utc"], "task_brief": brief,
                    "submit": {"message": SOLVE, **({"skip_review": True} if n == 6 else {})}})
            group.work(task)
        if task.get("archived"):
            agent = batch.json.loads((folder/"agent.json").read_bytes())
            batch.write_json(folder / "verification.json", agent["verification"])

    with ThreadPoolExecutor(max_workers=10) as pool:
        list(pool.map(run_task, group.state["tasks"]))
    done = all(task.get("archived") for task in group.state["tasks"])
    group.state.update(ended_utc=batch.stamp(), all_archived=done)
    batch.write_json(group.path, group.state)
    return 0 if done else 1


if __name__ == "__main__":
    DIRECTORY.mkdir(exist_ok=True)
    with batch.exclusive_run(DIRECTORY / ".batch.lock"):
        sys.exit(main())
