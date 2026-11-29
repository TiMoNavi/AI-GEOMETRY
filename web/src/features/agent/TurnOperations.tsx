import { useEffect, useState } from 'react';
import { documentId } from '../../api/documents';
import { callNarrative, groupJournalCalls } from '../history/callNarrative';
import type { RecordedCall } from '../history/RecentCallHistory';
import { enrichSpatialCall } from '../history/spatialReview';
import { operationTitle, useToolCatalog } from '../tools/toolCatalog';

interface RawActivity { created_at: number; content: string }

export default function TurnOperations({trace, activities, active, initialOpen, visible}: {
  trace: string; activities: RawActivity[]; active: boolean; initialOpen: boolean; visible: boolean;
}) {
  const {tools} = useToolCatalog();
  const [open, setOpen] = useState(initialOpen);
  const [calls, setCalls] = useState<RecordedCall[]>([]);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!open || !visible) return;
    const controller = new AbortController();
    let timer: number | undefined;
    async function read() {
      try {
        const collected: RecordedCall[] = [];
        let after: number | null = null;
        do {
          const query = new URLSearchParams({trace_id: trace, limit: '100', order: 'asc'});
          if (after !== null) query.set('after', String(after));
          const response = await fetch('/api/documents/' + encodeURIComponent(documentId) + '/calls?' + query,
            {signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]), cache: 'no-store'});
          if (!response.ok) throw Error('读取调用回执失败（HTTP ' + response.status + '）');
          const page: {calls: RecordedCall[]; next_after: number | null} = await response.json();
          collected.push(...page.calls.map(enrichSpatialCall));
          after = page.next_after;
        } while (after !== null);
        if (!controller.signal.aborted) { setCalls(collected); setError(''); }
      } catch (reason) {
        if (!controller.signal.aborted) setError(String(reason));
      } finally {
        if (active && !controller.signal.aborted) timer = window.setTimeout(read, 1500);
      }
    }
    void read();
    return () => { controller.abort(); window.clearTimeout(timer); };
  }, [trace, open, visible, active]);

  const failures = activities.filter(event => /^失败[：:]/.test(event.content));
  return <details className="agent-operations" open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>解题过程{calls.length > 0 && ' · ' + calls.length + ' 次调用'}
      {failures.length > 0 && <strong> · {failures.length} 条失败活动</strong>}</summary>
    {open && <>
      {error && <p role="status">{error}</p>}
      {active && calls.length === 0 && <p>{activities.at(-1)?.content}</p>}
      <ol className="agent-operation-list">{groupJournalCalls(calls).map(group => {
        const call = group[0];
        const title = operationTitle(tools, call.tool, call.title);
        const entry = callNarrative(call, title);
        return <li key={call.id} data-operation-id={call.id} data-status={call.status}>
          <p>{entry.action}</p>
          {entry.conclusion && <p className="agent-operation-result">{entry.conclusion}</p>}
          {entry.evidence && <small>{entry.evidence}</small>}
          {entry.context && <small>{entry.context}</small>}
          <div className="agent-operation-refs">{entry.action !== title && <span>{title}</span>}
            {call.status === 'running' && <span>进行中</span>}
            {group.map(item => <a key={item.id} href={'?call=' + item.id}>#{item.id}</a>)}
          </div>
        </li>;
      })}</ol>
      {failures.length > 0 && <ul className="agent-activity-failures">{failures.map((item, index) =>
        <li key={index}>{item.content}</li>)}</ul>}
      <details className="agent-activity-raw"><summary>原始活动（{activities.length}）</summary>
        <ol>{activities.map((item, index) => <li key={index}>
          <time>{new Date(item.created_at * 1000).toLocaleTimeString('zh-CN', {hour12: false})}</time> {item.content}
        </li>)}</ol>
      </details>
    </>}
  </details>;
}
