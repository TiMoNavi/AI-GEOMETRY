import { useMemo } from "react";
import type { RecordedCall } from "./RecentCallHistory";
import { taskLogic } from "./taskLogic";

export default function SelectionSources({calls, trace, id, onReceipt}: {
  calls: RecordedCall[]; trace?: string | null; id: number; onReceipt?: (id: string) => void;
}) {
  const links = useMemo(() => trace ? taskLogic(calls, trace).links.filter(
    link => link.kind === "沿用观察格" || link.kind === "入选格地址") : [], [calls, trace]);
  return <>{links.filter(link => link.to === id).map(link =>
    <p className="review-evidence" key={`${link.kind}-${link.from}-${link.evidence}`}>
      本次选区沿用了 <a className="log-link" href={`?call=${link.from}`} onClick={event => {
        if (onReceipt && !event.ctrlKey && !event.metaKey && !event.shiftKey && !event.altKey) {
          event.preventDefault();
          onReceipt(String(link.from));
        }
      }}>调用 #{link.from}</a>{link.kind === "入选格地址" ? " 入选的格" : " 观察到的格"} · {link.evidence}
    </p>)}</>;
}
