import { decodeMorton, type Vec3 } from "../../model/replay.ts";
import { lowerBoundGuide } from "./clearanceReview.ts";
import type { SurfacePatch, VisualizationReceipt, VisualizationTarget } from "../../model/visualization";
import { addFitEvidence } from "./datumEvidence.ts";
import { sourceSurfaceDistanceSummary } from "./callNarrative.ts";
import { decisionFrame } from "./decisionReview.ts";
import { translationPath } from "./translationReview.ts";

export const fields = (v: unknown): Record<string, unknown> =>
  v && typeof v === "object" && !Array.isArray(v) ? v as Record<string, unknown> : {};
const finite = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const vector = (v: unknown): v is Vec3 => Array.isArray(v) && v.length === 3 && v.every(finite);
const pair = (v: unknown): v is [number, number] => Array.isArray(v) && v.length === 2 && v.every(finite);
export const dimension = (n: number) => Number(n.toPrecision(6)).toString();
export const coordinates = (v: unknown) => vector(v) ? "(" + v.map(dimension).join(", ") + ")" : "";

export type ReportedPartLabels = Record<string, Record<string, string>>;

/** Read explicit object–ID associations from the final report of the same agent turn. */
export function recordedTargetLabels(events: readonly {role: string; event_type: string; content: string;
  trace_id?: string | null}[]): ReportedPartLabels {
  const labels: ReportedPartLabels = Object.create(null);
  for (const event of events) {
    if (event.role !== "assistant" || event.event_type !== "message" || !event.trace_id) continue;
    const parts: Record<string, string> = Object.create(null);
    for (const raw of event.content.split(/\r?\n/)) {
      const line = raw.replace(/[`*]/g, "").trim();
      const item = line.match(/^[-+]\s*([\p{Script=Han}A-Za-z][\p{Script=Han}A-Za-z ]{0,24})\s*[：:]\s*([A-Za-z]+\d+(?:\s*[,，、]\s*[A-Za-z]+\d+)*)$/u);
      const cell = line.match(/^\|\s*([\p{Script=Han}A-Za-z][\p{Script=Han}A-Za-z ]{0,24})\s+([A-Za-z]+\d+)\s*\|/u);
      const match = item ?? cell;
      if (!match) continue;
      for (const id of match[2].split(/\s*[,，、]\s*/)) {
        const name = match[1].trim();
        // A report may assign conflicting names. Keep its identifiers in that case.
        parts[id] = parts[id] === undefined || parts[id] === name ? name : "";
      }
    }
    labels[event.trace_id] = parts;
  }
  return labels;
}

export function callTargetLabel(call: {trace_id?: string | null; visualization?: {
  targets?: {part_id?: string; entity_id: string}[]; asset_geometry?: {part_id?: string}}}, labels?: ReportedPartLabels): string {
  if (call.visualization?.asset_geometry?.part_id) return call.visualization.asset_geometry.part_id + "（资产）";
  const ids = [...new Set(call.visualization?.targets?.map(t => t.part_id || t.entity_id))];
  const names = call.trace_id && labels ? labels[call.trace_id] : undefined;
  const named = ids.some(id => names && Object.hasOwn(names, id) && names[id]);
  return ids.map(id => names && Object.hasOwn(names, id) && names[id] ? names[id] + " " + id : id).join(" ↔ ") +
    (named ? "（本轮 AI 报告称谓）" : "");
}

function walkSummary(result: Record<string, unknown>, includePart = false) {
  const walk = fields(result.traversal), selection = fields(result.selection);
  if (!finite(walk.visited_nodes)) return "";
  const regions = Array.isArray(selection.regions) ? selection.regions.map(fields) : [];
  const root = regions.length === 1 && regions[0].depth === 0 && regions[0].morton === 0;
  const where = root ? "从部件根格 D0 开始" : "遍历输入选区";
  const part = includePart && typeof selection.part_id === "string" ? selection.part_id + " " : "";
  return part + where + "，访问 " + walk.visited_nodes + " 个格" +
    (finite(walk.node_reads) ? "，读取 " + walk.node_reads + " 个存储节点" : "");
}

function target(selection: unknown, role: VisualizationTarget["role"]): VisualizationTarget[] {
  const s = fields(selection);
  return typeof s.entity_id === "string"
    ? [{entity_id: s.entity_id, ...(typeof s.part_id === "string" && {part_id: s.part_id}), role}] : [];
}

function candidateTarget(selection: unknown, role: VisualizationTarget["role"], header: unknown, addr: unknown) {
  const targets = target(selection, role);
  const tree = fields(header), {depth, morton} = fields(addr);
  if (!targets.length || !finite(depth) || !Number.isInteger(depth) || depth < 0 || depth > 17 ||
      !finite(morton) || !Number.isSafeInteger(morton) || morton < 0 || morton >= 8 ** depth ||
      !vector(tree.root_origin_m) || !finite(tree.root_size_m) || tree.root_size_m <= 0) return targets;
  const width = tree.root_size_m / 2 ** depth;
  const xyz = decodeMorton(morton, depth);
  const min = tree.root_origin_m.map((n, i) => n + xyz[i] * width) as Vec3;
  const axes = tree.rotation_axes;
  const signed = vector(axes) && axes.every(n => Number.isInteger(n) && Math.abs(n) >= 1 && Math.abs(n) <= 3)
    && new Set(axes.map(Math.abs)).size === 3;
  const matrix = Array.isArray(axes) && axes.length === 3 && axes.every(vector);
  const world_pose = vector(tree.translation_m) && (signed || matrix)
    ? {translation: tree.translation_m, axes: axes as Vec3 | [Vec3, Vec3, Vec3]} : undefined;
  return [{...targets[0], depth, morton, local_bounds_m: {min, max: min.map(n => n + width) as Vec3}, world_pose}];
}

const reasons: Record<string, string> = {
  fitted_datum_misses_boundary_cells: "拟合基准未穿过全部支撑边界格",
  insufficient_directional_span: "边界格不足以确定方向",
  selection_has_unresolved_regions: "选区仍有未决区域",
  no_observed_boundary: "未观察到边界格",
  occupancy_resolution_limit: "已达当前格宽的分辨率极限",
};

export function enrichSpatialCall<T extends {tool: string; args: unknown; result: unknown; status: string;
  visualization?: VisualizationReceipt; stages?: {name: string}[];
  progress_event_count?: number;
  after?: {branch: string; head: number; world_version: number} | null}>(call: T): T {
  if (!call.visualization || call.status !== "ok") return call;
  const receipt = decisionFrame(call.visualization);
  if (receipt !== call.visualization) call = {...call, visualization: receipt};
  const args = fields(call.args), r = fields(call.result);
  const update = (change: Partial<VisualizationReceipt>) => ({...call, visualization: {...receipt, ...change}});
  const subject = receipt.targets.find(t => typeof t.part_id === "string" &&
    t.entity_id === (r.entity_id ?? args.entity_id) && t.part_id === (r.part_id ?? args.part_id));
  const member = subject?.part_id ? {entity: subject.entity_id, part: subject.part_id} : undefined;
  if (member && call.tool === "geometry-measure-volume" && finite(r.volume_m3))
    return update({material_view: {...member, kind: "volume"}});
  if (member && call.tool === "geometry-read-cell-surface") {
    const {depth, morton} = fields(r.address);
    if (finite(depth) && Number.isInteger(depth) && depth >= 0 && depth <= 17 && finite(morton) &&
        Number.isSafeInteger(morton) && morton >= 0 && morton < 8 ** depth) {
      const patches = r.coordinate_space === "asset_local" && Array.isArray(r.patches) &&
        r.patches.every(p => p && Number.isSafeInteger(p.face_id) && p.face_id >= 0 && [0,1,2].includes(p.dimension) &&
          Array.isArray(p.vertices_m) && p.vertices_m.length >= p.dimension + 1 && p.vertices_m.every(vector))
        ? r.patches as SurfacePatch[] : undefined;
      return update({material_view: {...member, kind: "leaf", depth, morton, patches}});
    }
  }
  if (receipt.kind === "octree_observation" && Array.isArray(receipt.cells)) {
    const cells = receipt.cells.filter(cell => cell && Number.isSafeInteger(cell.depth) && cell.depth >= 0 &&
      cell.depth <= 17 && Number.isSafeInteger(cell.morton) && cell.morton >= 0 && cell.morton < 8 ** cell.depth &&
      ["mixed", "solid", "boundary", "unknown", "empty"].includes(cell.state));
    const observation = {...fields(receipt.recursion), ...r};
    const total = observation.returned_nodes, start = fields(observation.requested).depth;
    const targetDepth = observation.target_depth;
    const facts = [finite(start) && finite(targetDepth) && "请求 D" + start + " → D" + targetDepth,
      finite(observation.node_reads) && "读取 " + observation.node_reads + " 个存储节点",
      observation.complete === false && "选区仍有未查区域",
      !receipt.operation_trace && !call.progress_event_count && "逐格访问顺序未记录"];
    return update({cells, ...(finite(total) && {omitted_cells: Math.max(0, total - cells.length)}),
      result_summary: [finite(total) && "返回 " + total + " 格", "回放留存 " + cells.length + " 格"].filter(Boolean).join(" · "),
      evidence_summary: facts.filter(Boolean).join(" · ")});
  }
  if (call.tool === "geometry-measure-section" && r.metric === "triangle_mesh_plane_section") {
    const method = ({octree: "八叉树筛选切平面候选", direct: "直接检查三角面",
      axis_face_ranges: "按轴向范围筛选三角面", prismatic_profile: "按棱柱轮廓筛选候选面"})[String(r.search_method)];
    const source = ({source_triangles: "源三角面", indexed_surface_triangles: "已存索引三角面"})[String(r.geometry_basis)];
    const cause = ({open_mesh_section: "输入网格开放", open_or_branched_section: "交线开放或存在分叉",
      triangle_budget_reached: "达到三角面预算", plane_coplanar_with_surface: "切平面与表面共面",
      unknown_volume: "材料体积未判定", section_topology_unresolved: "截面拓扑未判定"})[String(r.stop_reason)];
    const geometry = receipt.evidence;
    const result = [finite(r.section_area_m2) && "截面积 " + dimension(r.section_area_m2) + " m²",
      r.complete_for_section === false && "截面未完整确定", r.area_status === "unknown" && "面积未定"];
    const basis = [method, finite(r.visited_nodes) && "访问 " + r.visited_nodes + " 个节点",
      source, finite(r.source_triangle_count) && "部件共 " + r.source_triangle_count + " 面",
      finite(r.candidate_triangle_count) && "候选 " + r.candidate_triangle_count + " 面",
      finite(r.triangles_tested) && "实际检查 " + r.triangles_tested + " 面", cause,
      geometry?.segments?.length && "回放留存 " + geometry.segments.length + " 条交线段",
      geometry?.polygons?.length && "回放留存 " + geometry.polygons.length + " 条轮廓",
      !receipt.operation_trace && !call.progress_event_count && "逐节点访问顺序未记录"];
    return update({outcome: r.complete_for_section === false ? "unresolved" : receipt.outcome,
      ...(member && vector(r.plane_point_m) && vector(r.plane_normal) && Math.hypot(...r.plane_normal) > 0 &&
        (r.coordinate_space === "asset_local" || r.coordinate_space === "world") && {material_view: {
          ...member, kind: "section", point: r.plane_point_m, normal: r.plane_normal, space: r.coordinate_space}}),
      result_summary: result.filter(Boolean).join(" · ") || receipt.result_summary,
      evidence_summary: basis.filter(Boolean).join(" · ") || receipt.evidence_summary});
  }
  const distance = sourceSurfaceDistanceSummary(r);
  const path = translationPath(r);
  if (path) {
    const facts = [path.complete ? "检查覆盖全程" : "路径检查未完成",
      path.penetration === false ? "无实体穿入" : path.penetration === true ? "发现实体穿入" : "穿入判定未决",
      path.end_support_contact === true && "终点支承接触", path.end_support_contact === false && "终点无支承接触"];
    return update({translation_path: path, targets: [path.moving, path.fixed], evidence: undefined,
      result_summary: "检查直线平移 " + dimension(Math.hypot(...path.displacement_m)) + " m · " + facts.filter(Boolean).join(" · "),
      evidence_summary: receipt.evidence_summary?.split(" · ").filter(item => !/^回放几何 .*条空间轮廓$/.test(item)).join(" · ")});
  }
  if (distance && !receipt.result_summary) return update({result_summary: distance});
  // A forked edit can carry its parent's pre-edit snapshot in an older receipt.
  const edit = fields(r.step);
  const topology = fields(edit.geometry_edit);
  if (edit.tool === call.tool && (topology.operation === "split_part" || topology.operation === "detach_surface_region")) {
    const split = topology.operation === "split_part";
    const newId = topology.new_entity_id;
    const side = topology.keep_side ?? args.keep_side;
    const kept = {positive: "保留正侧", negative: "保留负侧", both: "保留两侧"}[String(side)];
    const roots = topology.root_loop_vertex_ids;
    const oldRoot = !split && Array.isArray(roots) && roots.length >= 3 && roots.every(Number.isSafeInteger);
    const loops = topology.loop_count ?? (oldRoot ? 1 : undefined);
    const edges = topology.seam_edge_count ?? (oldRoot ? roots.length : undefined);
    const result = [split ? "平面切割" : "面区拆分", split && (kept || (newId && "保留两侧")),
      typeof newId === "string" && "分出 " + newId,
      finite(loops) && loops + " 条闭环",
      finite(edges) && edges + " 条接缝边",
      finite(topology.cap_area_m2) && "封盖面积 " + dimension(topology.cap_area_m2) + " m²"];
    const targets = [...receipt.targets];
    if (typeof newId === "string" && !targets.some(t => t.entity_id === newId)) {
      targets.push(...target({entity_id: newId, part_id: topology.part_id}, "subject"));
    }
    const count = receipt.evidence?.polygons?.length ?? 0;
    const pieceNames = split ? [["negative", "负侧"], ["positive", "正侧"]] : [["retained", "保留件"], ["detached", "拆出件"]];
    const volumes = pieceNames.flatMap(([key, label]) => {
      const volume = fields(topology[key]).stored_volume_m3;
      return finite(volume) ? [label + "成品体积 " + dimension(volume) + " m³"] : [];
    });
    const details = [
      finite(edit.version_before) && finite(edit.version_after) && "世界 v" + edit.version_before + " → v" + edit.version_after,
      topology.coordinate_space === "asset_local" && vector(topology.plane_point_m) && vector(topology.plane_normal) &&
        "局部切平面过 " + coordinates(topology.plane_point_m) + " m，法向 " + coordinates(topology.plane_normal),
      topology.interface_basis === "explicit_triangle_disk" && "沿已指定的三角面接口分离",
      topology.interface_basis === "planar_root_loop" && "沿平面根环封口",
      topology.partition_certificate === "outward_embedded_shells_with_complementary_exteriors_and_shared_disk" &&
        "已验证两件均为朝外闭壳且共用接口",
      ...volumes,
      finite(topology.visited_nodes) && topology.visited_nodes > 0 && "读取 " + topology.visited_nodes + " 个八叉树节点",
      finite(topology.candidate_triangle_count) && finite(topology.source_triangle_count) &&
        "裁切候选面 " + topology.candidate_triangle_count + " / " + topology.source_triangle_count,
      count > 0 && "图中标出 " + count + " 条已记录接缝轮廓",
      !receipt.operation_trace && !call.progress_event_count && "本次编辑的内部访问顺序未记录",
    ];
    const snapshot = call.after && edit.step === call.after.head && !call.stages?.some(s => s.name === "receipt")
      ? {branch: call.after.branch, step: call.after.head, world_version: call.after.world_version} : receipt.snapshot;
    return update({snapshot, targets,
      ...(split && member && (side === "positive" || side === "negative") && topology.coordinate_space === "asset_local" &&
        vector(topology.plane_normal) && Math.hypot(...topology.plane_normal) > 0 && finite(topology.cap_area_m2) &&
        topology.cap_area_m2 > 0 && {material_view: {...member, kind: "cut", normal: topology.plane_normal, side}}),
      result_summary: result.filter(Boolean).join(" · "),
      evidence_summary: details.filter(Boolean).join(" · ")});
  }
  if (edit.tool === call.tool && edit.step === call.after?.head && call.after &&
      !call.stages?.some(s => s.name === "receipt")) {
    const snapshot = {branch: call.after.branch, step: call.after.head, world_version: call.after.world_version};
    if (call.tool === "geometry-rotate" && vector(args.pivot_m) && finite(args.angle_deg))
      return update({snapshot, evidence: {...receipt.evidence, points: [args.pivot_m]},
        result_summary: "旋转 " + dimension(args.angle_deg) + "° · 世界枢轴 " + coordinates(args.pivot_m) + " m"});
    return update({snapshot});
  }
  if (call.tool === "capture_view" && Array.isArray(r.images)) {
    const names: Record<string, string> = {isometric: "等轴测", front: "前", back: "后", left: "左",
      right: "右", top: "俯", bottom: "仰"};
    const images = r.images.map(fields).filter(image => typeof image.view === "string");
    if (!images.length) return call;
    const views = images.map(image => {
      const camera = fields(image.camera);
      const view = String(image.view);
      const label = view === "sheet" ? "多视图拼图" : (names[view] ?? view) + "视图";
      return label + (finite(image.width) && finite(image.height) ?
        " " + image.width + " × " + image.height : "") +
        (vector(camera.center_m) ? "，取景中心 " + coordinates(camera.center_m) + " m" : "");
    });
    const target = fields(r.target);
    const subject = [target.entity_id, target.part_id].filter(v => typeof v === "string").join(" / ");
    return update({result_summary: views.join(" · "), evidence_summary: subject ? "取景对象为 " + subject : "取景范围为整个场景。"});
  }
  if (call.tool === "geometry-measure-cell-clearance") {
    const moving = fields(r.moving), fixed = fields(r.fixed);
    const sides = [args.moving ?? moving.selection, args.fixed ?? fixed.selection];
    const subjects = [...target(sides[0], "moving"), ...target(sides[1], "obstacle")];
    const subjectsText = subjects.map(t => t.part_id ?? t.entity_id).join(" 与 ");
    const interval = r.distance_interval_m;
    const [lo, hi] = Array.isArray(interval) ? interval : [];
    const bounds = finite(lo) && finite(hi) ? "距离区间 [" + dimension(lo) + ", " + dimension(hi) + "] m"
      : finite(lo) ? "距离下界约 " + dimension(lo) + " m，上界未定" : "距离未决";
    const c = fields(r.lower_candidate);
    const targets = [...candidateTarget(sides[0], "moving", moving, c.a),
      ...candidateTarget(sides[1], "obstacle", fixed, c.b)];
    const w = fields(r.upper_witness);
    const a = fields(w.a).world_point_m, b = fields(w.b).world_point_m;
    const witness = vector(a) && vector(b);
    const guide = lowerBoundGuide(targets, lo);
    const candidatePair = targets.length === 2 && targets.every(t => t.depth !== undefined);
    const address = (t: VisualizationTarget) => (t.part_id || t.entity_id) + " D" + t.depth + " / Morton " + t.morton;
    const work = finite(r.pair_tests) ? "本次检查 " + r.pair_tests.toLocaleString("zh-CN") + " 对格子。" : "";
    const explanation = finite(lo) ? "可能含材料的格子包住真实材料，两组外包范围的间距给出材料间距下界。" : "";
    const witnessDetail = witness ? "线段的两个端点分别来自两侧确认有材料的实格，端点间距给出上界。" :
      hi === null ? "本次没有取得来自两侧实格的一对材料点，上界仍待确定。" : "";
    const searchEnd = {empty_material_cover: "一侧选区的材料外覆盖为空。",
      pair_budget_reached: "本次格对检查已达到预算。", selection_budget_reached: "本次选区读取已达到预算。",
      occupancy_resolution_limit: "已达当前格宽的分辨率极限。", bounds_met: "上下界已相遇。"}[String(r.stop_reason)];
    const report = fields(r.interference);
    const separated = report.status === "separated" && finite(lo) && lo > 0 ? "两组材料已证实分离。" : "";
    return update({kind: "geometry_evidence", result_summary: bounds,
      outcome: finite(hi) && finite(lo) ? receipt.outcome : "unresolved", targets,
      evidence_summary: [(subjectsText ? "比较 " + subjectsText + " 的材料间距。" : "比较两个选区的材料间距。"),
        work, explanation, candidatePair && "下界候选格为 " + targets.map(address).join(" 和 ") + "。",
        guide && "虚线按格子的世界位置画出两格之间的最短间隔。", separated, witnessDetail, searchEnd].filter(Boolean).join(""),
      ...((witness || guide) && {evidence: {...receipt.evidence,
        ...(witness && {segments: [[a, b]] as [Vec3, Vec3][]}), ...(guide && {guide_segments: [guide]})}})});
  }
  if (call.tool === "geometry-transform-datum" && fields(r.datum).kind === "point") {
    const p = fields(r.datum).point_m;
    if (!vector(p)) return call;
    const world = r.target_entity_id === null;
    const source = typeof r.source_entity_id === "string" ? r.source_entity_id : undefined;
    const input = fields(args.datum).point_m;
    const inputSummary = vector(input) ? coordinates(input) + " m" : "";
    const destination = world ? "世界坐标" : typeof r.target_entity_id === "string"
      ? r.target_entity_id + " 局部坐标" : "目标局部坐标";
    const result = destination + " " + coordinates(p) + " m";
    const sourceFrame = source ? source + " 局部点 " : r.source_entity_id === null ? "世界点 " : "输入点 ";
    const summary = inputSummary ? sourceFrame + inputSummary + " → " + result : result;
    const note = r.evidence_basis === "declared_analytic_datums"
      ? "按快照记录的刚体位姿换算点坐标，没有读取源三角面。" : "按选定的源、目标坐标系换算输入基准点。";
    return update({kind: "geometry_evidence", result_summary: summary, evidence_summary: note,
      ...(world && {evidence: {...receipt.evidence, points: [p]}})});
  }
  if (call.tool === "geometry-fit-cell-datum" || call.tool === "geometry-measure-cell-datum-angle") {
    const angle = call.tool === "geometry-measure-cell-datum-angle";
    const unresolved = r.status === "unresolved";
    const label = angle ? "夹角" : args.kind === "plane" ? "平面拟合" : "基准拟合";
    const reason = [r.stop_reason, fields(r.left).stop_reason, fields(r.right).stop_reason]
      .map(key => reasons[String(key)]).filter(Boolean);
    const interval = r.conditional_angle_interval_deg;
    const summary = unresolved ? label + "未决" : angle && finite(r.nominal_angle_deg) ?
      "名义夹角 " + dimension(r.nominal_angle_deg) + "°" + (pair(interval) ?
        "，条件区间 [" + interval.map(dimension).join(", ") + "]°" : "") : receipt.result_summary;
    const fit = angle ? [fields(r.left), fields(r.right)] : [r];
    const candidateSummary = (d: Record<string, unknown>) => {
      const candidate = fields(d.candidate_datum);
      const kind = candidate.kind;
      const part = fields(d.selection).part_id;
      if (!["plane", "axis"].includes(String(kind)) || !finite(d.boundary_cell_count)) return "";
      const errors = [
        finite(d.direction_error_upper_deg) && "方向误差上限 " + dimension(d.direction_error_upper_deg) + "°",
        pair(d.residual_interval_m) && "候选残差 [" + d.residual_interval_m.map(dimension).join(", ") + "] m",
        finite(d.position_error_upper_m) && "锚点位置误差上限 " + dimension(d.position_error_upper_m) + " m",
        finite(d.recheck_total) && d.recheck_total > 0 && d.stop_reason === "fitted_datum_misses_boundary_cells"
          && "边界见证未全部落在拟合平面上",
      ].filter(Boolean);
      return [part, kind === "plane" ? "候选平面" : "候选轴", d.boundary_cell_count + " 个边界格", ...errors]
        .filter(Boolean).join(" · ");
    };
    const support = fit.map(candidateSummary).filter(Boolean);
    const method = fit.flatMap(d => {
      if (!fields(d.candidate_datum).kind) return [];
      const anchor = d.anchor_definition === "equal_weight_mean_of_one_witness_per_observed_boundary_cell"
        ? "以边界格中心估计点求等权平均作为锚点" : "";
      const modelText = typeof d.model_assumption === "string" ? d.model_assumption : "";
      const model = modelText.includes("witnesses share a plane") ? "假设每个已观测边界格内有目标特征点，且这些点共面" :
        modelText.includes("witnesses share a line") ? "假设每个已观测边界格内有目标特征点，且这些点共线" :
        modelText.includes("target feature witness") ? "假设每个已观测边界格内含有目标特征点" : "";
      const width = finite(d.finest_cell_size_m) ? "边界格宽至 " + dimension(d.finest_cell_size_m * 1000) + " mm" : "";
      const sign = d.orientation_sign_ambiguous === true ? "法向正负方向未区分" : "";
      return [anchor, model, width, sign, d.source_triangle_reads === 0 ? "候选基准仅由格证据推算" : ""].filter(Boolean);
    });
    const unrecordedCounterpart = angle && fields(r).omitted_fields != null && !r.right;
    const evidence = {...receipt.evidence};
    if (!angle) addFitEvidence(r, evidence);
    else addFitEvidence(fields(r.left), evidence);
    const explanation = angle && unresolved
      ? "夹角依赖两侧都能拟合的候选方向。当前回执未得到可比较的平面，不能把候选值当成测量角。"
      : !angle && unresolved
        ? "拟合只描述由边界格推得的候选基准，模型条件和误差仍有限制。"
        : angle && r.source_geometry_certified === false
          ? "候选角及范围依赖拟合基准模型，不是源曲面的认证角度。"
          : "";
    const scope = fit.some(d => d.bounds_scope === "observed_boundary_candidates_only")
      ? "平面只画在已观测边界候选范围内" : "";
    const directionGuide = fit.some(d => fields(d.candidate_datum).normal || fields(d.candidate_datum).direction)
      ? "法向或轴线只示方向，线段长度不代表测得的物理尺寸" : "";
    return update({kind: "geometry_evidence", outcome: unresolved ? "unresolved" : receipt.outcome,
      result_summary: summary, evidence_summary: [...support, ...method, ...new Set(reason), explanation,
        scope, directionGuide,
        unrecordedCounterpart && "右侧候选基准未完整保存在这条调用回执中"].filter(Boolean).join(" · ") || receipt.evidence_summary,
      evidence,
      targets: receipt.targets.length ? receipt.targets.map(item => angle ? item : {...item, role: "surface"}) : angle ?
        [...target(args.left, "moving"), ...target(args.right, "obstacle")] : target(args.selection, "surface")});
  }
  if (call.tool === "geometry-measure-cells") {
    const projection = fields(r.projection), center = projection.bounds_center_uv_interval_m;
    const summaries: string[] = [];
    if (Array.isArray(center) && center.length === 2 && center.every(pair))
      summaries.push("局部投影中心区间 " + center.map(v => "[" + v.map(dimension).join(", ") + "]").join(" × ") + " m");
    else if (center === null) summaries.push("投影中心未决");
    if (r.support_intervals_m === null) summaries.push("方向支撑未决");
    else if (Object.keys(fields(r.support_intervals_m)).length) summaries.push("已取得局部轴向支撑区间");
    if (!summaries.length) return call;
    if (receipt.result_summary) summaries.push(receipt.result_summary);
    const volume = r.volume_interval_m3;
    const walk = walkSummary(r);
    const where = finite(r.finest_cell_size_m) ? "最细格宽 " + dimension(r.finest_cell_size_m * 1000) + " mm" : "";
    const limit = center === null && r.support_intervals_m === null && pair(volume) && volume[0] === 0 ?
      "选区中没有确定为实心的格可约束两侧极值" : "";
    const history = walk && !receipt.operation_trace ? "回执仅存遍历统计，逐格顺序未记录" : "";
    return update({result_summary: summaries.join(" · "), evidence_summary:
      [walk, where, limit, history, receipt.evidence_summary].filter(Boolean).join(" · "),
      targets: receipt.targets.length ? receipt.targets : target(args.selection, "subject")});
  }
  return call;
}
