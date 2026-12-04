"""Expose the running AnGrid workbench's tool catalog to an MCP stdio client."""

import argparse
import asyncio
from copy import deepcopy
import json
import os
import re
from pathlib import Path
from time import monotonic
from urllib.parse import parse_qs, urlsplit, urlunsplit
from uuid import uuid4

from ..geometry.queries.cell_selection import WHOLE_CELL_SCAN_SCOPES
from ..protocol.tools import AGENT_DIAGNOSTIC_TOOLS
from ..protocol.tool_profiles import (
    DEFAULT_TOOL_PROFILE, INDEXED_SURFACE_TOOLS, TOOL_PROFILES, VOXEL_SPATIAL_OPERATIONS, VOXEL_TOOLS,
)
from .voxel_receipts import voxel_receipt


# Keep the envelope branch distinct from the target branch of history_switch.
ENVELOPE_FIELDS = {"request_branch": "branch", "tool_version": "tool_version",
                   "call_id": "call_id", "session_id": "session_id",
                   "expected_revision": "expected_revision", "source_message": "source_message"}

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SKILL_RESOURCES = {
    "angrid://skills/angrid-geometry": (
        "angrid-geometry", "Operate the AnGrid editor and choose a workflow.", ".agents/skills/angrid-geometry/SKILL.md"),
    "angrid://skills/angrid-geometry/workflows": (
        "Geometry workflows", "Recursive observations, measurements, edits and verification.",
        ".agents/skills/angrid-geometry/references/geometry-workflows.md"),
    "angrid://skills/angrid-explore": (
        "angrid-explore", "How to investigate a geometry subproblem and document an actual trial.", "docs/skill工具调用研究草案.md/SKILL.md"),
    "angrid://skills/angrid-explore/experience": (
        "AnGrid exploration notes", "Worked trials, counterexamples and open questions for the ten contest tasks.",
        "docs/skill工具调用研究草案.md/AI实现过程经历草案.md"),
}

_VOXEL_GUIDE = ".agents/skills/angrid-geometry/references/voxel-workflows.md"
VOXEL_RESOURCES = {
    "angrid://skills/angrid-geometry": ("AnGrid voxel geometry", "Operate the editor using stored cells.", _VOXEL_GUIDE),
    "angrid://skills/angrid-geometry/workflows": ("Voxel workflows", "Select and recheck local cell evidence.", _VOXEL_GUIDE),
}

