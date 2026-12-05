"use client";
import type { Chart } from "klinecharts";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { bridge } from "@/lib/api";
import { usd } from "@/lib/format";
import type { Position, TPPlan } from "@/lib/types";
import { useLive } from "./LiveProvider";
import { useToast } from "./Toast";

// Interactive trade lines on the chart (like the broker's web terminal):
//  - entry line per position; hover (tap on phones) shows SL / TP / +TP buttons to drag out, and a close button
//  - SL, TP and partial take-profit lines (TP1, TP2 ...) can be dragged; the P/L at that price shows while dragging
// Everything goes through the bridge's rules: SL can't be removed or moved further away, the rules say no otherwise.

const PANE = "candle_pane";
type Kind = "entry" | "sl" | "tp" | "ptp" | "new-sl" | "new-tp" | "new-ptp";
type Line = {
  key: string;
  kind: "entry" | "sl" | "tp" | "ptp";
  pos: Position;
  price: number;
  idx?: number; // TP1, TP2 ...
  volume?: number;
  done?: boolean;
};
type Drag = { kind: Kind; ticket: number; key: string; price: number; idx?: number; moved: boolean; startY: number };

const stepRound = (v: number, step = 0.01) => Math.round(Math.floor(v / step + 1e-9) * step * 100) / 100;

