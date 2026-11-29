import type { VisualizationReceipt, VisualizationTarget } from "../../model/visualization";

/** Use the persisted selection for playback; a viewer can inspect any recorded candidate. */
export function decisionFrame(receipt: VisualizationReceipt, candidateId?: string): VisualizationReceipt {
  const decision = receipt.decision;
  if (decision?.kind !== "regions") return receipt;
  const byId = new Map(decision.candidates.map(candidate => [candidate.id, candidate]));
  const ids = candidateId === undefined ? decision.selected_ids : [candidateId];
  const targets: VisualizationTarget[] = [];
  for (const id of ids) {
    const target = byId.get(id)?.target;
    if (target) targets.push({...target, candidate_id: id, state: decision.selected_ids.includes(id) ? "select" : "visit"});
  }
  if (!targets.length && candidateId === undefined) return receipt;
  return {...receipt, targets};
}
