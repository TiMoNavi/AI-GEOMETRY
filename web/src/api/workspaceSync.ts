// Background tabs can suspend timers. Coalesce wake-up events and read the
// project again as soon as its page becomes visible.
export function syncWhileOpen(read: () => Promise<void>, intervalMs: number) {
  let active = true;
  let timer: number;
  let pending = false;
  let reading = false;

  async function poll() {
    if (!active) return;
    window.clearTimeout(timer);
    if (reading) {
      pending = true;
      return;
    }
    reading = true;
    try {
      await read();
    } finally {
      reading = false;
      if (active) timer = window.setTimeout(poll, pending ? 0 : intervalMs);
      pending = false;
    }
  }
  function resume() { if (!document.hidden) void poll(); }
  window.addEventListener("focus", resume);
  window.addEventListener("pageshow", resume);
  document.addEventListener("visibilitychange", resume);
  void poll();
  return () => {
    active = false;
    window.clearTimeout(timer);
    window.removeEventListener("focus", resume);
    window.removeEventListener("pageshow", resume);
    document.removeEventListener("visibilitychange", resume);
  };
}
