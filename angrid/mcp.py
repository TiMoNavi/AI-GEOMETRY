"""Expose the running AnGrid workbench's tool catalog to an MCP stdio client."""

import argparse
import asyncio
import json
import re
from urllib.parse import parse_qs, urlsplit, urlunsplit


# Keep the envelope branch distinct from the target branch of history_switch.
ENVELOPE_FIELDS = {"request_branch": "branch", "tool_version": "tool_version",
                   "call_id": "call_id", "session_id": "session_id",
                   "expected_revision": "expected_revision", "source_message": "source_message"}


def tool_endpoint(url, document=None):
    """Bind this adapter to the file from a workbench link or an explicit document ID."""
    address = urlsplit(url)
    linked = parse_qs(address.query, keep_blank_values=True).get("document", [])
    if len(linked) > 1 or (linked and document is not None and linked[0] != document):
        raise ValueError("workbench URL and --document must identify one document")
    target = document if document is not None else linked[0] if linked else "default"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", target):
        raise ValueError("invalid document ID")
    path = address.path.rstrip("/") + ("/api/tools" if target == "default" else f"/api/documents/{target}/tools")
    return urlunsplit((address.scheme, address.netloc, path, "", ""))


async def serve(url, document=None):
    import httpx
    import mcp.types as types
    from mcp.server import Server
    from mcp.server.stdio import stdio_server

    server = Server("AnGrid", instructions=(
        "Read history_read before editing. Include state.session_id as session_id on writes to bind the edit "
        "to this running workbench. Use state.revision as expected_revision "
        "and state.world_version as base_version for geometry edits. "
        "Provide a unique call_id for each edit and reuse it with identical arguments if retrying. "
        "On a revision conflict read again before choosing an action."
    ))
    endpoint = tool_endpoint(url, document)
    async with httpx.AsyncClient(trust_env=False) as client:
        @server.list_tools()
        async def list_tools():
            response = await client.get(endpoint)
            response.raise_for_status()
            definitions = response.json()["tools"]
            catalog = []
            for definition in definitions:
                schema = definition["inputSchema"]
                schema["properties"].update(
                    request_branch={"type": "string", "minLength": 1,
                                    "description": "Branch to query on reads, or required active branch on writes"},
                    tool_version={"type": "integer", "minimum": 1, "default": definition["tool_version"]},
                    call_id={"type": "string", "minLength": 1,
                             "description": "Caller ID. Reuse for an identical write retry in this session."},
                    session_id={"type": "string", "minLength": 1,
                                "description": "state.session_id from the workbench being edited"},
                )
                if not definition["annotations"]["readOnlyHint"]:
                    schema["properties"].update(
                        expected_revision={"type": "integer", "minimum": 0,
                                           "description": "state.revision from the last tool response"},
                        source_message={"type": "string", "description": "Originating user instruction"},
                    )
                    schema.setdefault("required", []).append("expected_revision")
                catalog.append(types.Tool(
                    name=definition["name"], description=definition["description"], inputSchema=schema,
                    annotations=definition["annotations"],
                    _meta={"angrid": {"tool_version": definition["tool_version"], "effect": definition["effect"]}},
                ))
            return catalog

        @server.call_tool(validate_input=False)
        async def call_tool(name, arguments):
            args = dict(arguments)
            request = {"tool": name, "args": args}
            for field, envelope_key in ENVELOPE_FIELDS.items():
                if field in args:
                    request[envelope_key] = args.pop(field)
            long_running = name in {"capture_view", "import_model", "query_scene_distance"}
            timeout = httpx.Timeout(5, read=None) if long_running else client.timeout
            response = await client.post(endpoint + "/call", json=request, timeout=timeout)
            if response.is_error and "application/json" not in response.headers.get("content-type", ""):
                response.raise_for_status()
            payload = response.json()
            failed = response.is_error or payload.get("status") != "ok"
            content = []
            if name == "capture_view" and not failed:
                result = payload["result"]
                labels = []
                for index, image in enumerate(result["images"]):
                    content.append(types.ImageContent(type="image", mimeType=image["mime_type"], data=image.pop("data")))
                    image["content_index"] = index
                    labels.append(f"{index} {image['view']}")
                message = (f"Captured {result['branch']} step {result['step']} (world v{result['world_version']}). "
                           f"Image blocks in zero-based order are {', '.join(labels)}.")
            else:
                message = json.dumps(payload, ensure_ascii=False)
            content.append(types.TextContent(type="text", text=message))
            return types.CallToolResult(
                content=content, structuredContent=payload, isError=failed,
            )

        async with stdio_server() as (reader, writer):
            await server.run(reader, writer, server.create_initialization_options())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:5173",
                        help="URL of the running workbench or standalone AnGrid tool server")
    parser.add_argument("--document", help="Pin all tools to this document ID (or use a workbench ?document= link)")
    try:
        args = parser.parse_args()
        asyncio.run(serve(args.url, args.document))
    except ValueError as exc:
        parser.error(str(exc))
    except ModuleNotFoundError as exc:
        if exc.name not in {"mcp", "httpx"}:
            raise
        parser.exit(1, 'Install the MCP adapter dependency with: python -m pip install "mcp>=1.30,<2"\n')


if __name__ == "__main__":
    main()
