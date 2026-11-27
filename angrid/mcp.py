"""Expose the running AnGrid workbench's tool catalog to an MCP stdio client."""

import argparse
import asyncio
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit, urlunsplit
from uuid import uuid4


# Keep the envelope branch distinct from the target branch of history_switch.
ENVELOPE_FIELDS = {"request_branch": "branch", "tool_version": "tool_version",
                   "call_id": "call_id", "session_id": "session_id",
                   "expected_revision": "expected_revision", "source_message": "source_message"}

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKILL_RESOURCES = {
    "angrid://skills/angrid-geometry": (
        "angrid-geometry", "Operate the AnGrid editor and choose a workflow.", ".agents/skills/angrid-geometry/SKILL.md"),
    "angrid://skills/angrid-geometry/workflows": (
        "Geometry workflows", "Recursive observations, measurements, edits and verification.",
        ".agents/skills/angrid-geometry/references/geometry-workflows.md"),
    "angrid://skills/angrid-explore": (
        "angrid-explore", "How to investigate a geometry subproblem and document an actual trial.", "docs/skill工具调用研究草案/SKILL.md"),
    "angrid://skills/angrid-explore/experience": (
        "AnGrid exploration notes", "Worked trials, counterexamples and open questions for the ten contest tasks.",
        "docs/skill工具调用研究草案/AI实现过程经历草案.md"),
}


def tool_endpoint(url, document=None):
    """Bind this adapter to the file from a workbench link or an explicit document ID."""
    address = urlsplit(url)
    linked = parse_qs(address.query, keep_blank_values=True).get("document", [])
    path_match = re.fullmatch(r"/project/(default|[0-9a-f]{32})/?", address.path)
    if address.path.startswith("/project/") and path_match is None:
        raise ValueError("invalid project path")
    path_document = path_match.group(1) if path_match else None
    if (len(linked) > 1 or (linked and document is not None and linked[0] != document)
            or (path_document is not None and linked and path_document != linked[0])
            or (path_document is not None and document is not None and path_document != document)):
        raise ValueError("workbench URL and --document must identify one document")
    target = document if document is not None else path_document or (linked[0] if linked else "default")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", target):
        raise ValueError("invalid document ID")
    base_path = "" if path_document is not None else address.path.rstrip("/")
    path = base_path + ("/api/tools" if target == "default" else f"/api/documents/{target}/tools")
    return urlunsplit((address.scheme, address.netloc, path, "", ""))


def discovery_tools():
    from mcp.types import Tool

    operation_name = {"type": "string", "minLength": 1, "description": "Exact editor operation ID"}
    return [
        Tool(name="search_tools", description="Find AnGrid operations by ID, English or Chinese keywords. "
             "Returns candidate descriptions, effects and octree usage.",
             inputSchema={"type": "object", "properties": {
                 "query": {"type": "string", "minLength": 1},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 6}},
                 "required": ["query"], "additionalProperties": False},
             annotations={"readOnlyHint": True}),
        Tool(name="describe_tool", description="Get one editor operation's exact MCP parameters, required "
             "fields, annotations and geometry metadata before calling it.",
             inputSchema={"type": "object", "properties": {"name": operation_name},
                          "required": ["name"], "additionalProperties": False},
             annotations={"readOnlyHint": True}),
        Tool(name="call_tool", description="Execute one named AnGrid editor operation. Can change the project. "
             "Pass its parameters and revision/session fields together in arguments.",
             inputSchema={"type": "object", "properties": {"name": operation_name,
                          "arguments": {"type": "object"}},
                          "required": ["name", "arguments"], "additionalProperties": False},
             annotations={"readOnlyHint": False, "destructiveHint": True}),
    ]


def operation_definition(definition):
    from mcp.types import Tool

    schema = definition["inputSchema"]
    schema["properties"].update(
        request_branch={"type": "string", "minLength": 1,
                        "description": "Branch to query on reads, or required active branch on writes"},
        tool_version={"type": "integer", "enum": [definition["tool_version"]],
                      "default": definition["tool_version"]},
        call_id={"type": "string", "minLength": 1,
                 "description": "Caller ID. Reuse for an identical write retry in this session."},
        trace_id={"type": "string", "pattern": "^[!-~]{1,128}$",
                  "description": "Reuse this task ID across related reads and writes to group their execution history."},
        source_message={"type": "string", "description": "Originating user instruction"},
        session_id={"type": "string", "minLength": 1,
                    "description": "state.session_id from the workbench being edited"},
    )
    if not definition["annotations"]["readOnlyHint"]:
        schema["properties"].update(
            expected_revision={"type": "integer", "minimum": 0,
                               "description": "state.revision from the last tool response"},
        )
        required_envelope = definition.get("required_envelope")
        if required_envelope is None:  # Earlier HTTP catalogs published only the scope.
            required_envelope = ["expected_revision"]
            if definition["scope"] == "workspace":
                required_envelope.append("call_id")
        schema["required"].extend(required_envelope)
    metadata = {key: definition[key] for key in ("tool_version", "effect", "scope")}
    for field in ("tool_group", "octree_usage"):
        if field in definition:
            metadata[field] = definition[field]
    return Tool(
        name=definition["name"], title=definition.get("title", definition["name"]),
        description=definition["description"], inputSchema=schema,
        annotations=definition["annotations"],
        _meta={"angrid": metadata},
    )


