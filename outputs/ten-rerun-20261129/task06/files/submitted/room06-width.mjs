// 第06题。在交付的圆窗快照上运行，长度单位为米。
// MCP 客户端示例：await setRoomWidth(5.4, request => client.callTool({name: 'call_tool', arguments: request}));
export async function setRoomWidth(widthM, callTool) {
  // callTool is the bound AnGrid call_tool method, accepting { name, arguments }.
  const trace = "room06-20261129";
  const evidence = [];
  async function invoke(name, args, message) {
    const raw = await callTool({name, arguments: {...args, trace_id: trace, source_message: message}});
    const receipt = raw.structuredContent ?? JSON.parse(raw.content[0].text);
    if (receipt.status !== "ok") throw new Error(name + " · " + (receipt.error ?? "工具未完成"));
    evidence.push(receipt.execution_id);
    return receipt;
  }
  let state = (await invoke("history_read", {limit: 0}, "读取调宽前的工程快照")).state;
  const origin = () => ({branch: state.branch, step: state.head});
  async function write(name, args, message) {
    const receipt = await invoke(name, {...args, session_id: state.session_id, request_branch: state.branch,
      expected_revision: state.revision, base_version: state.world_version,
      call_id: "room06-width-" + widthM + "-" + state.revision}, message);
    state = receipt.state;
  }
  async function support(entity_id, part_id, side) {
    const axis = {selection: {entity_id, part_id}, side, basis: "indexed_surface"};
    const result = (await invoke("geometry-locate-cell-anchor", {...origin(),
      axes: {x: axis, y: axis, z: axis}, tolerance_m: 0.001}, "实测" + part_id + "的世界支撑坐标")).result;
    if (result.status !== "within_tolerance") throw new Error("支撑坐标精度不足");
    return result.point_world_m[0];
  }
  const apothem = 0.7897860107418311;
  if (!Number.isFinite(widthM) || widthM <= 2 * apothem) throw new RangeError("净宽需容纳圆窗");
  const left = await support("C-fixed-left", "C002", "max");
  const right = left + widthM;
  const center = left + widthM / 2;
  const group = (await invoke("geometry-transform-datum", {...origin(), source_entity_id: "C-window-width",
    datum: {kind: "point", point_m: [0, 0, 0]}}, "测量圆窗装配原点")).result.datum.point_m;
  const hole = (await invoke("geometry-measure-section", {...origin(), entity_id: "C003", part_id: "C003",
    plane_point_m: [0, 2.1, 0], plane_normal: [0, 1, 0]}, "核实后墙洞壁原始宽度和当前方位")).result;
  if (!hole.complete_for_section || hole.contours.length !== 2) throw new Error("后墙截面未核实");
  async function patch(entity_id, part_id, seed_face_id, targetX, normalX) {
    const spec = {entity_id, part_id, seed_face_id, plane_tolerance_m: 0.000002};
    const p = (await invoke("geometry-inspect-planar-patch", {...origin(), ...spec}, "核验待调宽端面的坐标与方向")).result;
    if (Math.abs(p.normal[0] - normalX) > 1e-7) throw new Error("端面法向与原工程不同");
    const offset = (targetX - p.translation_m[0] - p.plane_point_m[0]) / normalX;
    if (Math.abs(offset) > 0.000002) await write("geometry-offset-planar-patch",
      {...spec, asset_ref: p.asset_ref, offset_m: offset}, "按净宽参数调整" + part_id + "端面或洞壁");
  }
  // Absolute targets allow a retry to finish a partially applied width change.
  const rightInner = await support("C-wall-right", "C004", "min");
  const rightOuter = await support("C-wall-right", "C004", "max");
  const artBack = await support("C-art", "C030", "max");
  if (Math.abs(rightInner - artBack) > 0.001) throw new Error("画框与右墙的原始贴合关系待核对");
  await patch("C-floor", "C001", 10, right, 1);
  // Expand the room before moving its opening, shrink it afterwards.
  const backX = await support("C003", "C003", "max");
  const backTarget = right + rightOuter - rightInner;
  if (backTarget > backX) await patch("C003", "C003", 23, backTarget, 1);
  const leftJamb = () => patch("C003", "C003", 29, center - apothem, 1);
  const rightJamb = () => patch("C003", "C003", 30, center + apothem, -1);
  const currentHole = hole.contours.find(loop => loop.nesting_depth === 1);
  if (!currentHole) throw new Error("缺少内轮廓");
  const holeX = currentHole.points_m.map(point => point[0]);
  if (center > (Math.min(...holeX) + Math.max(...holeX)) / 2) {
    await rightJamb();
    await leftJamb();
  } else {
    await leftJamb();
    await rightJamb();
  }
  if (backTarget <= backX) await patch("C003", "C003", 23, backTarget, 1);
  if (Math.abs(right - rightInner) > 0.000002) await write("translate",
    {ids: ["C-wall-right", "C-art"], unit: "m", delta: [right - rightInner, 0, 0]}, "依净宽整体移动右墙与画件");
  if (Math.abs(center - group[0]) > 0.000002) await write("translate",
    {ids: ["C-window-width"], unit: "m", delta: [center - group[0], 0, 0]}, "将后墙切角、圆框及圆玻璃同步移至净宽中点");
  const actualRight = await support("C-wall-right", "C004", "min");
  const finalHole = (await invoke("geometry-measure-section", {...origin(), entity_id: "C003", part_id: "C003",
    plane_point_m: [0, 2.1, 0], plane_normal: [0, 1, 0]}, "复测调宽后的宿主洞口水平中点")).result;
  const rim = finalHole.contours.find(loop => loop.nesting_depth === 1);
  if (!finalHole.complete_for_section || !rim) throw new Error("最终宿主截面未闭合");
  const ends = rim.points_m.map(p => p[0]);
  const actualCenter = (Math.min(...ends) + Math.max(...ends)) / 2;
  const actualGroup = (await invoke("geometry-transform-datum", {...origin(), source_entity_id: "C-window-width",
    datum: {kind: "point", point_m: [0, 0, 0]}}, "复测圆窗装配实际中心")).result.datum.point_m[0];
  if (Math.max(Math.abs(actualRight - right), Math.abs(actualCenter - center), Math.abs(actualGroup - center)) > 0.001)
    throw new Error("调宽或居中超出1毫米");
  return {state, widthM: actualRight - left, leftDistanceM: actualCenter - left, rightDistanceM: actualRight - actualCenter, evidence};
}
