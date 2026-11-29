/**
 * 赛题 06。长度单位为米，使用本工程已有的不可变资产。
 * 在连接本工程的 MCP 客户端调用
 *   await setRoomWidth(5.4, request => client.callTool({name:"call_tool", arguments:request}))
 * callAnGrid 接收 {name, arguments}，返回标准 MCP 响应。
 * 可从空快照生成，也可从本题的圆窗状态继续调宽。返回 activeIds 可直接用于 GLB 导出。
 */
const originalParts = [
  {
    "asset_ref": "sha256:19b296370052433a7617f0932ee2837b4cf5b47f1d9745def9d9321eedb6c019",
    "entity_id": "C002",
    "translation_m": [
      4.400000095367432,
      -2,
      0
    ]
  },
  {
    "asset_ref": "sha256:f2666c933caf861b26e3c65b058651373bbe551a4080c6523b29e96400e55dc4",
    "entity_id": "C004",
    "translation_m": [
      9.399999618530273,
      -2,
      0
    ]
  },
  {
    "asset_ref": "sha256:567f82c3e5c132e70d227f9be72858b62a05c75b87a626650db87d81b6b654ea",
    "entity_id": "C005",
    "translation_m": [
      4.369999885559082,
      -1.5499999523162842,
      0
    ]
  },
  {
    "asset_ref": "sha256:a61ebc83acfd545095d8c45c4b932f35554b54ead77fa26edd1d016cfcad5ffb",
    "entity_id": "C006",
    "translation_m": [
      4.369999885559082,
      -0.6000000238418579,
      0
    ]
  },
  {
    "asset_ref": "sha256:f39caa4e1090b9f944fe92217707bdc0cd2cad054fc93c9728a4456a02a9ea13",
    "entity_id": "C007",
    "translation_m": [
      4.369999885559082,
      -1.5,
      2.049999713897705
    ]
  },
  {
    "asset_ref": "sha256:92e6c37eaab36b536f0ea03de342bf90c4c597ce4870f5493a68352e58de5f09",
    "entity_id": "C011",
    "translation_m": [
      4.626547336578369,
      -1.508126139640808,
      0.009999990463256836
    ]
  },
  {
    "asset_ref": "sha256:02b28fb76a3e8351940425c7014ead584ab821781c928a6373ab6643baff9ec8",
    "entity_id": "C012",
    "translation_m": [
      5.326070785522461,
      -1.2360084056854248,
      0.9649999737739563
    ]
  },
  {
    "asset_ref": "sha256:643655641ffcf0163299b97e1424b1f4543dfe600b7fb5efb71fc747e19fb4ae",
    "entity_id": "C030",
    "translation_m": [
      9.320000648498535,
      -0.4800001382827759,
      1.2000000476837158
    ]
  },
  {
    "asset_ref": "sha256:2a6f750d6081c743f4fd63966fe047e1b0d971ce4f6e5612cf04de8e132a03aa",
    "entity_id": "C031",
    "translation_m": [
      9.359999656677246,
      -0.4000001549720764,
      1.2799999713897705
    ]
  },
  {
    "asset_ref": "sha256:169d775bc774a4e37342719a339ab386f663723183d3621cbee0e64f3dd958d8",
    "entity_id": "C040",
    "translation_m": [
      5.069999694824219,
      -0.6299999952316284,
      0
    ]
  }
];
const assets = {
  "wallBand": "sha256:9f1fcf01c7048fd1bbac07698e21a2c34c5cb69db4f13e50e574599f6a74083f",
  "ringSample": "sha256:78cf1653cd0c134563e2e12fbfa99c06f1a27c7553a7b6c5458effa23a139fa3",
  "glassBand": "sha256:a17c91baf194fd41ec387bc899e3ed27e928c780d4087321ffd22d8658d98e7d",
  "coreBottom": "sha256:6b0432bda1f89173f2f3eea99ffe73bcf3b86b7f95273510d70ce9d8f9b16d74",
  "coreTop": "sha256:a13ed6a5b5d33bc6577450572e02e6f7f7061618b052c68b5d6f51ae00f10079"
};