async def serve(url, document=None):
    import httpx
    import mcp.types as types
    from mcp.server import Server
    from mcp.server.lowlevel.helper_types import ReadResourceContents
    from mcp.server.stdio import stdio_server

    from .tool_discovery import search_tools

    server = Server("AnGrid", instructions=(
        "Find operations with search_tools, inspect their schemas with describe_tool, "
        "and execute them through call_tool. "
        "Read history_read before editing. Include state.session_id as session_id on writes to bind the edit "
        "to this running workbench. Use state.revision as expected_revision "
        "and state.world_version as base_version for geometry edits. "
        "Provide a unique call_id for each edit and reuse it with identical arguments if retrying. "
        "Reuse a trace_id across the reads and writes for one task so the workbench can show its calls together. "
        "On a revision conflict read again before choosing an action. "
        "For AnGrid editor tasks, read angrid://skills/angrid-geometry."
    ))

    @server.list_resources()
    async def list_resources():
        return [types.Resource(uri=uri, name=name, description=description, mimeType="text/markdown")
                for uri, (name, description, _) in SKILL_RESOURCES.items()]

    @server.read_resource()
    async def read_resource(uri):
        resource = SKILL_RESOURCES.get(str(uri))
        if resource is None:
            raise ValueError("Unknown AnGrid resource")
        return [ReadResourceContents((PROJECT_ROOT / resource[2]).read_text(encoding="utf-8"), "text/markdown")]

    endpoint = tool_endpoint(url, document)
    client_headers = {"X-AnGrid-Client": "mcp", "X-AnGrid-Client-Id": uuid4().hex}
    async with httpx.AsyncClient(trust_env=False, headers=client_headers) as client:
        async def read_definitions():
            response = await client.get(endpoint)
            response.raise_for_status()
            return response.json()["tools"]

        @server.list_tools()
        async def list_tools():
            return discovery_tools()

        @server.call_tool()
        async def call_tool(name, arguments):
            if name == "search_tools":
                return {"tools": search_tools(await read_definitions(), **arguments)}
            if name == "describe_tool":
                for definition in await read_definitions():
                    if definition["name"] == arguments["name"]:
                        tool = operation_definition(definition)
                        return tool.model_dump(by_alias=True, exclude_none=True)
                raise ValueError(f"Unknown editor operation: {arguments['name']}")
            if name != "call_tool":
                raise ValueError(f"Unknown MCP tool: {name}")
            name, arguments = arguments["name"], arguments["arguments"]
            args = dict(arguments)
            headers = {}
            if "trace_id" in args:
                trace_id = args.pop("trace_id")
                if not isinstance(trace_id, str) or not re.fullmatch(r"[!-~]{1,128}", trace_id):
                    raise ValueError("trace_id must contain 1 to 128 printable non-space ASCII characters")
                headers["X-AnGrid-Trace-Id"] = trace_id
            request = {"tool": name, "args": args}
            for field, envelope_key in ENVELOPE_FIELDS.items():
                if field in args:
                    request[envelope_key] = args.pop(field)
            long_running = name in {"capture_view", "import_model", "model-export-geometry",
                                    "geometry-inspect-surface-region", "geometry-detach-surface-region",
                                    "geometry-refine-region", "geometry-read-cell-surface", "geometry-split-part",
                                    "geometry-extract-part", "geometry-observe-cells",
                                    "geometry-inspect-planar-patch", "geometry-offset-planar-patch", "geometry-measure-plane-angle",
                                    "geometry-create-plate", "geometry-preview-plate-hole", "geometry-edit-plate-hole",
                                    "instantiate_geometry_asset", "query_scene_distance",
                                    "query_entity_relation", "query_point_to_part", "resume_geometry_query",
                                    "motion-check-rotation", "geometry-measure-projection-distance", "geometry-measure-section",
                                    "geometry-measure-surface-area", "geometry-measure-projection",
                                    "geometry-measure-volume", "geometry-find-section", "geometry-analyze-recesses",
                                    "geometry-survey-surface-levels",
                                    "geometry-match-planar-landmarks", "motion-check-translation",
                                    "model-export-posed-glb"}
            timeout = httpx.Timeout(5, read=None) if long_running else client.timeout
            response = await client.post(endpoint + "/call", json=request, headers=headers, timeout=timeout)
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
            elif name in {"model-export-geometry", "model-export-posed-glb"} and not failed:
                result = payload["result"]
                resource = types.BlobResourceContents(
                    uri="angrid://export/scene.glb", mimeType="model/gltf-binary",
                    blob=result.pop("content_base64"),
                )
                content.append(types.EmbeddedResource(type="resource", resource=resource))
                result["content_index"] = 0
                if name == "model-export-geometry":
                    message = f"GLB from {result['branch']} step {result['step']}, {result['triangle_count']} triangles."
                else:
                    message = f"Posed source GLB from {result['asset_ref']}, {result['byte_length']} bytes."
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
    parser.add_argument("--document", help="Pin all tools to this document ID (or use a project path or ?document= link)")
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