VOXEL_INSTRUCTIONS = (
    "The voxel tool profile is active. Use search_tools, describe_tool and call_tool on this connection for all "
    "AnGrid observations and edits. Source-file import builds the initial occupancy tree. Use its stored cells "
    "for downstream geometry. For location or extents use geometry-locate-bounds. Start an unknown region at "
    "depth 1 to 3 with geometry-select-cells and expand the relevant mixed branches. Reuse certified solid or "
    "empty cells at their stored size. On zero matches, inspect state_filter.accepted_states and "
    "state_filter.excluded_counts_by_state; the result applies only to that filter, scope and depth. For an oriented text slice, "
    "use geometry-select-cells with format=ascii, slice_axis and slice_m. For a single axial cell section "
    "use geometry-measure-cells with measure=section and slice_m. MCP exploration defaults to scan_scope=local. "
    "Select a whole-part objective only when the task requires that aggregate or inventory. Compare material "
    "selections for static contact or clearance. Inspect a bounded "
    "opening with geometry-check-cell-passage and trace section components with geometry-track-cell-layers. "
    "For local layers crop local_box_m to the feature. detail=summary limits output size. To measure distance "
    "to a floor-level opening, use geometry-measure-cell-opening-distance on the possible host walls. "
    "Bound footprint containment or outside area with geometry-compare-cell-footprints. If the bounds leave "
    "the decision unresolved, geometry-query-projection-containment can check the relevant parts using indexed faces. "
    "Prepare support and projection grids at import or supply indexed_grid_pitch_m for missing grids. "
    "Distance to a caller-supplied segment alone leaves its identity unverified. Resume bounded volume, "
    "clearance and rotation searches using the same operation and its latest continuation_ref. "
    "Check linear and angular travel using motion-check-cell-translation and motion-check-cell-rotation. "
    "If an unresolved pair still affects the answer, cite the cell receipt and remaining path or angular interval "
    "in source_message before using indexed faces. After cell-based location, mesh-preserving edits and explicit mesh topology checks may use indexed triangles; "
    "identify the exact deliverable that requires them. An octree triangle prefilter is not a voxel-cell search. When cell bounds straddle a tolerance, use geometry-measure-section or "
    "geometry-match-section-contours for indexed contours, or motion-check-rotation for rotation. Check "
    "coverage, indexed_surface_face_reads and source_blob_reads. Legacy assets may require an explicit "
    "model-prepare-surface-index. Bind every observation to its branch and "
    "step. Check upper and lower bounds, budgets and remaining regions. If the stored evidence cannot resolve the "
    "requested fact, report the interval, stopping reason and local cells that need more evidence. "
    "Use include_diagnostics for local leaf patches and surface levels. "
    "Treat an empty exact-ID search as an unavailable operation. Do not bypass the selected profile with direct HTTP, "
    "shell commands, scripts, file inspection or another tool connection. "
    "Read history_read for the initial cursor or after a version conflict. Reuse state from each successful write "
    "for the next session_id, expected_revision and base_version. Place multiple known assets with one "
    "model-instantiate-geometry-assets operation. The import registration transform restores the file pose. "
    "Measure lengths, supports and pivots on the selected parts using cells. "
    "Reuse the same call_id and arguments when retrying an edit. Use one trace_id per task. "
    "Read angrid://skills/angrid-geometry for the voxel workflows."
)

_VOXEL_DESCRIPTIONS = {
    "geometry-query-spatial": "Batch stored-cell diagnostics on one immutable part. Reuse DAG and brick layouts for "
                              "selection, trace a segment in asset-local metres, or query material at finest-grid "
                              "integer indices with OpenVDB.",
    "history_read": "Read the current cursor, a page of step summaries or one recorded step.",
    "state_read": "Read world poses, selection and voxel asset summaries at a recorded step. "
                  "Measure part supports and projections using geometry-measure-cells.",
    "list_geometry_parts": "List part IDs, per-part occupied-cell envelopes, grid sizes, occupancy semantics and "
                           "stored projection/support grids (asset-local axis, kind and pitch). "
                           "Each occupied_representation_bounds_m encloses solid and boundary cells in asset coordinates.",
    "model-export-geometry": "Export occupied cells (voxel) or persisted part triangles (indexed) from a saved pose "
                             "to GLB. Use mode=parts for multiple indexed parts.",
    "geometry-measure-section": "Intersect a plane with persisted octree face candidates. Measure complete closed contours.",
    "geometry-query-projection-containment": "Check whether one selected part footprint is entirely covered by "
                                             "another, including holes and overhanging edges. Uses the persisted face "
                                             "index at the requested pose and returns outside area and a witness.",
    "geometry-compare-cell-footprints": "Bound overlap and outside area of two projected cell selections. "
                                        "Inspect the bounds against the requested precision before considering indexed contours.",
    "geometry-measure-volume": "Measure material volume of a part or a part union. source_mesh integrates closed "
                               "shells from the persisted face index. For one part, supply an asset-local "
                               "plane_point_m and plane_normal to measure both half-space volumes. "
                               "octree_bounds returns stored-cell bounds.",
    "motion-check-rotation": "Check continuous rotational collision during a rigid rotation. Sweep the moving "
                             "geometry around a pivot using stored octree bounds and indexed mesh triangles. "
                             "Measure first contact, penetration and unresolved angle intervals. Optionally set "
                             "followup_strategy to local or jev to propose a query for an unresolved pair.",
    "motion-check-translation": "Check a continuous rigid translation including terminal support or subvoxel fits. "
                                "Starts from certified whole-part bounds, then sweeps candidate indexed faces as needed. "
                                "For unresolved cell travel use displacement_m. Read complete, penetration and end_support_contact.",
}


