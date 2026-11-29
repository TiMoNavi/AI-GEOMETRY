"""Run or resume one standard-workflow trial in a new workbench project."""
import json
import sys
import time
from pathlib import Path

from experiments.contest.plan_task_packages import read_package, request

BASE = "http://127.0.0.1:5173"
FLOW = {
    4: "按房间自身的方向建立地板与墙的基准，清点家具。沿各墙近地面的位置寻找落地贯通开口，核实洞底有限线段。测量整件家具在地板上的投影并集，检查是否越界。对各墙分别凭正间隙排除穿墙，否则查共同内部。取投影边缘到每段洞底的最短距离，比较题定阈值；区间仍跨阈值时局部精查。每项结论引用原位几何回执。",
    8: "由门扇、把手、门洞几何确定铰轴、关闭基准和开门正向。在独立副本核对两种椅位和脚底。用高度、径向界或角段位移界先排除不可能相交的部分，再以连续扫掠覆盖门扇和把手的全角程。对未决角窗用局部截面和原面收紧，给出进入和退出两端的界，区分仅接触与正体积穿入，核对是否遗漏其他区间。引用实际回执。",
    10: "从台面、承托面和局部占据格定位各插脚和凹槽空域，截取闭合轮廓，核对不同高度。用同一水平刚体变换匹配全部接口，逐脚核对容纳与侧隙。固定平台，整件在高位转动并平移，对随后的整段下降检查穿入及首次接触，核实终点承托、插入深度和底隙。将工程中的成品交给验收并回读。报告所用的坐标基准和仍未解决的范围。",
}

def save(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

def main(n):
    dest = Path(__file__).parent / f"task{n:02d}"
    dest.mkdir(exist_ok=True)
    registry = dest / "trial.json"
    if registry.exists():
        trial = json.loads(registry.read_text(encoding="utf-8"))
    else:
        pkg, files = read_package(n)
        name = f"标准流程实测 Q{n:02d} · 去答案"
        constraints = FLOW[n] + " 只使用题面、随题 GLB 和本工程 MCP。"
        save(dest/"input.json", {"statement":pkg["statement"], "constraints":constraints, "attachments":pkg["attachments"]})
        res = request(BASE, "/api/documents", {"name":name, "task_statement":pkg["statement"],
                      "task_constraints":constraints, "task_attachments":files})
        trial = {"document_id":res["document"]["id"], "sent":False}
        save(registry, trial)
    route = "/api/documents/"+trial["document_id"]
    print(n,trial,flush=True)
    for attempt in range(2):
        while True:
            b=request(BASE,route+"/task-brief")
            if b["status"] in ("ready","failed"): break
            time.sleep(6)
        save(dest/f"brief-{attempt+1}.json",b)
        if b["status"]=="ready":break
        if attempt==0:request(BASE,route+"/task-brief",{})
    if b["status"]!="ready":
        print(n,"planning failed",b.get("error"),flush=True)
        return
    a=request(BASE,route+"/agent")
    if not trial["sent"] and not a.get("turns") and a["status"]!="running":
        request(BASE,route+"/agent",{"message":"请按本题和所给步骤实际完成求解，提交工程证据供独立验收。","expected_version":b["brief_version"]})
        trial["sent"]=True
        save(registry,trial)
    while True:
        a=request(BASE,route+"/agent")
        if a["status"]!="running":break
        time.sleep(8)
    save(dest/"agent.json",a)
    print(n,a["status"],flush=True)

if __name__=="__main__":
    main(int(sys.argv[1]))
