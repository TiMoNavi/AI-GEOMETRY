import type { RecordedCall } from "./RecentCallHistory";
import { recordedEdit } from "./runTimeline.ts";
import { fields } from "./spatialReview.ts";
import type { RecordedCellSelection } from "../../model/visualization";

export interface LogicLink {
  from: number;
  to: number;
  kind: "资产引用" | "续查引用" | "场景快照" | "分量编号" | "入选格地址" | "沿用观察格" | "建议调用匹配";
  evidence: string;
}

const referenceFields = {asset_ref: "资产引用", continuation_ref: "续查引用"} as const;

function inputReferences(value: unknown, refs: Map<string, LogicLink["kind"]>) {
  if (!value || typeof value !== "object") return;
  for (const [key, item] of Object.entries(value)) {
    if (Object.hasOwn(referenceFields, key) && typeof item === "string" && item && !/…|\.\.\./.test(item)) {
      refs.set(key + "=" + item, referenceFields[key as keyof typeof referenceFields]);
    } else if (item && typeof item === "object") inputReferences(item, refs);
  }
}

function snapshotKey(branch: string, step: number, version?: number) {
  return version !== undefined ? JSON.stringify([branch, step, version]) : undefined;
}

function cellKey(entity: unknown, part: unknown, region: Record<string, unknown>, snapshot?: string) {
  if (!snapshot || typeof entity !== "string" || typeof part !== "string" ||
      !Number.isSafeInteger(region.depth) || !Number.isSafeInteger(region.morton)) return;
  return JSON.stringify([snapshot, entity, part, region.depth, region.morton]);
}

function selectionRecords(groups: RecordedCellSelection[] | undefined, source: RecordedCellSelection["source"],
                          legacy: Record<string, unknown>): Record<string, unknown>[] {
  const matches = groups?.filter(group => group.source === source);
  if (!matches?.length) return Array.isArray(legacy.regions) ? [legacy] : [];
  return matches.map(group => ({...group, regions: group.addresses.map(
    ([depth, morton]) => ({depth, morton}))}));
}

// Tool receipts and arguments are JSON. Match an executable proposal independently of object key order.
function argumentKey(value: unknown): string {
  return JSON.stringify(value, (_key, v) => v && typeof v === "object" && !Array.isArray(v)
    ? Object.fromEntries(Object.entries(v).sort(([a], [b]) => a.localeCompare(b))) : v);
}