def profile_catalog(definitions, profile):
    """Filter freshly loaded definitions for both MCP discovery and solver handoff."""
    if profile == "full":
        return definitions
    if profile != "voxel":
        raise ValueError(f"Unknown tool profile: {profile}")
    allowed = []
    for definition in definitions:
        name = definition["name"]
        diagnostic = definition.get("agent_visibility") == "diagnostic" or name in AGENT_DIAGNOSTIC_TOOLS
        if name not in VOXEL_TOOLS or (diagnostic and definition.get("annotations", {}).get("readOnlyHint") is not True):
            continue
        props = definition["inputSchema"]["properties"]
        if name == "geometry-query-spatial":
            items = props.get("operations", {}).get("items", {})
            options = [option for option in items.get("oneOf", ())
                       if option.get("properties", {}).get("op", {}).get("const") in VOXEL_SPATIAL_OPERATIONS]
            if not options:
                continue
            items["oneOf"] = options
        if name == "import_model":
            scope = props.get("local_refinement", {}).get("properties", {}).get("scan_scope")
            if scope:
                scope["default"] = "local"
        if name in INDEXED_SURFACE_TOOLS:
            if "indexed_only" not in props.get("surface_policy", {}).get("enum", ()):
                continue
            props["surface_policy"] = {"type": "string", "enum": ["indexed_only"], "default": "indexed_only"}
        if name == "model-export-geometry":
            if "voxel" not in props.get("surface", {}).get("enum", ()):
                continue
            permitted = [s for s in ("voxel", "indexed") if s in props["surface"]["enum"]]
            props["surface"] = {"type": "string", "enum": permitted, "default": "voxel"}
        if name == "history_read":
            definition["inputSchema"]["properties"].pop("include_record", None)
        if name in _VOXEL_DESCRIPTIONS:
            definition["description"] = _VOXEL_DESCRIPTIONS[name]
        allowed.append(definition)
    return allowed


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


def discovery_tools(tool_profile=DEFAULT_TOOL_PROFILE, *, task_brief=False):
    from mcp.types import Tool

    operation_name = {"type": "string", "minLength": 1, "description": "Exact editor operation ID"}
    diagnostics = (" Set include_diagnostics=true for available read-only occupancy diagnostics."
                   if tool_profile == "voxel" else
                   " Set include_diagnostics=true for cell- or source-face-level diagnostics when evidence is unresolved.")
    return [
        Tool(name="search_tools", description="Find AnGrid operations by ID, English or Chinese keywords. "
             "Returns candidate descriptions, effects and cube-query metadata from the selected profile."
             + (" Exact IDs and spatial suboperations return a compact call_signature and a call_template when available." if task_brief else "")
             + diagnostics,
             inputSchema={"type": "object", "properties": {
                 "query": {"type": "string", "minLength": 1},
                 "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 6},
                 "include_diagnostics": {"type": "boolean", "default": False}},
                 "required": ["query"], "additionalProperties": False},
             annotations={"readOnlyHint": True}),
        Tool(name="describe_tool", description="Get one editor operation's exact MCP parameters, required "
             "fields, annotations and geometry metadata before calling it." + diagnostics,
             inputSchema={"type": "object", "properties": {
                 "name": operation_name,
                 "include_diagnostics": {"type": "boolean", "default": False}},
                          "required": ["name"], "additionalProperties": False},
             annotations={"readOnlyHint": True}),
        Tool(name="call_tool", description="Execute one named AnGrid editor operation. Can change the project. "
             "Pass its parameters and revision/session fields together in arguments. A journaled call returns "
             "its execution_id for this project's evidence_call_ids." + diagnostics,
             inputSchema={"type": "object", "properties": {"name": operation_name,
                          "arguments": {"type": "object"},
                          "working_copy_id": {"type": "string", "pattern": "^[0-9a-f]{32}$",
                                              "description": "For a branch_project copy from this connection or solver run, "
                                              "pass its result.document.id here on each call. Read history_read there "
                                              "for its own edit cursor. Omit to use the initially bound project."},
                          "include_diagnostics": {"type": "boolean", "default": False}},
                          "required": ["name", "arguments"], "additionalProperties": False},
             annotations={"readOnlyHint": False, "destructiveHint": True}),
    ]


