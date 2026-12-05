"use client";
import { Children, isValidElement, useCallback, useEffect, useId, useLayoutEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { createPortal } from "react-dom";

// A drop-down in the app's own style (the browser's native list looks out of place, especially in the dark theme).
// Drop-in for <select>: takes the same <option> children, `value` and an onChange that receives
// `{ target: { value } }`, so call sites stay as they were. The list opens in a portal, so panels never clip it.
// Keyboard: ↑/↓, Home/End, Enter/Space, Esc, Tab and type-ahead.

type Opt = { value: string; label: ReactNode; text: string; disabled: boolean };

function optionsOf(children: ReactNode): Opt[] {
  const out: Opt[] = [];
  const walk = (c: ReactNode) =>
    Children.forEach(c, (ch) => {
      if (!isValidElement(ch)) return;
      const el = ch as ReactElement<{ value?: string | number; children?: ReactNode; disabled?: boolean }>;
      if (el.type === "option") {
        const label = el.props.children;
        const text = Children.toArray(label).map((x) => (typeof x === "string" || typeof x === "number" ? String(x) : "")).join("");
        out.push({ value: String(el.props.value ?? text), label, text, disabled: !!el.props.disabled });
      } else walk(el.props.children);
    });
  walk(children);
  return out;
}

export function Select({
  value,
  onChange,
  children,
  className = "select",
  disabled,
  "aria-label": ariaLabel,
  title,
}: {
  value?: string | number;
  onChange: (e: { target: { value: string } }) => void;
  children: ReactNode;
  className?: string;
  disabled?: boolean;
  "aria-label"?: string;
  title?: string;
}) {
  const opts = optionsOf(children);
  const cur = String(value ?? "");
  const selected = opts.find((o) => o.value === cur);
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  const [pos, setPos] = useState<{ left: number; top: number; width: number; up: boolean; maxH: number } | null>(null);
  const btn = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const typed = useRef({ s: "", t: 0 });
  const id = useId();

  const place = useCallback(() => {
    const r = btn.current?.getBoundingClientRect();
    if (!r) return;
    const below = window.innerHeight - r.bottom - 8;
    const above = r.top - 8;
    const want = Math.min(320, opts.length * 34 + 10);
    const up = below < Math.min(want, 180) && above > below;
    setPos({ left: r.left, top: up ? r.top - 4 : r.bottom + 4, width: r.width, up, maxH: Math.max(120, Math.min(320, up ? above : below)) });
  }, [opts.length]);

  const show = () => {
    if (disabled) return;
    place();
    setHi(Math.max(0, opts.findIndex((o) => o.value === cur)));
    setOpen(true);
  };
  const close = (focus = true) => {
    setOpen(false);
    if (focus) btn.current?.focus();
  };
  const pick = (o: Opt | undefined) => {
    if (!o || o.disabled) return;
    if (o.value !== cur) onChange({ target: { value: o.value } });
    close();
  };

  useLayoutEffect(() => {
    if (!open) return;
    const el = list.current?.querySelector<HTMLElement>(`[data-i="${hi}"]`);
    el?.scrollIntoView({ block: "nearest" });
  }, [open, hi]);

  useEffect(() => {
    if (!open) return;
    const away = (e: PointerEvent) => {
      const t = e.target as Node;
      if (!list.current?.contains(t) && !btn.current?.contains(t)) close(false);
    };
    const reflow = (e: Event) => {
      if (list.current && e.target instanceof Node && list.current.contains(e.target)) return; // scrolling the list itself
      close(false);
    };
    document.addEventListener("pointerdown", away, true);
    window.addEventListener("resize", reflow);
    window.addEventListener("scroll", reflow, true);
    return () => {
      document.removeEventListener("pointerdown", away, true);
      window.removeEventListener("resize", reflow);
      window.removeEventListener("scroll", reflow, true);
    };
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const step = (from: number, d: number) => {
    for (let i = from + d, n = 0; n < opts.length; i += d, n++) {
      const j = (i + opts.length) % opts.length;
      if (!opts[j].disabled) return j;
    }
    return from;
  };
  const onKey = (e: React.KeyboardEvent) => {
    if (disabled) return;
    if (!open) {
      if (["ArrowDown", "ArrowUp", "Enter", " "].includes(e.key)) {
        e.preventDefault();
        show();
      }
      return;
    }
    if (e.key === "ArrowDown") setHi((h) => step(h, 1));
    else if (e.key === "ArrowUp") setHi((h) => step(h, -1));
    else if (e.key === "Home") setHi(step(-1, 1));
    else if (e.key === "End") setHi(step(opts.length, -1));
    else if (e.key === "Enter" || e.key === " ") pick(opts[hi]);
    else if (e.key === "Escape") close();
    else if (e.key === "Tab") return close(false);
    else if (e.key.length === 1) {
      const now = Date.now();
      typed.current = { s: (now - typed.current.t < 700 ? typed.current.s : "") + e.key.toLowerCase(), t: now };
      const j = opts.findIndex((o) => !o.disabled && o.text.toLowerCase().startsWith(typed.current.s));
      if (j >= 0) setHi(j);
    } else return;
    e.preventDefault();
  };

  return (
    <>
      <button
        ref={btn}
        type="button"
        className={`${className} sel-btn ${open ? "open" : ""}`}
        onClick={() => (open ? close() : show())}
        onKeyDown={onKey}
        disabled={disabled}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        aria-label={ariaLabel}
        title={title}
      >
        <span className="sel-value">{selected ? selected.label : cur}</span>
      </button>
      {open && pos && typeof document !== "undefined" &&
        createPortal(
          <div
            ref={list}
            id={id}
            role="listbox"
            className={`sel-pop ${pos.up ? "up" : ""}`}
            style={{ left: Math.min(pos.left, window.innerWidth - Math.max(pos.width, 160) - 8), top: pos.top, minWidth: pos.width, maxHeight: pos.maxH }}
            onKeyDown={onKey}
          >
            {opts.map((o, i) => (
              <div
                key={o.value + i}
                data-i={i}
                role="option"
                aria-selected={o.value === cur}
                aria-disabled={o.disabled || undefined}
                className={`sel-opt ${i === hi ? "hi" : ""} ${o.value === cur ? "on" : ""} ${o.disabled ? "off" : ""}`}
                onPointerEnter={() => !o.disabled && setHi(i)}
                onClick={() => pick(o)}
              >
                <span>{o.label}</span>
                {o.value === cur && <svg width="12" height="12" viewBox="0 0 12 12" aria-hidden><path d="M2.5 6.2l2.3 2.3 4.7-5" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" /></svg>}
              </div>
            ))}
          </div>,
          document.body,
        )}
    </>
  );
}
