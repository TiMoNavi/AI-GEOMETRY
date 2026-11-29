"""Apply the current independent reviewer to saved workbench data, without rerunning the solver."""
import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import urlopen
import sys

from angrid.agent.config import load_config
from angrid.agent.project_evidence import collect_project_evidence
from angrid.agent.review_requirements import build_review_requirements
from angrid.agent.verifier import run_task_verifier
from angrid.application.session import Session
from angrid.persistence.project_data import read_task


BASE = "http://127.0.0.1:5173/api/documents/"


class Journal:
    def page(self, doc, *, trace_id, limit, order, boundary):
        query = dict(trace_id=trace_id, limit=limit, order=order)
        if boundary is not None:
            query["before"] = boundary
        return json.load(urlopen(BASE + doc + "/calls?" + urlencode(query)))

    def event_page(self, doc, call, offset, limit):
        return json.load(urlopen(f"{BASE}{doc}/calls/{call}/events?offset={offset}&limit={limit}"))


class Archives:
    def __init__(self, directory, resources):
        self.directory, self.resources, self.sessions = Path(directory), resources, {}

    @contextmanager
    def use(self, doc):
        if doc not in self.sessions:
            path = self.directory / (doc + ".angrid")
            with urlopen(BASE + doc + "/file") as stream:
                path.write_bytes(stream.read())
            session = Session.from_record(None, db_path=path)
            self.resources.callback(session.close)
            self.sessions[doc] = session
        yield self.sessions[doc]


def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main(folder):
    doc = json.loads((folder / "trial.json").read_text())["document_id"]
    agent = json.load(urlopen(BASE + doc + "/agent"))
    brief = json.loads((folder / "brief-1.json").read_text(encoding="utf-8"))
    messages = [e["content"] for e in agent["events"] if e["event_type"] == "message" and e["role"] == "assistant"]
    request = next(e["content"] for e in agent["events"] if e["role"] == "user")
    with TemporaryDirectory() as tmp, ExitStack() as stack:
        archives = Archives(tmp, stack)
        with archives.use(doc) as session, session.locked_store() as store:
            attachments = read_task(store.db)["attachments"]
            brief["input_model_summaries"] = {a["name"]: a["summary"] for a in attachments if "summary" in a}
            assert len(attachments) == len(brief["input_model_summaries"])
        ordinary = collect_project_evidence(archives, Journal(), doc, [t["trace_id"] for t in agent["turns"]])
    config = load_config()
    requirements = build_review_requirements(brief, request, config)
    save(folder / "recheck-requirements.json", requirements)
    verdict = run_task_verifier(brief, "\n\n".join(messages), ordinary, config, user_request=request,
                                requirements=requirements)
    save(folder / "recheck.json", verdict)
    print(folder.name, verdict["status"], flush=True)


if __name__ == "__main__":
    main(Path(__file__).parent / ("task" + sys.argv[1]))
