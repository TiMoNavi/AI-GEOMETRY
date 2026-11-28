"""Read anonymous cases using the workbench's public stdio MCP client."""

from contextlib import contextmanager
import json
from pathlib import Path
import sys


@contextmanager
def observations(case):
    directory = Path(__file__).resolve().parent
    # The observer only has the bundled client and public project endpoints.
    sdk = str(directory / "sdk")
    if sdk not in sys.path:
        sys.path.insert(0, sdk)
    from experiments.workbench.workbench_mcp_client import open_project

    endpoints = json.loads((directory / "endpoints.json").read_text(encoding="utf-8"))
    with open_project(endpoints[case], "default", "blind-room", "Inspect room geometry",
                      read_initial_state=False) as project:
        def query(name, arguments, purpose):
            reply = project.invoke(name, arguments, source_message=purpose)
            if reply["status"] != "ok":
                raise ValueError(reply.get("error", reply["status"]))
            return reply["result"]

        yield query
