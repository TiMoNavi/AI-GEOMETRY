/**
 * 模型 C 圆窗房间的净宽参数。用于本工程 RoomC 圆窗装配（main 第 481 步以后）。
 * 在已绑定工程的 MCP 客户端中调用
 *   await setRoomWidth(5.4, request => client.callTool({name: "call_tool", arguments: request}))
 * callTool 参数形如 {name, arguments}，返回标准 MCP content 或解包后的 AnGrid 回执。
 * 单位为米。保留原 4.8 m 地板，调宽范围从 4.8 m 起，参数以毫米输入。
 * RoomC 是成品装配。SquareWindowReference 保存方窗原件，RoomC_Stock 保存旧规格补板。
 * leftM、rightM 是圆窗装配中心到两侧构造基准的距离。cellVerification 给出两墙内面的体素区间及居中判定。
 */
export async function setRoomWidth(widthM, callTool) {
  const mm = Math.round(widthM * 1000)
  if (!Number.isFinite(widthM) || widthM < 4.8 || Math.abs(mm - widthM * 1000) > 1e-7) {
    throw new RangeError("净宽须至少 4.800 m，精度为整毫米")
  }
  const width = mm / 1000
  const roomOriginX = 4.6  // 题设房间坐标系的世界原点 X，按 +X 调整净宽
  const toleranceM = 0.001
  const room = "RoomC", stock = "RoomC_Stock", target = mm === 6000 ? "Extensions_W6000" : "Extensions_mm_" + mm
  const zero = [0, 0, 0]
  const trace = "room06-C-param-" + globalThis.crypto.randomUUID()
  let editNumber = 0
  function toolUnavailable(error, name) {
    return error.code === "unknown_tool" ||
      error.message.includes("Unknown editor operation in the connected catalog: " + name) ||
      error.message.includes(name + " is unavailable in the voxel tool profile")
  }
  async function invoke(name, args, message) {
    const request = {name, arguments: {...args, trace_id: trace, source_message: message}}
    let raw
    try {
      raw = await callTool(request)
    } catch (error) {
      if (!args.call_id) throw error
      // An interrupted write may already be committed. Retry the identical envelope once.
      raw = await callTool(request)
    }
    const text = raw.content?.find(block => block.type === "text")?.text
    if (raw.isError && !raw.structuredContent) throw new Error(text || "MCP 调用失败")
    const response = raw.structuredContent ?? (text === undefined ? raw : JSON.parse(text))
    if (response.status !== "ok") {
      const error = new Error(response.error || "工作台调用失败")
      error.code = response.error_code
      throw error
    }
    return response
  }
  let state = (await invoke("history_read", {limit: 0}, "确认调宽起点的工程状态。")).state
  async function read(name, args, message) {
    const reply = await invoke(name, {branch: state.branch, step: state.head, ...args}, message)
    if (reply.state.session_id !== state.session_id || reply.state.revision !== state.revision) {
      throw new Error("工程在调宽期间已有其他写入，请从当前状态重新运行")
    }
    return reply.result
  }
  async function edit(name, args, message, assetOnly = false) {
    const request = {
      ...args, session_id: state.session_id, request_branch: state.branch, expected_revision: state.revision,
      call_id: trace + "-" + ++editNumber
    }
    if (!assetOnly) request.base_version = state.world_version
    const response = await invoke(name, request, message)
    state = response.state
    return response.result
  }
  const children = async id => (await read("geometry-list-children", id ? {entity_id: id} : {},
    "核对调宽所需的装配及其当前位姿。")).children
  const roots = await children()
  if (!roots.some(row => row.id === room)) throw new Error("当前快照缺少 RoomC 圆窗房间")
  const inside = await children(room)
  const core = inside.find(row => row.id === "RoundWindowCore")
  const right = inside.find(row => row.id === "RightWallPicture")
  if (!core || !right) throw new Error("当前快照缺少圆窗后墙或右墙装配")
  if (!roots.some(row => row.id === stock)) {
    await edit("geometry-create-assembly", {entity_id: stock, translation_m: [0, 16, 0]}, "建立房间以外的旧规格补板架。")
  }
  const stored = await children(stock)
  async function reparent(id, parent, keepWorld) {
    await edit("geometry-reparent-entity", {entity_id: id, parent_id: parent, keep_world: keepWorld},
      "将 " + id + " 归入 " + parent + "。")
  }
  for (const old of inside.filter(row => row.id.startsWith("Extensions_") && row.id !== target)) {
    await reparent(old.id, stock, false)
  }
  if (width > 4.8) {
    if (stored.some(row => row.id === target)) {
      await reparent(target, room, false)
    } else if (!inside.some(row => row.id === target)) {
      await edit("geometry-create-assembly", {entity_id: target, parent_id: room, translation_m: zero},
        "建立当前净宽对应的地板和后墙补板组。")
    }
    const present = await children(target)
    const extra = (mm - 4800) / 1000
    const panels = [
      ["Floor", [extra, 4, 0.12], [9.4, -2, -0.12], "FloorExt"],
      ["West", [extra / 2, 0.2, 3], [4.4, 2, 0], "BackWest"],
      ["East", [extra / 2, 0.2, 3], [9.6 + extra / 2, 2, 0], "BackEast"]
    ]
    const placements = []
    for (const [suffix, size, position, originalName] of panels) {
      const id = mm === 6000 ? originalName : target + "_" + suffix
      if (present.some(row => row.id === id)) continue
      if (roots.some(row => row.id === id)) {
        await reparent(id, target, true)
        continue
      }
      const [width_m, depth_m, thickness_m] = size
      const asset = await edit("geometry-create-plate", {width_m, depth_m, thickness_m, voxel_size_m: 0.02},
        "按当前净宽生成 " + id + " 定尺补板。", true)
      placements.push({entity_id: id, asset_ref: asset.asset_ref, parent_id: target, translation_m: position})
    }
    if (placements.length) {
      const batch = "model-instantiate-geometry-assets"
      try {
        await edit(batch, {pose_space: "world", instances: placements}, "按房间边界批量放置地板和后墙补板。")
      } catch (error) {
        if (!toolUnavailable(error, batch)) throw error
        // Earlier workbenches expose single-asset placement and reparenting.
        for (const {parent_id, ...instance} of placements) {
          await edit("instantiate_geometry_asset", instance, "按房间边界就位 " + instance.entity_id + "。")
          await reparent(instance.entity_id, parent_id, true)
        }
      }
    }
  }
  async function setX(row, x) {
    const dx = x - row.world_translation_m[0]
    if (Math.abs(dx) > 1e-9) {
      await edit("translate", {ids: [row.id], unit: "m", delta: [dx, 0, 0]},
        "由净宽参数更新 " + row.id + " 的左右位置。")
    }
  }
  await setX(right, roomOriginX + width)
  await setX(core, roomOriginX + width / 2)
  const placed = await children(room)
  const centerX = placed.find(row => row.id === core.id).world_translation_m[0]
  const placedRightX = placed.find(row => row.id === right.id).world_translation_m[0]
  const leftM = centerX - roomOriginX
  const rightM = placedRightX - centerX
  if (Math.max(Math.abs(leftM - width / 2), Math.abs(rightM - width / 2)) > toleranceM) {
    throw new Error("圆窗装配中心未通过构造基准的 1 mm 复核")
  }
  const result = {
    branch: state.branch, step: state.head, widthM: width, leftM, rightM,
    designBasis: "房间原点、圆窗装配中心和右墙装配原点的世界 X 坐标",
    designX: {leftM: roomOriginX, centerM: centerX, rightM: placedRightX}
  }
  const anchor = "geometry-locate-cell-anchor"
  async function innerFace(wall, side) {
    const selection = {entity_id: wall, part_id: wall}
    const axes = {x: {selection, side}, y: {selection, side: "center"}, z: {selection, side: "center"}}
    const measured = await read(anchor, {axes, tolerance_m: toleranceM, max_nodes: 8192},
      "读取 " + wall + " 朝房间内部一面的体素 X 支撑区间。")
    return {entity: wall, side, xIntervalM: measured.axis_intervals_m.x, status: measured.status,
      finestCellM: measured.inputs[0].finest_cell_size_m, traversal: measured.inputs[0].traversal}
  }
  const cells = {basis: "两面墙的体素 X 支撑区间与圆窗装配中心的世界 X 坐标", toleranceM,
    betweenWalls: "unresolved", centering: "unresolved"}
  try {
    cells.left = await innerFace("C002", "max")
    cells.right = await innerFace("C004", "min")
  } catch (error) {
    if (!toolUnavailable(error, anchor)) throw error
    return {...result, cellVerification: {...cells, status: "unavailable"}}
  }
  if (![cells.left, cells.right].every(face => face.xIntervalM &&
      ["within_tolerance", "outside_tolerance"].includes(face.status))) {
    return {...result, cellVerification: {...cells, status: "unresolved_wall_support"}}
  }
  const [lMin, lMax] = cells.left.xIntervalM
  const [rMin, rMax] = cells.right.xIntervalM
  // Enclose the rounding of the subtraction and midpoint as well as both cell intervals.
  const pad = 4 * Number.EPSILON * Math.max(1, ...[centerX, lMin, lMax, rMin, rMax].map(Math.abs))
  cells.leftDistanceIntervalM = [centerX - lMax - pad, centerX - lMin + pad]
  cells.rightDistanceIntervalM = [rMin - centerX - pad, rMax - centerX + pad]
  if (cells.leftDistanceIntervalM[0] >= 0 && cells.rightDistanceIntervalM[0] >= 0) {
    cells.betweenWalls = "inside"
  } else if (cells.leftDistanceIntervalM[1] < 0 || cells.rightDistanceIntervalM[1] < 0) {
    cells.betweenWalls = "outside"
  }
  const lo = centerX - (lMax + rMax) / 2 - pad
  const hi = centerX - (lMin + rMin) / 2 + pad
  cells.centerOffsetIntervalM = [lo, hi]
  if (lo >= -toleranceM && hi <= toleranceM) {
    cells.centering = "within_tolerance"
  } else if (hi < -toleranceM || lo > toleranceM) {
    cells.centering = "outside_tolerance"
  }
  return {...result, cellVerification: {...cells, status: "bounded"}}
}
