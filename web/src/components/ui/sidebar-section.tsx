import { useId, useState, type ReactNode } from "react";
import { ChevronDown } from "lucide-react";
import "./sidebar-section.css";

interface SidebarSectionProps {
  title: string;
  icon: ReactNode;
  defaultOpen?: boolean;
  className?: string;
  children: ReactNode;
}

// Adapted from affectUI's ToolCallGroup disclosure (tool-call-card-clean).
export function SidebarSection({ title, icon, defaultOpen = false, className, children }: SidebarSectionProps) {
  const id = useId();
  const [open, setOpen] = useState(defaultOpen);
  return <section className={["side-section", className].filter(Boolean).join(" ")} aria-labelledby={id}>
    <h2 className="side-section-heading">
      <button type="button" id={id} className="side-section-trigger" aria-expanded={open}
        aria-controls={`${id}-body`} onClick={() => setOpen(value => !value)}>
        <span className="side-section-icon" aria-hidden="true">{icon}</span>
        <span>{title}</span>
        <ChevronDown size={15} className="side-section-chevron" aria-hidden="true"/>
      </button>
    </h2>
    <div id={`${id}-body`} className="side-section-fold" data-open={open || undefined} inert={!open}>
      <div className="side-section-clip"><div className="side-section-body">{children}</div></div>
    </div>
  </section>;
}
