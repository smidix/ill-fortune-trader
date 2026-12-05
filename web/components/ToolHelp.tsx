"use client";
// The chart header's "i": what the drawing tools do and how to use them. The list is rendered on <body> (fixed,
// under the button, kept on screen) so no panel edge or panel after it in the grid can cover or clip it.
import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { DRAW_TOOLS } from "@/lib/draw-tools";

export function ToolHelp() {
  const btn = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [at, setAt] = useState<{ left: number; top: number; width: number; maxHeight: number } | null>(null);
  const toggle = () => {
    if (at || !btn.current) return setAt(null);
    const r = btn.current.getBoundingClientRect(), width = Math.min(380, window.innerWidth - 32);
    setAt({ width, left: Math.max(16, Math.min(r.right - width, window.innerWidth - 16 - width)), top: r.bottom + 6,
      maxHeight: Math.max(200, Math.min(520, window.innerHeight - r.bottom - 24)) });
  };
  useEffect(() => {
    if (!at) return;
    const away = (e: PointerEvent) => {
      const t = e.target as Node;
      if (!list.current?.contains(t) && !btn.current?.contains(t)) setAt(null);
    };
    const key = (e: KeyboardEvent) => e.key === "Escape" && setAt(null);
    const close = () => setAt(null);
    document.addEventListener("pointerdown", away, true);
    document.addEventListener("keydown", key);
    window.addEventListener("resize", close);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      document.removeEventListener("keydown", key);
      window.removeEventListener("resize", close);
    };
  }, [at]);
  return (
    <>
      <button ref={btn} type="button" className={`eye-btn tool-help-btn ${at ? "on" : ""}`} aria-expanded={!!at}
        title="Ritverktygen – vad de gör och hur du använder dem" aria-label="Om ritverktygen" onClick={toggle}>
        i
      </button>
      {at && createPortal(
        <div ref={list} className="tool-help-list" role="dialog" aria-label="Ritverktygen" style={at}>
          <strong className="tool-help-title">Ritverktygen</strong>
          {DRAW_TOOLS.filter((t) => t.help).map((t) => (
            <div key={t.name} className="tool-help-row">
              <svg viewBox="0 0 24 24"><path d={t.icon} /></svg>
              <div><b>{t.label.split(" – ")[0]}</b><p>{t.help}</p></div>
            </div>
          ))}
        </div>,
        document.body,
      )}
    </>
  );
}
