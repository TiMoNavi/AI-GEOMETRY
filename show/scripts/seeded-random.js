// Gives bundled Three.js helpers repeatable initialization in every render worker.
let state = 0x39ec51af;
export function sceneRandom() {
  state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
  return state / 4294967296;
}
