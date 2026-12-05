"use client";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

// Small explanations: a "?" you hover (or tap / focus) to read what a setting means.
// The bubble opens in a portal (fixed position), so cards and panels never clip it.

type Pos = { x: number; y: number; below: boolean };

function place(el: HTMLElement): Pos {
  const r = el.getBoundingClientRect();
  const below = r.top < 140;
  return { x: Math.min(Math.max(r.left + r.width / 2, 150), window.innerWidth - 150), y: below ? r.bottom + 8 : r.top - 8, below };
}

export function Bubble({ pos, children }: { pos: Pos; children: ReactNode }) {
  return createPortal(
    <div role="tooltip" className={`tip-bubble ${pos.below ? "below" : ""}`} style={{ left: pos.x, top: pos.y }}>
      {children}
    </div>,
    document.body,
  );
}

export function Help({ children, label = "Vad betyder det här?" }: { children: ReactNode; label?: string }) {
  const btn = useRef<HTMLButtonElement>(null);
  const [pos, setPos] = useState<Pos | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const show = () => btn.current && setPos(place(btn.current));
  const hide = () => {
    clearTimeout(timer.current);
    setPos(null);
  };
  useEffect(() => {
    if (!pos) return;
    const away = (e: PointerEvent) => !btn.current?.contains(e.target as Node) && hide();
    window.addEventListener("scroll", hide, true);
    document.addEventListener("pointerdown", away, true);
    return () => {
      window.removeEventListener("scroll", hide, true);
      document.removeEventListener("pointerdown", away, true);
    };
  }, [pos]);
  return (
    <>
      <button
        ref={btn}
        type="button"
        className="help-q"
        aria-label={label}
        onPointerEnter={(e) => e.pointerType === "mouse" && (timer.current = setTimeout(show, 120))}
        onPointerLeave={(e) => e.pointerType === "mouse" && hide()}
        onClick={() => (pos ? hide() : show())}
        onFocus={show}
        onBlur={hide}
      >
        ?
      </button>
      {pos && <Bubble pos={pos}>{children}</Bubble>}
    </>
  );
}

/** Name of a button, shown after holding the pointer over it a moment (like the OS tooltips, but in the app's style). */
export function useHoverName(delay = 450) {
  const [tip, setTip] = useState<{ text: string; pos: Pos } | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout>>(undefined);
  useEffect(() => () => clearTimeout(timer.current), []);
  const bind = (text: string) => ({
    onPointerEnter: (e: React.PointerEvent<HTMLElement>) => {
      if (e.pointerType !== "mouse") return;
      const el = e.currentTarget;
      clearTimeout(timer.current);
      timer.current = setTimeout(() => {
        const r = el.getBoundingClientRect();
        setTip({ text, pos: { x: r.right + 8, y: r.top + r.height / 2, below: false } });
      }, delay);
    },
    onPointerLeave: () => {
      clearTimeout(timer.current);
      setTip(null);
    },
    onPointerDown: () => {
      clearTimeout(timer.current);
      setTip(null);
    },
    "aria-label": text,
  });
  const node = tip
    ? createPortal(<div role="tooltip" className="tip-side" style={{ left: tip.pos.x, top: tip.pos.y }}>{tip.text}</div>, document.body)
    : null;
  return { bind, node };
}
