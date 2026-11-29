import { useCallback, useEffect, useRef, useState } from "react";
import { startTabVideo } from "./tabVideo";

type Phase = "idle" | "choosing" | "recording" | "saving";
type Capture = Awaited<ReturnType<typeof startTabVideo>>;

export function useReplayVideo() {
  const [phase, setPhase] = useState<Phase>("idle");
  const [message, setMessage] = useState("");
  const active = useRef<Capture | null>(null);
  const owner = useRef<symbol | null>(null);

  useEffect(() => () => {
    owner.current = null;
    active.current?.cancel();
    active.current = null;
  }, []);

  const save = useCallback(() => {
    if (active.current) {
      setPhase("saving");
      active.current.stop();
    }
  }, []);

  const fail = useCallback((reason: string) => {
    owner.current = null;
    active.current?.cancel();
    active.current = null;
    setPhase("idle");
    setMessage(reason);
  }, []);

  async function start(name: string, play: () => void | Promise<void>) {
    if (owner.current) return;
    const token = Symbol();
    owner.current = token;
    setMessage("");
    setPhase("choosing");
    try {
      const capture = await startTabVideo(name);
      if (owner.current !== token) {capture.cancel(); return;}
      active.current = capture;
      setPhase("recording");
      // The browser's own Stop sharing control can also finish a recording.
      void capture.finished.then(result => {
        if (owner.current !== token) return;
        owner.current = null;
        active.current = null;
        setPhase("idle");
        setMessage(result ? "已生成 " + result.filename : "");
      }, error => {
        if (owner.current === token) fail(error instanceof Error ? error.message : String(error));
      });
      await play();
    } catch (error) {
      if (owner.current === token) fail(error instanceof Error ? error.message : String(error));
    }
  }
  return {phase, message, start, save, fail};
}