def operation_definition(definition):
    from mcp.types import Tool

    schema = deepcopy(definition["inputSchema"])
    if "scan_scope" in schema["properties"]:
        schema["properties"]["scan_scope"]["default"] = "local"
    schema["properties"].update(
        request_branch={"type": "string", "minLength": 1,
                        "description": "Branch to query on reads, or required active branch on writes"},
        tool_version={"type": "integer", "enum": [definition["tool_version"]],
                      "default": definition["tool_version"]},
        call_id={"type": "string", "minLength": 1,
                 "description": "Caller ID. Reuse for an identical write retry in this session."},
        trace_id={"type": "string", "pattern": "^[!-~]{1,128}$",
                  "description": "Optional task ID for direct MCP calls. Project AI turns use the workbench trace ID."},
        source_message={"type": "string", "description": "Brief purpose of this call. For a follow-up observation, "
                        "state which prior geometric evidence led to this selection and what it will check. For indexed-face "
                        "fallback cite the unresolved cell receipt and tolerance, or identify the original-mesh requirement."},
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
    for field in ("tool_group", "octree_usage", "agent_visibility"):
        if field in definition:
            metadata[field] = definition[field]
    return Tool(
        name=definition["name"], title=definition.get("title", definition["name"]),
        description=definition["description"], inputSchema=schema,
        annotations=definition["annotations"],
        _meta={"angrid": metadata},
    )


async def serve(url, document=None, tool_profile=DEFAULT_TOOL_PROFILE, *, task_brief=False):
    import httpx
    import mcp.types as types
    from mcp.server import Server
    from mcp.server.lowlevel.helper_types import ReadResourceContents
    from mcp.server.stdio import stdio_server

    from ..protocol.tool_discovery import search_tools

    if tool_profile not in TOOL_PROFILES:
        raise ValueError(f"Unknown tool profile: {tool_profile}")
    voxel = tool_profile == "voxel"
    instructions = VOXEL_INSTRUCTIONS if voxel else (
        "Find operations with search_tools, inspect their schemas with describe_tool, "
        "and execute them through call_tool. An empty exact-ID search means that operation is unavailable "
        "in the connected catalog at the requested visibility. Search by the geometric predicate for alternatives. "
        "Treat the cube hierarchy as the common spatial model. First express the task as target objects, "
        "coordinate frame, geometric predicate or measurement, and required tolerance. Prefer a composed "
        "measurement or motion operation that evaluates relevant cells internally. For an indexed part use "
        "geometry-select-cells for local observation and pass its selection to geometry-measure-cells for material "
        "volume, projection or section along a local grid axis, geometry-align-cells for support alignment, geometry-measure-cell-clearance "
        "for material distance, or geometry-extrude-cells for an axial extrusion. Find all candidate heights "
        "with geometry-find-cell-sections. Check complete footprint containment and outside area with "
        "geometry-query-projection-containment. Use geometry-compare-cell-footprints for selected-cell bounds. "
        "Measure footprint-edge clearance to a finite world-plane segment with geometry-measure-cell-footprint-distance. "
    "Use geometry-clip-cells for occupancy edits, and mesh split operations only when the deliverable requires the original surface. "
    "For an indexed-face query after uncertain cells, cite the unresolved cell receipt, scope, and tolerance in source_message. "
    "Use motion-check-cell-rotation and "
        "motion-check-cell-translation for continuous stored-cell movement. geometry-match-cell-features proposes "
        "a planar rigid alignment from local solid or empty features. Verify travel and final support after alignment. "
        "Use geometry-check-cell-passage for a bounded through-opening, geometry-track-cell-layers for section "
        "correspondences, and geometry-compare-cell-material for static 3D contact and difference volumes. "
        "For local recognition refine the selection around the candidate and test its geometry at neighboring layers. "
        "geometry-fit-cell-datum and geometry-measure-cell-datum-angle report fit uncertainty and local rechecks. "
        "Check interval width and frontier against the requested tolerance. A source-surface distance between nested "
        "objects can be positive even when their material sets overlap. Use query_entity_relation with source_surface "
        "for that distance, source_topology for explicit source contact, and geometry-measure-projection for arbitrary "
        "projection planes. For general entity-relation queries the default source_policy is adaptive_cells. "
        "Use voxel_only when stored occupied boxes are the requested representation. If triangle_budget is supplied, "
        "set source_policy explicitly. Report the chosen basis, unresolved bounds and any source fallback. "
        "adaptive_cells accepts epsilon_m and threshold_m; source_topology does not. "
        "adaptive_cells uses cell bounds for conservative lower bounds and source-triangle or certified "
        "solid-cell witnesses for upper bounds. Exact touching can remain undetermined when the evidence "
        "does not distinguish contact from overlap. Uncertified volumes return source-surface distance "
        "when source-face coverage is complete, with an undetermined volume relation. Incomplete face "
        "coverage leaves the result unresolved. "
        "Do not manually loop over cells or source faces for an ordinary query. "
        "When a normal query leaves an ambiguity, search and describe with include_diagnostics=true, then "
        "inspect only the unresolved region. A completed traversal alone does not prove the requested conclusion. "
        "Read history_read before editing. Include state.session_id as session_id on writes to bind the edit "
        "to this running workbench. Use state.revision as expected_revision "
        "and state.world_version as base_version for geometry edits. "
        "Provide a unique call_id for each edit and reuse it with identical arguments if retrying. "
        "The project AI session groups calls by its active turn automatically. For direct MCP use, "
        "reuse a trace_id across the reads and writes for one task so the workbench can show its calls together. "
        "On a revision conflict read again before choosing an action. "
        "For AnGrid editor tasks, read angrid://skills/angrid-geometry."
    )
    resources = VOXEL_RESOURCES if voxel else SKILL_RESOURCES
    if task_brief:
        instructions = (
            "Find operations by literal catalog terms with search_tools, using Chinese or English operation words "
            "or an exact operation ID. Check readOnlyHint and effect to distinguish a preview "
            "from an edit. Fill a call_template with real values and pass it to call_tool. For a group, "
            "use the chosen op's required fields from call_signature.operations_by_op. "
            "Use describe_tool for missing parameters or conditions "
            "and call_tool for observations and edits in the bound project. Report results with evidence from "
            "the current branch and step, including unresolved requirements."
        )
        resources = {}
    instructions += (
        " To edit a branch_project copy, execute result.next_call for the copy's cursor, then pass "
        "working_copy_id beside name and arguments on every call targeting that copy. "
        "Omit working_copy_id to use the original project."
    )
    server = Server("AnGrid", instructions=instructions)

    @server.list_resources()
    async def list_resources():
        return [types.Resource(uri=uri, name=name, description=description, mimeType="text/markdown")
                for uri, (name, description, _) in resources.items()]

    @server.read_resource()
    async def read_resource(uri):
        resource = resources.get(str(uri))
        if resource is None:
            raise ValueError("Unknown AnGrid resource")
        return [ReadResourceContents((PROJECT_ROOT / resource[2]).read_text(encoding="utf-8"), "text/markdown")]

    endpoint = tool_endpoint(url, document)
    client_headers = {"X-AnGrid-Client": "mcp", "X-AnGrid-Client-Id": uuid4().hex}
    task_trace_id = os.environ.get("ANGRID_TRACE_ID")
    if not task_trace_id or not re.fullmatch(r"[!-~]{1,128}", task_trace_id):
        task_trace_id = None
    async with httpx.AsyncClient(trust_env=False, headers=client_headers) as client:
        async def fetch_definitions():
            response = await client.get(endpoint)
            response.raise_for_status()
            definitions = response.json()["tools"]
            return profile_catalog(definitions, tool_profile)

        catalog = None
        catalog_until = 0
        catalog_lock = asyncio.Lock()

        async def read_definitions():
            nonlocal catalog, catalog_until
            if not voxel:
                return await fetch_definitions()
            # A short cache bounds changes after a workbench restart; concurrent first reads share one GET.
            async with catalog_lock:
                if catalog is None or monotonic() >= catalog_until:
                    catalog = await fetch_definitions()
                    catalog_until = monotonic() + 30
                return catalog

        async def require_definition(name, include_diagnostics):
            if voxel and name not in VOXEL_TOOLS:
                raise ValueError(f"{name} is unavailable in the voxel tool profile")
            for definition in await read_definitions():
                if definition["name"] == name:
                    diagnostic = definition.get("agent_visibility") == "diagnostic" or name in AGENT_DIAGNOSTIC_TOOLS
                    if diagnostic and not include_diagnostics:
                        raise ValueError("This diagnostic operation requires include_diagnostics=true.")
                    return definition
            raise ValueError(f"Unknown editor operation in the connected catalog: {name}")

        @server.list_tools()
        async def list_tools():
            return discovery_tools(tool_profile, task_brief=task_brief)

        @server.call_tool()
        async def call_tool(name, arguments):
            if name == "search_tools":
                return {"tools": search_tools(await read_definitions(), **arguments, literal_only=task_brief)}
            if name == "describe_tool":
                include_diagnostics = arguments.get("include_diagnostics", False)
                if type(include_diagnostics) is not bool:
                    raise ValueError("include_diagnostics must be a boolean")
                definition = await require_definition(arguments["name"], include_diagnostics)
                return operation_definition(definition).model_dump(by_alias=True, exclude_none=True)
            if name != "call_tool":
                raise ValueError(f"Unknown MCP tool: {name}")
            include_diagnostics = arguments.get("include_diagnostics", False)
            if type(include_diagnostics) is not bool:
                raise ValueError("include_diagnostics must be a boolean")
            working_copy = arguments.get("working_copy_id")
            if working_copy is not None and (not isinstance(working_copy, str) or not re.fullmatch(r"[0-9a-f]{32}", working_copy)):
                raise ValueError("working_copy_id must be the document ID returned by branch_project")
            name, arguments = arguments["name"], arguments["arguments"]
            definition = None
            if voxel or name in WHOLE_CELL_SCAN_SCOPES:
                definition = await require_definition(name, include_diagnostics)
            elif name in AGENT_DIAGNOSTIC_TOOLS and not include_diagnostics:
                raise ValueError("This diagnostic operation requires include_diagnostics=true.")
            args = dict(arguments)
            if voxel and name == "geometry-query-spatial":
                operations = args.get("operations")
                if not isinstance(operations, list) or not operations:
                    raise ValueError("operations must be a non-empty list")
                for operation in operations:
                    op = operation.get("op") if isinstance(operation, dict) else None
                    if not isinstance(op, str) or op not in VOXEL_SPATIAL_OPERATIONS:
                        raise ValueError(f"Spatial operation {op!r} is unavailable in the voxel tool profile.")
            if (voxel and name == "import_model" and isinstance(args.get("local_refinement"), dict)
                    and "scan_scope" in definition["inputSchema"]["properties"].get("local_refinement", {}).get("properties", {})):
                refinement = args["local_refinement"] = dict(args["local_refinement"])
                refinement.setdefault("scan_scope", "local")
            if definition and "scan_scope" in definition["inputSchema"]["properties"]:
                scope = definition["inputSchema"]["properties"]["scan_scope"]
                if args.setdefault("scan_scope", "local") not in scope["enum"]:
                    raise ValueError(f"scan_scope must be one of {scope['enum']}")
                if args["scan_scope"] != "local" and not (
                        isinstance(args.get("source_message"), str) and args["source_message"].strip()):
                    raise ValueError("Use source_message to record which whole-part result the task needs.")
            if voxel and name == "geometry-track-cell-layers" and "detail" in definition["inputSchema"]["properties"]:
                args.setdefault("detail", "summary")
            if voxel and name == "history_read" and args.get("include_record", False) is not False:
                # A full archive reads and embeds source GLBs; stop before requesting one from HTTP.
                raise ValueError("Use history_read with step or limit for voxel-profile history")
            if voxel and name in INDEXED_SURFACE_TOOLS and args.setdefault("surface_policy", "indexed_only") != "indexed_only":
                raise ValueError("The voxel tool profile requires surface_policy=indexed_only")
            if voxel and name == "model-export-geometry":
                if args.setdefault("surface", "voxel") not in definition["inputSchema"]["properties"]["surface"]["enum"]:
                    raise ValueError("This surface is unavailable in the voxel tool profile")
            headers = {}
            supplied_trace_id = args.pop("trace_id", None)
            if supplied_trace_id is not None:
                if not isinstance(supplied_trace_id, str) or not re.fullmatch(r"[!-~]{1,128}", supplied_trace_id):
                    raise ValueError("trace_id must contain 1 to 128 printable non-space ASCII characters")
            if task_trace_id:
                headers["X-AnGrid-Trace-Id"] = task_trace_id
                if working_copy is not None:
                    headers["X-AnGrid-Project-Turn"] = "1"
            elif supplied_trace_id is not None:
                headers["X-AnGrid-Trace-Id"] = supplied_trace_id
            request = {"tool": name, "args": args}
            for field, envelope_key in ENVELOPE_FIELDS.items():
                if field in args:
                    request[envelope_key] = args.pop(field)
            long_running = name in {"capture_view", "import_model", "model-export-geometry",
                                    "model-prepare-surface-index", "geometry-match-section-contours",
                                    "geometry-inspect-surface-region", "geometry-detach-surface-region",
                                    "geometry-preview-split-components", "geometry-split-components",
                                    "geometry-refine-region", "geometry-read-cell-surface", "geometry-split-part",
                                    "geometry-extract-part", "geometry-observe-cells", "geometry-select-cells",
                                    "geometry-prioritize-cell-regions",
                                    "geometry-measure-cells", "geometry-bound-cell-volume", "geometry-locate-cell-anchor", "geometry-align-cells", "geometry-measure-cell-clearance",
                                    "geometry-extrude-cells", "geometry-group-cells", "geometry-combine-cells",
                                    "geometry-find-cell-sections", "geometry-compare-cell-footprints", "geometry-clip-cells",
                                    "geometry-measure-cell-footprint-distance", "geometry-measure-cell-opening-distance",
                                    "geometry-measure-cell-support-contact",
                                    "geometry-check-cell-passage", "geometry-track-cell-layers",
                                    "geometry-compare-cell-material", "geometry-fit-cell-datum", "geometry-measure-cell-datum-angle",
                                    "motion-check-cell-rotation", "motion-check-cell-translation", "geometry-match-cell-features",
                                    "geometry-inspect-planar-patch", "geometry-offset-planar-patch", "geometry-measure-plane-angle",
                                    "geometry-edit-linked-profiles",
                                    "geometry-create-plate", "geometry-preview-plate-hole", "geometry-edit-plate-hole",
                                    "instantiate_geometry_asset", "model-instantiate-geometry-assets", "query_scene_distance",
                                    "query_entity_relation", "query_point_to_part", "resume_geometry_query",
                                    "motion-check-rotation", "geometry-measure-projection-distance", "geometry-measure-section",
                                    "geometry-measure-surface-area", "geometry-measure-projection",
                                    "geometry-query-projection-containment",
                                    "geometry-measure-volume", "geometry-find-section", "geometry-analyze-recesses",
                                    "geometry-survey-surface-levels",
                                    "geometry-match-planar-landmarks", "motion-check-translation",
                                    "model-export-posed-glb"} or (name == "geometry-rotate" and "pivot_evidence" in args)
            timeout = httpx.Timeout(5, read=None) if long_running else client.timeout
            call_url = endpoint + (f"/working-copy/{working_copy}/call" if working_copy else "/call")
            response = await client.post(call_url, json=request, headers=headers, timeout=timeout)
            if response.is_error and "application/json" not in response.headers.get("content-type", ""):
                response.raise_for_status()
            payload = response.json()
            if voxel:
                voxel_receipt(name, payload)
            failed = response.is_error or payload.get("status") != "ok"
            if working_copy is not None and not failed:
                payload["working_copy_id"] = working_copy
                if name == "analyze_geometry_components" and payload["result"].get("next_face_call"):
                    payload["result"]["next_face_call"]["working_copy_id"] = working_copy
            if not failed and name == "branch_project":
                child_id = payload["result"]["document"]["id"]
                payload["result"]["next_call"] = {"name": "history_read", "working_copy_id": child_id,
                                                  "arguments": {"limit": 0}}
            execution_id = response.headers.get("X-AnGrid-Execution-Id")
            if execution_id is not None:
                payload = {"execution_id": execution_id, **payload}
            content = []
            if name == "capture_view" and not failed:
                result = payload["result"]
                labels = []
                for index, image in enumerate(result["images"]):
                    content.append(types.ImageContent(type="image", mimeType=image["mime_type"], data=image.pop("data")))
                    image["content_index"] = index
                    label = image["view"]
                    if label == "sheet":
                        panel_order = ", ".join(panel["view"] for panel in image["panels"])
                        label = f"sheet ({panel_order}, {image['meters_per_pixel']:.6g} m/px)"
                    labels.append(f"{index} {label}")
                target = result.get("target", {})
                subject = " / ".join(target[key] for key in ("entity_id", "part_id") if key in target)
                message = (f"Captured {result['branch']} step {result['step']} (world v{result['world_version']}). "
                           + (f"Target {subject}. " if subject else "")
                           + f"Image blocks in zero-based order are {', '.join(labels)}.")
            elif name == "geometry-select-cells" and not failed and "ascii_slice" in payload["result"]:
                result = payload["result"]
                grid = result["ascii_slice"]
                subject = result["subject"]
                legend = ", ".join(f"{symbol} {state}" for symbol, state in grid["legend"].items())
                content.append(types.TextContent(type="text", text="\n".join([
                    f"{subject['entity_id']} / {subject['part_id']} · {result['branch']} step {result['step']} "
                    f"(world v{result['world_version']}, {subject['asset_ref']})",
                    f"Asset-local {grid['axis']} = {grid['position_m']} m. First pixel center {grid['first_pixel_center_m']} m. "
                    f"Column {grid['column_direction']}, row {grid['row_direction']}, pitch {grid['cell_size_m']} m.",
                    legend, *grid["rows"]
                ])))
                message = (f"{grid['width']} columns, {grid['height']} rows. "
                           f"Traversal: {result['traversal']['stop_reason']}.")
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
            if content and execution_id is not None:
                message += f" Execution ID: {execution_id}."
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
    parser.add_argument("--tool-profile", choices=TOOL_PROFILES, default=DEFAULT_TOOL_PROFILE,
                        help="Expose stored-cell tools (default) or the full workbench catalog")
    parser.add_argument("--task-brief", action="store_true",
                        help="Use literal tool discovery and omit reference workflows for a task brief")
    try:
        args = parser.parse_args()
        asyncio.run(serve(args.url, args.document, args.tool_profile, task_brief=args.task_brief))
    except ValueError as exc:
        parser.error(str(exc))
    except ModuleNotFoundError as exc:
        if exc.name not in {"mcp", "httpx"}:
            raise
        parser.exit(1, 'Install the MCP adapter dependency with: python -m pip install "mcp>=1.30,<2"\n')


if __name__ == "__main__":
    main()