/** A link requires a completed producer and a matching reference or versioned scene in this trace. */
export function taskLogic(calls: RecordedCall[], trace: string) {
  const nodes = calls.filter(call => call.trace_id === trace).sort((a, b) => a.id - b.id);
  const links: LogicLink[] = [];
  const refs = new Map<string, RecordedCall>(), snapshots = new Map<string, RecordedCall>();
  const components = new Map<string, RecordedCall>(), selections = new Map<string, RecordedCall>();
  const observedCells = new Map<string, RecordedCall[]>();
  const proposals = new Map<string, RecordedCall>();
  for (const call of nodes) {
    const started = Date.parse(call.started_at);
    function connect(source: RecordedCall | undefined, kind: LogicLink["kind"], evidence: string) {
      if (source?.finished_at && Date.parse(source.finished_at) <= started)
        links.push({from: source.id, to: call.id, kind, evidence});
    }
    const inputs = new Map<string, LogicLink["kind"]>();
    inputReferences(call.args, inputs);
    for (const [ref, kind] of inputs) connect(refs.get(ref), kind, ref);
    const args = call.args;
    if (typeof args.component_id === "string") {
      connect(components.get(JSON.stringify([args.asset_ref, args.part_id, args.component_id])), "分量编号", args.component_id);
    }
    const snapshot = call.visualization?.snapshot;
    const position = snapshot && snapshotKey(snapshot.branch, snapshot.step, snapshot.world_version);
    const result = fields(call.result);
    const returned = fields(result.selection);
    const recorded = call.visualization?.cell_selections;
    const directCell = call.tool === "geometry-read-cell-surface" || call.tool === "geometry-observe-cells";
    const requests = directCell ? [{entity_id: args.entity_id, part_id: args.part_id, asset_ref: result.asset_ref,
      regions: [{depth: args.depth, morton: args.morton}]}] : selectionRecords(recorded, "request", fields(args.selection));
    for (const selection of requests) {
      if (!Array.isArray(selection.regions)) continue;
      const asset = selection.asset_ref ?? (selection.entity_id === returned.entity_id &&
        selection.part_id === returned.part_id ? returned.asset_ref : undefined);
      const matches = new Map<RecordedCall, Set<string>>();
      for (const entry of selection.regions) {
        const region = fields(entry);
        const key = cellKey(selection.entity_id, selection.part_id, region, position ?? undefined);
        if (!key) continue;
        const address = `D${region.depth}/M${region.morton}`;
        connect(selections.get(key), "入选格地址", `${selection.entity_id}/${selection.part_id} · ${address}`);
        const source = observedCells.get(JSON.stringify([asset, key]))?.find(
          prior => prior.finished_at && Date.parse(prior.finished_at) <= started);
        if (source) {
          const addresses = matches.get(source) ?? new Set<string>();
          addresses.add(address);
          matches.set(source, addresses);
        }
      }
      for (const [source, addresses] of matches) {
        const shown = [...addresses].slice(0, 6).join("、");
        const count = addresses.size > 6 ? ` 等 ${addresses.size} 个格` : "";
        connect(source, "沿用观察格", `${selection.entity_id}/${selection.part_id} · ${shown}${count}`);
      }
    }
    if (proposals.size && position) {
      connect(proposals.get(argumentKey([position, call.tool, args])), "建议调用匹配", call.tool);
    }
    if (call.status !== "ok" || !call.finished_at) continue;

    // Only the returned handles are producers. Result metadata can echo inputs or propose a future call.
    const observations = call.tool === "geometry-select-cells" ? selectionRecords(recorded, "result", returned)
      : call.tool === "geometry-observe-cells" ? [{entity_id: args.entity_id, part_id: args.part_id,
        asset_ref: result.asset_ref, regions: call.visualization?.cells ?? result.cells}] : [];
    for (const observed of observations) {
      if (typeof observed.asset_ref !== "string" || !Array.isArray(observed.regions)) continue;
      for (const entry of observed.regions) {
        const key = cellKey(observed.entity_id, observed.part_id, fields(entry), position ?? undefined);
        if (!key) continue;
        const observedKey = JSON.stringify([observed.asset_ref, key]);
        const prior = observedCells.get(observedKey);
        if (prior) prior.unshift(call);
        else observedCells.set(observedKey, [call]);
      }
    }
    if (typeof result?.asset_ref === "string" && typeof result.part_id === "string" &&
        Array.isArray(result.components) && !args.component_id) {
      for (const entry of result.components) {
        const id = fields(entry).component_id;
        if (typeof id === "string") components.set(JSON.stringify([result.asset_ref, result.part_id, id]), call);
      }
    }
    const decision = call.visualization?.decision;
    if (decision?.kind === "regions") {
      const chosen = new Set(decision.selected_ids);
      for (const candidate of decision.candidates) {
        const t = candidate.target;
        const key = t && cellKey(t.entity_id, t.part_id, {depth: t.depth, morton: t.morton}, position ?? undefined);
        if (key && chosen.has(candidate.id)) selections.set(key, call);
      }
    } else if (decision?.kind === "actions" && position) {
      const plan = result?.selected_action ? result : fields(result?.followup);
      const next = fields(plan?.next_call);
      if (typeof next.name === "string" && next.arguments && typeof next.arguments === "object" &&
          !/"omitted_(?:fields|items)"\s*:/.test(JSON.stringify(next.arguments))) {
        proposals.set(argumentKey([position, next.name, next.arguments]), call);
      }
    }
    for (const field of Object.keys(referenceFields)) {
      const value = result?.[field];
      if (typeof value !== "string" || !value || /…|\.\.\./.test(value)) continue;
      const key = field + "=" + value;
      const previous = refs.get(key);
      if (!inputs.has(key) && (!previous?.finished_at || Date.parse(call.finished_at) < Date.parse(previous.finished_at)))
        refs.set(key, call);
    }
    const edit = recordedEdit(call), after = call.after, before = call.before;
    const read = edit && before && call.args.base_version === edit.version_before
      ? {branch: before.branch, step: before.head, world_version: edit.version_before} : !edit ? snapshot : undefined;
    if (read) {
      const key = snapshotKey(read.branch, read.step, read.world_version);
      if (key) connect(snapshots.get(key), "场景快照", read.branch + " · 步骤 " + read.step + " · 版本 " + read.world_version);
    }
    if (edit?.status === "ok" && after && after.head === edit.step && after.world_version === edit.version_after) {
      const key = snapshotKey(after.branch, after.head, after.world_version);
      if (key && !snapshots.has(key)) snapshots.set(key, call);
    }
  }
  return {nodes, links};
}
