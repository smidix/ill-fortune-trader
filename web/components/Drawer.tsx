"use client";
// A panel that slides in from the right over the page (editing an agent, a strategy's results, starting a test):
// the page stays where it was, Esc or a click outside closes it.
import { useEffect, type ReactNode } from "react";
import { createPortal } from "react-dom";

export function Drawer({ title, subtitle, onClose, children, footer, wide = false }: {
  title: ReactNode; subtitle?: ReactNode; onClose: () => void; children: ReactNode; footer?: ReactNode; wide?: boolean;
}) {
  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", key);
    const prev = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    return () => { window.removeEventListener("keydown", key); document.body.style.overflow = prev; };
  }, [onClose]);
  if (typeof document === "undefined") return null;
  return createPortal(
    <>
      <div className="drawer-backdrop" onClick={onClose} />
      <aside className={`drawer ${wide ? "wide" : ""}`} role="dialog" aria-modal="true">
        <header className="drawer-head">
          <div className="drawer-title"><h2>{title}</h2>{subtitle && <span className="small muted">{subtitle}</span>}</div>
          <button className="btn btn-sm" onClick={onClose}>Stäng</button>
        </header>
        <div className="drawer-body">{children}</div>
        {footer && <footer className="drawer-foot">{footer}</footer>}
      </aside>
    </>,
    document.body,
  );
}
