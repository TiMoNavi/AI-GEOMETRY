"""Open a recorded AnGrid task with its original branch and call IDs."""
import argparse
from contextlib import closing
import gzip
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory


def prepare(case, workspace):
    documents = Path(str(workspace) + ".documents")
    documents.mkdir()
    for project in [case / "project.angrid", *sorted((case / "files").glob("*.angrid"))]:
        with closing(sqlite3.connect(project.as_uri() + "?mode=ro&immutable=1", uri=True)) as connection:
            document_id, = connection.execute("SELECT id FROM document").fetchone()
        if not re.fullmatch(r"[a-f0-9]{32}", document_id):
            raise ValueError(f"Invalid document ID in {project.name}")
        shutil.copyfile(project, documents / f"{document_id}.angrid")
        if project.name == "project.angrid":
            main_id = document_id
    with gzip.open(case / "journal.sqlite3.gz", "rb") as source, (documents / "calls.sqlite3").open("wb") as target:
        shutil.copyfileobj(source, target)
    agent_dir = documents / "agent-workspaces" / main_id
    agent_dir.mkdir(parents=True)
    with gzip.open(case / "turn.sqlite3.gz", "rb") as source, (agent_dir / "agent.sqlite3").open("wb") as target:
        shutil.copyfileobj(source, target)
    return main_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("task", type=int, choices=range(1, 11), metavar="1..10")
    args = parser.parse_args()
    bundle = Path(__file__).resolve().parent
    root = next((p for p in bundle.parents if (p / "web/vite.config.js").is_file()), None)
    if root is None:
        parser.error("Keep this replay directory inside the AnGrid repository.")
    web = root / "web"
    vite = web / "node_modules/vite/bin/vite.js"
    if not vite.is_file():
        parser.error("Install frontend dependencies from the repository root with npm --prefix web ci.")
    case = bundle / f"task{args.task:02d}"
    with TemporaryDirectory(prefix="angrid-replay-") as folder:
        workspace = Path(folder) / "work.sqlite3"
        document_id = prepare(case, workspace)
        env = {**os.environ, "ANGRID_DB": str(workspace), "PYTHON": sys.executable}
        env.pop("ANGRID_API_URL", None)
        route = f"/project/{document_id}/"
        print(f"Opening task {args.task:02d} at {route}", flush=True)
        try:
            return subprocess.run(
                ["node", str(vite), "--host", "127.0.0.1", "--open", route], cwd=web, env=env,
            ).returncode
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    sys.exit(main())
