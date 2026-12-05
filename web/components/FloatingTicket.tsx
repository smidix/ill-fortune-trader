"use client";
import { useEffect, useRef, useState } from "react";
import { usd, tone } from "@/lib/format";
import type { Snapshot } from "@/lib/types";
import { Flash } from "./Flash";
import { OrderTicket } from "./OrderTicket";
import { IconGrip } from "./Icons";

const KEY = "float-ticket";
const W = 320;

/**
 * Full-screen chart: a small window that floats over the chart with equity, floating and today's P/L and the order
 * ticket. Drag it by its header; the arrow folds it down to just the numbers. Place and fold are kept per device.
 */
export function FloatingTicket({ snap, symbol, onSymbol }: { snap: Snapshot; symbol: string; onSymbol: (s: string) => void }) {
  const box = useRef<HTMLDivElement>(null);
  const [pos, setPos] = useState<{ x: number; y: number } | null>(null);
  const [open, setOpen] = useState(true);

  const clamp = (x: number, y: number) => {
    const el = box.current;
    const w = el?.offsetWidth ?? W, h = el?.offsetHeight ?? 60;
    return { x: Math.max(8, Math.min(window.innerWidth - w - 8, x)), y: Math.max(8, Math.min(window.innerHeight - Math.min(h, 120) - 8, y)) };
  };

  useEffect(() => {
    let saved: { x?: number; y?: number; open?: boolean } = {};
    try { saved = JSON.parse(localStorage.getItem(KEY) || "{}"); } catch {}
    const phone = window.innerWidth < 760;
    setOpen(saved.open ?? !phone);
    setPos(clamp(saved.x ?? window.innerWidth - W - 16, saved.y ?? (phone ? window.innerHeight - 140 : 64)));
    const fit = () => setPos((p) => (p ? clamp(p.x, p.y) : p));
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const save = (p: { x: number; y: number } | null, o: boolean) => {
    try { localStorage.setItem(KEY, JSON.stringify({ ...p, open: o })); } catch {}
  };

  const down = (e: React.PointerEvent<HTMLDivElement>) => {
    if ((e.target as HTMLElement).closest("button") || !pos) return;
    const sx = e.clientX - pos.x, sy = e.clientY - pos.y;
    const el = e.currentTarget;
    el.setPointerCapture(e.pointerId);
    let last = pos;
    const move = (ev: PointerEvent) => { last = clamp(ev.clientX - sx, ev.clientY - sy); setPos(last); };
    const up = () => {
      el.removeEventListener("pointermove", move);
      el.removeEventListener("pointerup", up);
      el.removeEventListener("pointercancel", up);
      save(last, open);
    };
    el.addEventListener("pointermove", move);
    el.addEventListener("pointerup", up);
    el.addEventListener("pointercancel", up);
  };
  const toggle = () => setOpen((o) => { save(pos, !o); requestAnimationFrame(() => setPos((p) => (p ? clamp(p.x, p.y) : p))); return !o; });

  const a = snap.account, st = snap.status;
  return (
    <div ref={box} className={`float-ticket ${open ? "open" : ""}`} style={pos ? { left: pos.x, top: pos.y } : { visibility: "hidden" }}>
      <div className="float-head" onPointerDown={down} title="Dra för att flytta">
        <span className="float-grip"><IconGrip /></span>
        <div className="float-kv"><span>Equity</span><strong className="num"><Flash value={a.equity}>{usd(a.equity)}</Flash></strong></div>
        <div className="float-kv"><span>Flytande</span><strong className={`num ${tone(a.profit)}`}>{usd(a.profit, true)}</strong></div>
        <div className="float-kv hide-narrow"><span>Idag</span><strong className={`num ${tone(st.pnl_today)}`}>{usd(st.pnl_today, true)}</strong></div>
        <button type="button" className="eye-btn" onClick={toggle} aria-expanded={open} aria-label={open ? "Fäll ihop" : "Visa ordern"} title={open ? "Fäll ihop" : "Ny order"}>
          <svg viewBox="0 0 24 24" style={{ transform: open ? "rotate(180deg)" : undefined }}><path d="M6 9l6 6 6-6" /></svg>
        </button>
      </div>
      {open && <div className="float-body"><OrderTicket snap={snap} symbol={symbol} onSymbol={onSymbol} /></div>}
    </div>
  );
}
