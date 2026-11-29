import { useLayoutEffect, useRef, useState } from "react";
import type { TranslationPath } from "../../model/visualization";

export function useTranslationPlayback(path: TranslationPath | undefined, ready: boolean,
  sequencePlaying: boolean | undefined, flash: boolean, setSequencePlaying?: (play: boolean) => void) {
  const [t, setT] = useState(0);
  const position = useRef(0);
  const [playing, setPlaying] = useState(true);
  const active = sequencePlaying ?? playing;
  function seek(value: number) {
    position.current = value;
    setT(value);
  }
  useLayoutEffect(() => {
    seek(0);
    setPlaying(true);
  }, [path]);
  useLayoutEffect(() => {
    if (!path || !ready || !active || position.current >= 1) return;
    let handle = 0;
    let previous = performance.now();
    const duration = flash ? 230 : 2200;
    const stops = [...new Set(path.witnesses.map(w => w.t))].sort((a, b) => a - b);
    function tick(now: number) {
      const next = Math.min(1, position.current + (now - previous) / duration);
      // Present each actual witness at its exact parameter, even on a slow frame.
      const landing = stops.find(stop => position.current < stop && stop <= next) ?? next;
      previous = now;
      seek(landing);
      if (landing < 1) handle = requestAnimationFrame(tick);
      else setPlaying(false);
    }
    handle = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(handle);
  }, [path, ready, active, flash]);
  return {t, playing: active && t < 1, inspect(value: number) {
    setSequencePlaying?.(false);
    setPlaying(false);
    seek(value);
  }, toggle() {
    const resume = position.current >= 1 || !active;
    if (position.current >= 1) seek(0);
    setSequencePlaying?.(resume);
    setPlaying(resume);
  }};
}
