"use client";
// Date picker in the app's own style (instead of the browser's): a field that opens a month calendar. Dates after
// `max` (default today) and before `min` can't be picked. Value is "YYYY-MM-DD" or "" (empty).
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

const pad = (n: number) => String(n).padStart(2, "0");
export const isoDate = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const parse = (s?: string) => (s && /^\d{4}-\d{2}-\d{2}$/.test(s) ? new Date(Number(s.slice(0, 4)), Number(s.slice(5, 7)) - 1, Number(s.slice(8, 10))) : null);
const DAYS = ["Mån", "Tis", "Ons", "Tor", "Fre", "Lör", "Sön"];

export function DateField({ value, onChange, min, max, placeholder = "Välj datum", clearable = false, disabled = false, ariaLabel }: {
  value: string; onChange: (v: string) => void; min?: string; max?: string; placeholder?: string;
  clearable?: boolean; disabled?: boolean; ariaLabel?: string;
}) {
  const today = isoDate(new Date());
  const hi = max && max < today ? max : today;  // never in the future
  const lo = min ?? "2010-01-01";
  const [open, setOpen] = useState(false);
  const sel = parse(value);
  const [view, setView] = useState(() => { const d = sel ?? parse(hi)!; return new Date(d.getFullYear(), d.getMonth(), 1); });
  const btn = useRef<HTMLButtonElement>(null);
  const pop = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ left: number; top: number; up: boolean }>({ left: 0, top: 0, up: false });

  useLayoutEffect(() => {
    if (!open) return;
    const r = btn.current?.getBoundingClientRect();
    if (!r) return;
    const h = 330, w = 284;
    const up = r.bottom + h > window.innerHeight - 8 && r.top > h;
    setPos({ left: Math.max(8, Math.min(r.left, window.innerWidth - w - 8)), top: up ? r.top - 6 : r.bottom + 6, up });
  }, [open]);
  useEffect(() => {
    if (!open) return;
    const d = sel ?? parse(hi)!;
    setView(new Date(d.getFullYear(), d.getMonth(), 1));
    const close = (e: MouseEvent) => {
      const t = e.target as Node;
      if (!pop.current?.contains(t) && !btn.current?.contains(t)) setOpen(false);
    };
    const key = (e: KeyboardEvent) => { if (e.key === "Escape") { e.stopPropagation(); setOpen(false); } };
    window.addEventListener("mousedown", close);
    window.addEventListener("keydown", key, true);
    return () => { window.removeEventListener("mousedown", close); window.removeEventListener("keydown", key, true); };
  }, [open]); // eslint-disable-line react-hooks/exhaustive-deps

  const y = view.getFullYear(), m = view.getMonth();
  const first = (new Date(y, m, 1).getDay() + 6) % 7;  // Monday first
  const cells: (Date | null)[] = [...Array(first).fill(null), ...Array.from({ length: new Date(y, m + 1, 0).getDate() }, (_, i) => new Date(y, m, i + 1))];
  const canPrev = isoDate(new Date(y, m, 0)) >= lo;
  const canNext = isoDate(new Date(y, m + 1, 1)) <= hi;
  const top = parse(hi)!;
  const nextYear = isoDate(new Date(y + 1, m, 1)) > hi ? new Date(top.getFullYear(), top.getMonth(), 1) : new Date(y + 1, m, 1);
  const pick = (d: Date) => { onChange(isoDate(d)); setOpen(false); };
  const label = sel ? sel.toLocaleDateString("sv-SE", { day: "numeric", month: "short", year: "numeric" }) : "";

  return (
    <>
      <button ref={btn} type="button" className={`input date-field ${value ? "" : "is-empty"}`} disabled={disabled} aria-label={ariaLabel}
        aria-haspopup="dialog" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span>{label || placeholder}</span>
        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden><rect x="3.5" y="5" width="17" height="15" rx="3" /><path d="M8 3v4M16 3v4M3.5 10h17" /></svg>
      </button>
      {open && createPortal(
        <div ref={pop} className={`sel-pop date-pop ${pos.up ? "up" : ""}`} style={{ left: pos.left, top: pos.top }} role="dialog" aria-label="Välj datum">
          <div className="date-head">
            <button type="button" className="date-nav" onClick={() => setView(new Date(y - 1, m, 1))} disabled={isoDate(new Date(y - 1, m + 1, 0)) < lo} aria-label="Föregående år">«</button>
            <button type="button" className="date-nav" onClick={() => setView(new Date(y, m - 1, 1))} disabled={!canPrev} aria-label="Föregående månad">‹</button>
            <strong>{view.toLocaleDateString("sv-SE", { month: "long", year: "numeric" })}</strong>
            <button type="button" className="date-nav" onClick={() => setView(new Date(y, m + 1, 1))} disabled={!canNext} aria-label="Nästa månad">›</button>
            <button type="button" className="date-nav" onClick={() => setView(nextYear)} disabled={!canNext} aria-label="Nästa år">»</button>
          </div>
          <div className="date-grid">
            {DAYS.map((d) => <span key={d} className="date-dow">{d}</span>)}
            {cells.map((d, i) => {
              if (!d) return <span key={`e${i}`} />;
              const iso = isoDate(d);
              const off = iso < lo || iso > hi;
              return (
                <button key={iso} type="button" disabled={off} onClick={() => pick(d)}
                  className={`date-day ${iso === value ? "on" : ""} ${iso === today ? "today" : ""}`}>{d.getDate()}</button>
              );
            })}
          </div>
          <div className="date-foot">
            {clearable ? <button type="button" className="link-btn" onClick={() => { onChange(""); setOpen(false); }}>Rensa</button> : <span />}
            <button type="button" className="link-btn" onClick={() => pick(parse(hi)!)}>{hi === today ? "Idag" : "Senaste"}</button>
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}