export function TradeHandles({ chart, symbol, positions, plans, ready }: {
  chart: Chart | null;
  symbol: string;
  positions: Position[];
  plans: TPPlan[];
  ready: number;
}) {
  const { refresh } = useLive();
  const toast = useToast();
  const layer = useRef<HTMLDivElement>(null);
  const els = useRef(new Map<string, HTMLDivElement>());
  const [spec, setSpec] = useState<{ contract_size: number; digits: number; volume_step: number; volume_min: number } | null>(null);
  const [drag, setDrag] = useState<Drag | null>(null);
  const dragRef = useRef<Drag | null>(null);
  const [pending, setPending] = useState<Record<string, number>>({}); // price shown until the snapshot catches up
  const [open, setOpen] = useState<number | null>(null); // entry pill with its buttons shown (touch)

  useEffect(() => {
    bridge<{ contract_size: number; digits: number; volume_step: number; volume_min: number }>(`symbols/${symbol}`).then(setSpec).catch(() => {});
  }, [symbol]);

  const mine = useMemo(() => positions.filter((p) => p.symbol === symbol), [positions, symbol]);
  const lines = useMemo(() => {
    const out: Line[] = [];
    for (const p of mine) {
      out.push({ key: `e${p.ticket}`, kind: "entry", pos: p, price: p.price_open });
      if (p.sl) out.push({ key: `s${p.ticket}`, kind: "sl", pos: p, price: p.sl });
      if (p.tp) out.push({ key: `t${p.ticket}`, kind: "tp", pos: p, price: p.tp });
      const plan = plans.find((x) => x.ticket === p.ticket);
      for (const lv of plan?.levels ?? []) {
        out.push({ key: `p${p.ticket}-${lv.idx}`, kind: "ptp", pos: p, price: lv.price, idx: lv.idx, volume: lv.volume, done: lv.done });
      }
    }
    return out;
  }, [mine, plans]);

  // a new snapshot replaces the optimistic prices
  useEffect(() => setPending({}), [positions, plans]);

  const pnl = useCallback((p: Position, price: number, volume = p.volume) =>
    spec ? (price - p.price_open) * volume * spec.contract_size * (p.side === "buy" ? 1 : -1) : null, [spec]);

  // ---- keep every line glued to its price (scroll, zoom, new ticks rescale the axis) -------------------
  useEffect(() => {
    if (!chart) return;
    let raf = 0;
    let lastW = -1;
    const last = new Map<HTMLElement, string>();
    const loop = () => {
      raf = requestAnimationFrame(loop);
      // nothing moves inside a panel while it is dragged; and only touch the DOM when a value changes
      if (els.current.size === 0 || document.body.classList.contains("ws-dragging")) return;
      const main = chart.getSize(PANE, "main" as never);
      const el = layer.current;
      if (!main || !el) return;
      if (main.width !== lastW) {
        lastW = main.width;
        el.style.setProperty("--main-w", `${main.width}px`);
      }
      const top = main.top ?? 0;
      const bottom = top + main.height;
      for (const [key, node] of els.current) {
        const d = dragRef.current;
        const price = d && d.key === key ? d.price : Number(node.dataset.price);
        const c = chart.convertToPixel({ value: price }, { paneId: PANE, absolute: true }) as { y?: number };
        if (c.y === undefined) continue;
        const y = Math.round(Math.min(bottom - 1, Math.max(top + 1, c.y)) * 2) / 2;
        const off = c.y < top || c.y > bottom ? "1" : "";
        const sig = `${y}|${off}`;
        if (last.get(node) === sig) continue;
        last.set(node, sig);
        node.style.transform = `translateY(${y}px)`;
        if (node.dataset.off !== off) node.dataset.off = off;
      }
    };
    raf = requestAnimationFrame(loop);
    return () => cancelAnimationFrame(raf);
  }, [chart, ready]);

  // ---- dragging ----------------------------------------------------------------------------------------
  const priceAt = (clientY: number) => {
    const rect = layer.current?.getBoundingClientRect();
    if (!chart || !rect) return null;
    const r = chart.convertFromPixel([{ y: clientY - rect.top }], { paneId: PANE, absolute: true });
    const pt = (Array.isArray(r) ? r[0] : r) as { value?: number };
    return pt.value === undefined ? null : Number(pt.value.toFixed(spec?.digits ?? 2));
  };

  const start = (e: React.PointerEvent, kind: Kind, l: Line) => {
    e.preventDefault();
    e.stopPropagation();
    (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
    const key = kind.startsWith("new-") ? `${kind}${l.pos.ticket}` : l.key;
    const d: Drag = { kind, ticket: l.pos.ticket, key, price: l.price, idx: l.idx, moved: false, startY: e.clientY };
    dragRef.current = d;
    setDrag(d);
  };
  const move = (e: React.PointerEvent) => {
    const d = dragRef.current;
    if (!d) return;
    const price = priceAt(e.clientY);
    if (price === null) return;
    const next = { ...d, price, moved: d.moved || Math.abs(e.clientY - d.startY) > 3 };
    dragRef.current = next;
    setDrag(next);
  };
  const end = async () => {
    const d = dragRef.current;
    dragRef.current = null;
    setDrag(null);
    if (!d) return;
    if (!d.moved) {
      if (d.kind === "entry") setOpen((o) => (o === d.ticket ? null : d.ticket));
      return;
    }
    if (d.kind === "entry") return;
    const p = mine.find((x) => x.ticket === d.ticket);
    if (!p) return;
    const kind = d.kind.replace("new-", "") as "sl" | "tp" | "ptp";
    const fmt = d.price.toFixed(spec?.digits ?? 2);
    try {
      if (kind === "sl" || kind === "tp") {
        setPending((x) => ({ ...x, [kind === "sl" ? `s${p.ticket}` : `t${p.ticket}`]: d.price }));
        await bridge(`positions/${p.ticket}`, {
          method: "PATCH",
          body: JSON.stringify({ sl: kind === "sl" ? d.price : p.sl, tp: kind === "tp" ? d.price : p.tp }),
        });
        toast(`${kind.toUpperCase()} flyttad till ${fmt}`);
      } else {
        const plan = plans.find((x) => x.ticket === p.ticket);
        const open = (plan?.levels ?? []).filter((lv) => !lv.done);
        let levels = open.map((lv) => ({ price: lv.idx === d.idx ? d.price : lv.price, volume: lv.volume }));
        if (d.kind === "new-ptp") {
          const left = p.volume - open.reduce((s, lv) => s + lv.volume, 0);
          const vol = stepRound(left / 2, spec?.volume_step ?? 0.01);
          if (vol < (spec?.volume_min ?? 0.01)) throw new Error("Positionen är för liten för fler delmål.");
          levels = [...levels, { price: d.price, volume: vol }];
        } else {
          setPending((x) => ({ ...x, [d.key]: d.price }));
        }
        await bridge(`positions/${p.ticket}/tp-plan`, { method: "PUT", body: JSON.stringify({ levels, breakeven: plan?.breakeven ?? false }) });
        toast(d.kind === "new-ptp" ? `Delmål tillagt @ ${fmt}` : `Delmål flyttat till ${fmt}`);
      }
    } catch (err) {
      setPending({});
      toast((err as Error).message, true);
    }
    refresh();
  };

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    try {
      await fn();
      toast(ok);
    } catch (err) {
      toast((err as Error).message, true);
    }
    refresh();
  };
  const removeTp = (p: Position) => act(() => bridge(`positions/${p.ticket}`, { method: "PATCH", body: JSON.stringify({ sl: p.sl, tp: null }) }), "TP borttagen");
  const removeLevel = (l: Line) => {
    const plan = plans.find((x) => x.ticket === l.pos.ticket);
    const levels = (plan?.levels ?? []).filter((lv) => !lv.done && lv.idx !== l.idx).map((lv) => ({ price: lv.price, volume: lv.volume }));
    act(() => bridge(`positions/${l.pos.ticket}/tp-plan`, { method: "PUT", body: JSON.stringify({ levels, breakeven: plan?.breakeven ?? false }) }), `TP${l.idx} borttaget`);
  };
  const toggleBreakeven = (p: Position) => {
    const plan = plans.find((x) => x.ticket === p.ticket);
    if (!plan) return;
    const levels = plan.levels.filter((lv) => !lv.done).map((lv) => ({ price: lv.price, volume: lv.volume }));
    act(() => bridge(`positions/${p.ticket}/tp-plan`, { method: "PUT", body: JSON.stringify({ levels, breakeven: !plan.breakeven }) }),
      plan.breakeven ? "SL flyttas inte efter TP1" : "SL flyttas till entry efter TP1");
  };
  const close = (p: Position) => {
    act(() => bridge(`positions/${p.ticket}/close`, { method: "POST" }), "Position stängd");
  };

  const ref = (key: string) => (node: HTMLDivElement | null) => {
    if (node) els.current.set(key, node);
    else els.current.delete(key);
  };

  const fmt = (v: number) => v.toFixed(spec?.digits ?? 2);
  const money = (v: number | null) => (v === null ? "" : usd(v, true));

  // lines being dragged out of an entry pill
  const ghosts: Line[] = drag && drag.kind.startsWith("new-")
    ? [{ key: drag.key, kind: drag.kind === "new-sl" ? "sl" : drag.kind === "new-tp" ? "tp" : "ptp", pos: mine.find((p) => p.ticket === drag.ticket)!, price: drag.price }]
    : [];

  return (
    <div ref={layer} className={`th-layer ${drag ? "dragging" : ""}`} onPointerMove={move} onPointerUp={end} onPointerCancel={end} onLostPointerCapture={end}>
      {[...lines, ...ghosts].filter((l) => l.pos).map((l) => {
        const live = drag && drag.key === l.key ? drag.price : pending[l.key] ?? l.price;
        const p = l.pos;
        const buy = p.side === "buy";
        const tone = l.kind === "sl" ? "down" : l.kind === "entry" ? (p.profit >= 0 ? "up" : "down") : "up";
        const isDrag = drag?.key === l.key;
        let text: string;
        if (l.kind === "entry") text = `${buy ? "KÖP" : "SÄLJ"} ${p.volume.toFixed(2)}  ${money(p.profit)}`;
        else if (l.kind === "sl") text = `SL  ${money(pnl(p, live))}`;
        else if (l.kind === "tp") {
          const rest = p.volume - (plans.find((x) => x.ticket === p.ticket)?.levels.filter((lv) => !lv.done).reduce((s, lv) => s + lv.volume, 0) ?? 0);
          text = `TP  ${money(pnl(p, live, l.key.startsWith("new-") ? p.volume : rest))}`;
        } else if (l.key.startsWith("new-")) text = "Nytt delmål";
        else text = `TP${l.idx}  ${l.done ? "✓ taget" : money(pnl(p, live, l.volume))}`;
        const canDrag = l.kind !== "entry" && !l.done;
        return (
          <div key={l.key} ref={ref(l.key)} data-price={live} className={`th-row ${tone} ${l.kind} ${l.done ? "done" : ""} ${isDrag ? "drag" : ""}`}>
            <div className="th-line" />
            <div
              className={`th-pill ${open === p.ticket && l.kind === "entry" ? "open" : ""}`}
              onPointerDown={canDrag ? (e) => start(e, l.kind as Kind, l) : l.kind === "entry" ? (e) => start(e, "entry", l) : undefined}
              title={canDrag ? "Dra för att flytta" : undefined}
            >
              {canDrag && <span className="th-grip" aria-hidden>⋮</span>}
              <span className="th-text num">{text}</span>
              {l.kind === "ptp" && !l.key.startsWith("new-") && <span className="th-vol num">{l.volume?.toFixed(2)} lot</span>}
              {l.kind === "entry" && (
                <span className="th-actions">
                  {!p.sl && <button onPointerDown={(e) => start(e, "new-sl", l)} title="Dra ut en stop loss">SL</button>}
                  {!p.tp && <button onPointerDown={(e) => start(e, "new-tp", l)} title="Dra ut en take profit">TP</button>}
                  <button onPointerDown={(e) => start(e, "new-ptp", l)} title="Dra ut ett delmål som stänger halva den kvarvarande positionen">+TP</button>
                  {plans.some((x) => x.ticket === p.ticket) && (
                    <button className={plans.find((x) => x.ticket === p.ticket)?.breakeven ? "on" : ""} onClick={() => toggleBreakeven(p)}
                      onPointerDown={(e) => e.stopPropagation()} title="Flytta SL till entry när TP1 tas">BE</button>
                  )}
                  <button className="x" onClick={() => close(p)} onPointerDown={(e) => e.stopPropagation()} title="Stäng positionen" aria-label="Stäng positionen">✕</button>
                </span>
              )}
              {(l.kind === "tp" || (l.kind === "ptp" && !l.done)) && !l.key.startsWith("new-") && (
                <button className="th-x" onPointerDown={(e) => e.stopPropagation()} onClick={() => (l.kind === "tp" ? removeTp(p) : removeLevel(l))}
                  aria-label="Ta bort" title="Ta bort">✕</button>
              )}
            </div>
            <div className="th-tag num">{fmt(live)}</div>
          </div>
        );
      })}
    </div>
  );
}
