import { useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from "react";
import "./editor-shell-flat.css";

interface EditorShellFlatProps {
  header: ReactNode;
  leftRail: ReactNode;
  leftPanel: ReactNode;
  rightRail: ReactNode;
  rightPanel: ReactNode;
  children: ReactNode;
  notices?: ReactNode;
  leftOpen: boolean;
  rightOpen: boolean;
  compact: boolean;
  onDismiss: () => void;
}

type Side = "left" | "right";
type Widths = Record<Side, number>;
const defaults: Widths = { left: 250, right: 330 };
const minimum: Widths = { left: 200, right: 250 };
const maximum: Widths = { left: 375, right: 495 };
const layoutKey = "angrid.editor.panelWidths";

function boundedWidth(side: Side, width: number, limit = maximum[side]) {
  return Math.max(minimum[side], Math.min(Math.round(width), limit));
}

function savedWidths(): Widths {
  try {
    const saved = JSON.parse(localStorage.getItem(layoutKey) ?? "null");
    return {
      left: Number.isFinite(saved?.left) ? boundedWidth("left", saved.left) : defaults.left,
      right: Number.isFinite(saved?.right) ? boundedWidth("right", saved.right) : defaults.right,
    };
  } catch { return defaults; }
}

function PanelDivider({ side, width, limit, onResize }: {
  side: Side; width: number; limit: number; onResize: (width: number) => void;
}) {
  const drag = useRef<{ start: number; width: number } | null>(null);
  const direction = side === "left" ? 1 : -1;
  const label = side === "left" ? "左侧栏宽度" : "右侧栏宽度";
  return <div role="separator" tabIndex={0} className={`shell-divider shell-divider-${side}`}
    aria-label={label} aria-orientation="vertical" aria-controls={`editor-${side}-panel`}
    aria-valuemin={minimum[side]} aria-valuemax={limit} aria-valuenow={width} aria-valuetext={`${width} 像素`}
    title={`${label} · 拖动或按左右方向键调整，双击或按 Enter 复位`}
    onPointerDown={event => {
      if (!event.isPrimary || event.button !== 0) return;
      event.currentTarget.setPointerCapture(event.pointerId);
      event.currentTarget.focus({ preventScroll: true });
      drag.current = { start: event.clientX, width };
      event.preventDefault();
    }}
    onPointerMove={event => {
      if (drag.current && event.currentTarget.hasPointerCapture(event.pointerId))
        onResize(drag.current.width + direction * (event.clientX - drag.current.start));
    }}
    onLostPointerCapture={() => { drag.current = null; }}
    onDoubleClick={() => onResize(defaults[side])}
    onKeyDown={event => {
      const step = event.shiftKey ? 40 : 10;
      const keys: Record<string, number> = { ArrowLeft: width - direction * step, ArrowRight: width + direction * step,
        Home: minimum[side], End: limit, Enter: defaults[side] };
      if (Object.hasOwn(keys, event.key)) {
        event.preventDefault();
        onResize(keys[event.key]);
      }
    }}
  />;
}

function drawerControls(panel: HTMLElement) {
  return Array.from(panel.querySelectorAll<HTMLElement>(
    'a[href], button, input, select, textarea, summary, [tabindex], [contenteditable="true"]',
  )).filter(item => item.tabIndex >= 0 && item.getClientRects().length > 0
    && !item.matches(":disabled") && !item.closest("[inert]") && getComputedStyle(item).visibility !== "hidden");
}

// Adapted from affectUI's App Shell Flat and its underlying App Shell grid.
export function EditorShellFlat({
  header, leftRail, leftPanel, rightRail, rightPanel, children, notices,
  leftOpen, rightOpen, compact, onDismiss,
}: EditorShellFlatProps) {
  const frame = useRef<HTMLElement>(null);
  const dismiss = useRef(onDismiss);
  useLayoutEffect(() => { dismiss.current = onDismiss; }, [onDismiss]);
  const showRight = rightOpen && !(compact && leftOpen);
  const drawer = compact && (leftOpen ? ".history" : showRight ? ".calls" : null);
  const [preferred, setPreferred] = useState<Widths>(savedWidths);
  const [frameWidth, setFrameWidth] = useState(window.innerWidth);
  useLayoutEffect(() => {
    const element = frame.current;
    if (!element || compact) return;
    const measure = () => setFrameWidth(element.clientWidth);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, [compact]);

  // Leave room for the two navigation rails and the scene. On smaller desktops
  // proportionally share any remaining width between the two expanded panels.
  const available = frameWidth - 54 - 50 - 330;
  const base = (leftOpen ? minimum.left : 0) + (showRight ? minimum.right : 0);
  const extra = (leftOpen ? preferred.left - minimum.left : 0) + (showRight ? preferred.right - minimum.right : 0);
  const scale = extra > 0 ? Math.max(0, Math.min(1, (available - base) / extra)) : 1;
  const visible = {
    left: leftOpen ? minimum.left + Math.floor((preferred.left - minimum.left) * scale) : 0,
    right: showRight ? minimum.right + Math.floor((preferred.right - minimum.right) * scale) : 0,
  };
  const limit = {
    left: Math.max(minimum.left, Math.min(maximum.left, available - visible.right)),
    right: Math.max(minimum.right, Math.min(maximum.right, available - visible.left)),
  };
  function resize(side: Side, width: number) {
    const opposite = side === "left" ? "right" : "left";
    const requested = boundedWidth(side, width, limit[side]);
    if (requested === visible[side]) return;
    const next: Widths = { ...preferred, [side]: requested, [opposite]: visible[opposite] || preferred[opposite] };
    setPreferred(next);
  }
  useLayoutEffect(() => {
    try { localStorage.setItem(layoutKey, JSON.stringify(preferred)); } catch { /* The layout still works in memory. */ }
  }, [preferred]);
  const sizes = {
    "--shell-left-panel": `${visible.left}px`,
    "--shell-right-panel": `${visible.right}px`,
  } as CSSProperties;

  useLayoutEffect(() => {
    if (!drawer) return;
    const panel = frame.current?.querySelector<HTMLElement>(`:scope > .workbench > ${drawer}`);
    if (!panel) return;
    const trigger = document.activeElement;
    const previousTabIndex = panel.getAttribute("tabindex");
    panel.tabIndex = -1;
    (drawerControls(panel)[0] ?? panel).focus({ preventScroll: true });

    function handleKey(event: KeyboardEvent) {
      if (event.defaultPrevented || document.querySelector("dialog[open]")) return;
      if (event.key === "Escape") {
        event.preventDefault();
        dismiss.current();
      } else if (event.key === "Tab" && panel) {
        const controls = drawerControls(panel);
        const first = controls[0] ?? panel;
        const last = controls.at(-1) ?? panel;
        const focused = document.activeElement;
        if (!panel.contains(focused) || focused === panel || focused === (event.shiftKey ? first : last)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    }

    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("keydown", handleKey);
      if (previousTabIndex === null) panel.removeAttribute("tabindex");
      else panel.setAttribute("tabindex", previousTabIndex);
      if (trigger instanceof HTMLElement && trigger.isConnected) trigger.focus({ preventScroll: true });
    };
  }, [drawer]);

  return (
    <div className="app editor-shell-flat" data-theme="dark" data-compact={compact || undefined}
      data-left-open={leftOpen || undefined} data-right-open={showRight || undefined}>
      {header}
      <main ref={frame} className="editor-shell-main">
        {notices}
        <div className="workbench" style={compact ? undefined : sizes}>
          {leftRail}
          {leftPanel}
          {!compact && leftOpen && <PanelDivider side="left" width={visible.left} limit={limit.left} onResize={width => resize("left", width)}/>}
          {children}
          {!compact && showRight && <PanelDivider side="right" width={visible.right} limit={limit.right} onResize={width => resize("right", width)}/>}
          {rightPanel}
          {rightRail}
          {compact && (leftOpen || showRight) && (
            <button type="button" className="scrim" aria-label="关闭面板" onClick={onDismiss}/>
          )}
        </div>
      </main>
    </div>
  );
}
