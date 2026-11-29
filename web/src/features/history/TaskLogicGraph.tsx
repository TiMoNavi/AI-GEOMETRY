import { useEffect, useMemo, useRef, useState } from "react";
import { ArrowRight, ChevronLeft, ChevronRight, GitFork, X } from "lucide-react";
import type { RecordedCall } from "./RecentCallHistory";
import { operationTitle, useToolCatalog } from "../tools/toolCatalog";
import { taskLogic, type LogicLink } from "./taskLogic";
import "./taskLogic.css";

interface Props {
  calls: RecordedCall[];
  trace?: string | null;
  activeId?: number;
  onReceipt: (id: string) => void;
}

function Connections({links, otherEnd, byId, select}: {
  links: LogicLink[]; otherEnd: "from" | "to"; byId: Map<number, RecordedCall>; select: (id: number) => void;
}) {
  const {tools} = useToolCatalog();
  const [page, setPage] = useState(0);
  const groups = new Map<number, LogicLink[]>();
  for (const edge of links) {
    const id = edge[otherEnd];
    const group = groups.get(id);
    if (group) group.push(edge);
    else groups.set(id, [edge]);
  }
  const entries = [...groups.entries()].sort(([a], [b]) => a - b), pages = Math.ceil(entries.length / 3);
  const current = Math.min(page, Math.max(0, pages - 1));
  return <section className="task-logic-side" aria-label={otherEnd === "from" ? "输入来自" : "后续使用"}>
    <h3>{otherEnd === "from" ? "输入来自" : "后续使用"} <small>{entries.length}</small></h3>
    {!entries.length && <p>无已记录连线</p>}
    {entries.slice(current * 3, current * 3 + 3).map(([id, edges]) => {
      const call = byId.get(id)!;
      return <button className="task-logic-node" type="button" key={id} onClick={() => select(id)}
        title={edges.map(edge => edge.evidence).join("\n")}>
        <small>#{id} · {[...new Set(edges.map(edge => edge.kind))].join("、")}</small>
        <strong>{call.source_message || operationTitle(tools, call.tool, call.title)}</strong>
        {call.source_message && <span>{operationTitle(tools, call.tool, call.title)}</span>}
      </button>;
    })}
    {pages > 1 && <nav aria-label="关联调用分页">
      <button type="button" aria-label="上一页关联调用" disabled={!current} onClick={() => setPage(current - 1)}><ChevronLeft size={14}/></button>
      <small>{current + 1} / {pages}</small>
      <button type="button" aria-label="下一页关联调用" disabled={current + 1 === pages} onClick={() => setPage(current + 1)}><ChevronRight size={14}/></button>
    </nav>}
  </section>;
}

function LogicDialog({calls, trace, activeId, onReceipt, onClose}: Props & {trace: string; onClose: () => void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const {tools} = useToolCatalog();
  const {nodes, links} = useMemo(() => taskLogic(calls, trace), [calls, trace]);
  const byId = useMemo(() => new Map(nodes.map(call => [call.id, call])), [nodes]);
  const [id, select] = useState(() => {
    if (activeId && byId.has(activeId)) return activeId;
    const producers = new Set(links.map(link => link.from));
    return links.find(link => producers.has(link.to))?.to ?? links[0]?.to ?? nodes[0]?.id;
  });
  const selected = byId.get(id);
  const incoming = links.filter(link => link.to === id), outgoing = links.filter(link => link.from === id);
  const index = nodes.findIndex(call => call.id === id);
  useEffect(() => {
    const element = dialog.current!;
    element.showModal();
    return () => element.close();
  }, []);
  function close() {
    dialog.current?.close();
    onClose();
  }
  return <dialog ref={dialog} className="task-logic-dialog" aria-labelledby="task-logic-title"
    onCancel={event => {event.preventDefault(); close();}}>
    <header><div><GitFork size={19}/><h2 id="task-logic-title">任务逻辑图</h2></div>
      <button type="button" aria-label="关闭任务逻辑图" onClick={close}><X size={18}/></button>
    </header>
    <p>本轮 {nodes.length} 次调用，{links.length} 条连线。选择调用可查看它引用的资产、分量、格地址或快照，以及与后续调用匹配的观察建议。</p>
    {selected && <>
      <div className="task-logic-selector"><label>定位调用 <select value={id} onChange={event => select(Number(event.target.value))}>
        {nodes.map(call => <option key={call.id} value={call.id}>#{call.id} · {operationTitle(tools, call.tool, call.title)}</option>)}
      </select></label>
        <button type="button" aria-label="按时间查看上一次调用" disabled={!index} onClick={() => select(nodes[index - 1].id)}><ChevronLeft size={16}/></button>
        <button type="button" aria-label="按时间查看下一次调用" disabled={index + 1 >= nodes.length} onClick={() => select(nodes[index + 1].id)}><ChevronRight size={16}/></button>
      </div>
      <div className="task-logic-flow">
        <Connections key={"in" + id} links={incoming} otherEnd="from" byId={byId} select={select}/>
        <div className="task-logic-connector">{incoming.length > 0 && <ArrowRight size={19}/>}</div>
        <section className="task-logic-center"><h3>当前调用</h3>
          <div className="task-logic-node"><small>#{id} · {selected.status === "ok" ? "已完成" : selected.status === "failed" ? "调用失败" : "运行中"}</small>
            <strong>{selected.source_message || operationTitle(tools, selected.tool, selected.title)}</strong>
            {selected.source_message && <span>{operationTitle(tools, selected.tool, selected.title)}</span>}
            <button type="button" onClick={() => {close(); onReceipt(String(id));}}>查看调用回执</button>
          </div>
        </section>
        <div className="task-logic-connector">{outgoing.length > 0 && <ArrowRight size={19}/>}</div>
        <Connections key={"out" + id} links={outgoing} otherEnd="to" byId={byId} select={select}/>
      </div>
    </>}
  </dialog>;
}

export default function TaskLogicGraph(props: Props) {
  // Keep the dialog on the trace where it was opened while a background replay advances.
  const [focus, setFocus] = useState<{trace: string; activeId?: number}>();
  return <>
    <button type="button" className="view-mode" disabled={!props.trace} aria-haspopup="dialog"
      onClick={() => props.trace && setFocus({trace: props.trace, activeId: props.activeId})}>
      <GitFork size={15}/>任务逻辑图
    </button>
    {focus && <LogicDialog {...props} {...focus} onClose={() => setFocus(undefined)}/>}
  </>;
}