function layout(width, assets) {
  const center = 4.6 + width / 2;
  const count = 96;
  const apothem = Math.sqrt(1.9599995160102706 / (count * Math.tan(Math.PI / count)));
  const glass = apothem - 0.06;
  const tangent = Math.tan(Math.PI / count);
  const rows = [];
  function strip(name, type, index, start, end, y) {
    const angle = index * 2 * Math.PI / count;
    const halfChord = end * tangent;
    rows.push({
      entity_id: name + "_" + String(index).padStart(3, "0"),
      asset_ref: assets[type],
      translation_m: [center + start * Math.cos(angle) - halfChord * Math.sin(angle),
                      y, 1.6 - start * Math.sin(angle) - halfChord * Math.cos(angle)],
      rotation: {axis: "y", angle_deg: index * 360 / count}
    });
  }
  for (let i = 0; i < count; i++) {
    strip("Reveal", "wallBand", i, apothem, 1.3, 2.0);
    strip("Frame", "ringSample", i, glass, apothem, 1.98);
    if (i < count / 2) strip("Pane", "glassBand", i, -glass, glass, 2.09);
  }
  for (const [id,key,x,z] of [["Sill","coreBottom",-0.9,0],["Head","coreTop",-0.9,2.5]]) {
    rows.push({entity_id:id, asset_ref:assets[key], translation_m:[center+x,2,z]});
  }
  return rows;
}

export async function setRoomWidth(width, callAnGrid) {
  if (!Number.isFinite(width) || width < 2.2) throw new RangeError("现有半宽 1.300 m 的洞壁组件要求净宽至少为 2.200 m。");
  let state;
  async function run(name, args, message, kind = "read") {
    const input = {...args, source_message:message};
    if (kind !== "read") {
      input.expected_revision = state.revision;
      input.request_branch = state.branch;
      input.session_id = state.session_id;
    }
    if (kind === "world") input.base_version = state.world_version;
    const output = await callAnGrid({name, arguments:input});
    const receipt = output.structuredContent ?? JSON.parse(output.content.find(x=>x.type==="text").text);
    if (receipt.status !== "ok") throw new Error(JSON.stringify(receipt));
    state = receipt.state;
    return receipt.result;
  }
  const initial = await run("state_read", {}, "读取房间当前部件位姿以应用净宽参数。");
  const entities = new Map(initial.world.entities.map(e=>[e.id,e]));
  const target = layout(width, assets);
  for (const part of originalParts) {
    const shift = ["C004","C030","C031"].includes(part.entity_id) ? width - 4.8 : 0;
    const [x,y,z] = part.translation_m;
    target.push({...part, translation_m:[x + shift,y,z]});
  }
  const suffix = String(width).replace(".", "_");
  const side = (width + 0.4 - 1.8) / 2;
  async function plate(key, size, pitch) {
    const result = await run("geometry-create-plate", {
      width_m:size[0], depth_m:size[1], thickness_m:size[2], voxel_size_m:pitch
    }, "按净宽参数生成" + key + "。", "asset");
    return result.asset_ref;
  }
  const floor = await plate("全幅地板", [width,4,0.12], 0.1);
  const wall = await plate("后墙侧板", [side,0.2,3], 0.1);
  function add(id, ref, x, y, z) {
    target.push({entity_id:id + suffix, asset_ref:ref, translation_m:[x,y,z]});
  }
  add("FloorW", floor, 4.6,-2,-0.12);
  add("WallLW", wall, 4.4,2,0);
  add("WallRW", wall, 4.6+width/2+0.9,2,0);
  const activeIds = target.map(e=>e.entity_id);
  const wanted = new Set(activeIds);
  const belongsToRoom = /^(C001|C003|C020|C021|BackL|BackR|CoreL|CoreR|FloorR|(?:FloorW|WallLW|WallRW)[0-9_e.+-]+)$/;
  const moves = new Map();
  const placements = [];
  function schedule(id, delta) {
    const key = delta.map(x=>Number(x.toFixed(10))).join(",");
    if (Math.max(...delta.map(Math.abs)) < 1e-8) return;
    if (!moves.has(key)) moves.set(key,{ids:[],delta});
    moves.get(key).ids.push(id);
  }
  for (const row of target) {
    const current = entities.get(row.entity_id);
    if (!current) placements.push(row);
    else {
      if (current.geometry_ref !== row.asset_ref) throw new Error("同名部件的资产不一致 " + row.entity_id);
      schedule(row.entity_id,row.translation_m.map((x,i)=>x-current.translation_m[i]));
    }
  }
  for (const e of entities.values()) {
    if (!wanted.has(e.id) && belongsToRoom.test(e.id) && e.translation_m[0] > 0 && e.translation_m[1] < 30)
      schedule(e.id,[0,50,0]);
  }
  for (const {ids,delta} of moves.values())
    await run("translate",{ids,unit:"m",delta},"按净宽参数定位房间部件或移存已替换的板件。","world");
  for (let i=0; i<placements.length; i+=256)
    await run("model-instantiate-geometry-assets",{pose_space:"world",instances:placements.slice(i,i+256)},
              "按 " + width + " m 净宽安装地板、后墙和同心窗组件。","world");
  return {state, activeIds};
}
