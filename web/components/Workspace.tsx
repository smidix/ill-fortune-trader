"use client";
import { Select } from "./Select";
import dynamic from "next/dynamic";
import { memo, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { GridLayout, useContainerWidth, type Layout, type LayoutItem } from "react-grid-layout";
import { api } from "@/lib/api";
import { num } from "@/lib/format";
import { INDICATORS } from "@/lib/indicators";
import type { Snapshot } from "@/lib/types";
import { AccountPanel } from "./AccountPanel";
import { Flash } from "./Flash";
import { ToolHelp } from "./ToolHelp";
import { IconGrip, IconPlus, IconX } from "./Icons";
import { useSnap, useTick } from "./LiveProvider";
import { OrderTicket } from "./OrderTicket";
import { Positions } from "./Positions";
import { NewsPanel } from "./NewsPanel";
import { Checklist } from "./Checklist";
import { FloatingTicket } from "./FloatingTicket";

// KLineChart needs `window`, so the chart only renders in the browser
const TradeChart = dynamic(() => import("./TradeChart").then((m) => m.TradeChart), { ssr: false });

type PanelType = "chart" | "account" | "ticket" | "positions" | "news" | "checklist";
interface Panel {
  i: string;
  type: PanelType;
  symbol?: string;
  tf?: string;
  indicators?: string[];
  bare?: boolean; // chart only: drawings, indicators, trades, orders, past trades and the ask line hidden
  history?: boolean; // chart only: past trades as B/S circles
}
interface WorkspaceState {
  v: 1;
  panels: Panel[];
  layout: LayoutItem[];
  mobile?: string[]; // phones: the panels' order top to bottom (long-press a header to move one)
}

const TFS = ["M1", "M5", "M15", "M30", "H1", "H4", "D1"];
const TF_LABEL: Record<string, string> = { M1: "1m", M5: "5m", M15: "15m", M30: "30m", H1: "1h", H4: "4h", D1: "D" };
const COLS = 24;
const ROW = 28;
const GAP = 10;
const HEAD = 38;
const TITLES: Record<PanelType, string> = { chart: "Chart", account: "Konto", ticket: "Ny order", positions: "Positioner & ordrar", news: "Nyheter", checklist: "Innan jag handlar" };
const MIN: Record<PanelType, { w: number; h: number }> = { chart: { w: 6, h: 8 }, account: { w: 5, h: 4 }, ticket: { w: 5, h: 8 }, positions: { w: 8, h: 5 }, news: { w: 5, h: 6 }, checklist: { w: 5, h: 5 } };
// these panels size their height to their content: no scrollbar and no empty space
const AUTO_HEIGHT: PanelType[] = ["account", "ticket", "checklist"];

function defaults(symbols: string[]): WorkspaceState {
  const [a, b] = [symbols[0] ?? "XAUUSD", symbols[1] ?? symbols[0] ?? "BTCUSD"];
  return {
    v: 1,
    panels: [
      { i: "chart-1", type: "chart", symbol: a, tf: "M15", indicators: ["VOL"] },
      { i: "chart-2", type: "chart", symbol: b, tf: "M15", indicators: ["VOL"] },
      { i: "account", type: "account" },
      { i: "ticket", type: "ticket" },
      { i: "positions", type: "positions" },
    ],
    layout: [
      { i: "chart-1", x: 0, y: 0, w: 9, h: 17 },
      { i: "chart-2", x: 9, y: 0, w: 9, h: 17 },
      { i: "account", x: 18, y: 0, w: 6, h: 8 },
      { i: "ticket", x: 18, y: 8, w: 6, h: 18 },
      { i: "positions", x: 0, y: 17, w: 18, h: 9 },
    ],
  };
}

const rowsFor = (px: number) => Math.max(1, Math.ceil((px + HEAD + 2 + GAP) / (ROW + GAP)));

function useIsMobile() {
  const [m, setM] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 760px)");
    const on = () => setM(mq.matches);
    on();
    mq.addEventListener("change", on);
    return () => mq.removeEventListener("change", on);
  }, []);
  return m;
}

/** Reports the natural height of its content so the grid can size the panel to fit. */
function Measure({ id, onHeight, children }: { id: string; onHeight: (id: string, px: number) => void; children: ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(() => onHeight(id, el.offsetHeight));
    ro.observe(el);
    return () => ro.disconnect();
  }, [id, onHeight]);
  return <div ref={ref} className="measure">{children}</div>;
}

/** The market has stopped quoting (weekend, holiday, daily break): no new price for 5 minutes. */
const CLOSED_AFTER_MS = 5 * 60_000;
function useMarketClosed(symbol: string) {
  const t = useTick(symbol);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const iv = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(iv);
  }, []);
  const last = t?.time_msc ?? null;
  return { closed: last != null && now - last > CLOSED_AFTER_MS, last };
}
const lastQuote = (ms: number) => new Date(ms).toLocaleString("sv-SE", { weekday: "short", hour: "2-digit", minute: "2-digit" });

/** Live price in a chart header; subscribes to ticks itself so the grid doesn't re-render on every tick. */
function PanelPrice({ symbol }: { symbol: string }) {
  const t = useTick(symbol);
  const { closed, last } = useMarketClosed(symbol);
  if (!t) return null;
  return (
    <>
      <Flash value={t.bid} className={`panel-px ${closed ? "stale" : ""}`}>{num(t.bid)}</Flash>
      {closed && last && <span className="mkt-closed" title={`Inga nya kurser sedan ${lastQuote(last)}`}>Stängd</span>}
    </>
  );
}


const ChartHeader = memo(function ChartHeader({ p, symbols, setPanel, full, onFull }: { p: Panel; symbols: string[]; setPanel: (i: string, patch: Partial<Panel>) => void; full?: boolean; onFull: (i: string | null) => void }) {
  return (
    <>
      <Select className="select select-ghost" value={p.symbol} onChange={(e) => setPanel(p.i, { symbol: e.target.value })} aria-label="Symbol">
        {symbols.map((s) => <option key={s}>{s}</option>)}
      </Select>
      <PanelPrice symbol={p.symbol ?? ""} />
      <Select className="select tf-select" value={p.tf} onChange={(e) => setPanel(p.i, { tf: e.target.value })} aria-label="Tidsram">
        {TFS.map((tf) => <option key={tf} value={tf}>{TF_LABEL[tf]}</option>)}
      </Select>
      <div className="tf-group" role="group" aria-label="Tidsram">
        {TFS.map((tf) => (
          <button key={tf} className={p.tf === tf ? "on" : ""} onClick={() => setPanel(p.i, { tf })}>{TF_LABEL[tf]}</button>
        ))}
      </div>
      <details className="ind-menu">
        <summary title="Indikatorer">ƒx</summary>
        <div className="ind-list">
          {INDICATORS.map((ind) => {
            const on = p.indicators?.includes(ind.name);
            return (
              <label key={ind.name}>
                <input type="checkbox" checked={!!on} onChange={() => setPanel(p.i, { indicators: on ? (p.indicators ?? []).filter((x) => x !== ind.name) : [...(p.indicators ?? []), ind.name] })} />
                {ind.label}
              </label>
            );
          })}
        </div>
      </details>
      <ToolHelp />
      <button type="button" className={`eye-btn ${p.history ? "on" : ""}`} aria-pressed={!!p.history}
        title={p.history ? "Dölj tidigare affärer" : "Visa tidigare affärer – B = köp, S = sälj, klicka på en för detaljer"}
        aria-label={p.history ? "Dölj tidigare affärer" : "Visa tidigare affärer"}
        onClick={() => setPanel(p.i, { history: !p.history })}>
        <svg viewBox="0 0 24 24"><path d="M3.5 12a8.5 8.5 0 1 0 2.5-6M3.5 4v4h4M12 7.5V12l3 2" /></svg>
      </button>
      <button type="button" className={`eye-btn ${p.bare ? "on" : ""}`} aria-pressed={!!p.bare}
        title={p.bare ? "Visa allt på grafen igen" : "Dölj allt – ritningar, indikatorer, affärer och ordrar – bara priset"}
        aria-label={p.bare ? "Visa allt på grafen" : "Dölj allt på grafen"}
        onClick={() => setPanel(p.i, { bare: !p.bare })}>
        {p.bare
          ? <svg viewBox="0 0 24 24"><path d="M3 3l18 18M10.6 6.1A9.9 9.9 0 0 1 12 6c5 0 9 6 9 6a17 17 0 0 1-2.6 3.2M6.5 7.6C4.3 9.2 3 12 3 12s4 6 9 6c1.6 0 3-.4 4.3-1.1M9.9 10a3 3 0 0 0 4.1 4.1" /></svg>
          : <svg viewBox="0 0 24 24"><path d="M3 12s4-6 9-6 9 6 9 6-4 6-9 6-9-6-9-6zM12 9a3 3 0 1 0 0 6a3 3 0 1 0 0-6z" /></svg>}
      </button>
      <button type="button" className={`eye-btn ${full ? "on" : ""}`} title={full ? "Stäng helskärm (Esc)" : "Helskärm"} aria-label={full ? "Stäng helskärm" : "Visa grafen i helskärm"}
        onClick={() => onFull(full ? null : p.i)}>
        {full
          ? <svg viewBox="0 0 24 24"><path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" /></svg>
          : <svg viewBox="0 0 24 24"><path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" /></svg>}
      </button>
    </>
  );
});

function PanelBody({ p, snap, ticketSymbol, setActive }: { p: Panel; snap: Snapshot; ticketSymbol: string; setActive: (s: string) => void }) {
  switch (p.type) {
    case "chart":
      return <TradeChart symbol={p.symbol ?? snap.symbols[0]} timeframe={p.tf ?? "M15"} positions={snap.positions} orders={snap.orders ?? []} plans={snap.tp_plans ?? []} indicators={p.indicators ?? []} bare={!!p.bare} history={!!p.history} />;
    case "account":
      return <AccountPanel snap={snap} />;
    case "ticket":
      return <OrderTicket snap={snap} symbol={ticketSymbol} onSymbol={setActive} />;
    case "positions":
      return <Positions positions={snap.positions} orders={snap.orders ?? []} plans={snap.tp_plans ?? []} />;
    case "news":
      return <NewsPanel />;
    case "checklist":
      return <Checklist snap={snap} />;
  }
}

export function Workspace() {
  const { snap } = useSnap();
  const [ws, setWs] = useState<WorkspaceState | null>(null);
  const [active, setActive] = useState<string | null>(null);
  const [menu, setMenu] = useState(false);
  const [autoH, setAutoH] = useState<Record<string, number>>({});
  const [full, setFull] = useState<string | null>(null); // the chart shown in full screen
  const stackRef = useRef<HTMLDivElement>(null);
  const [lifted, setLifted] = useState<string | null>(null); // phones: the panel being moved
  const { width, containerRef, mounted } = useContainerWidth();
  const mobile = useIsMobile();
  const saveTimer = useRef<ReturnType<typeof setTimeout>>(undefined);
  const symbols = useMemo(() => snap?.symbols ?? [], [snap?.symbols.join(",")]); // eslint-disable-line react-hooks/exhaustive-deps

  // load saved workspace (server-side, so it follows you between devices)
  useEffect(() => {
    if (!snap || ws) return;
    api<{ value: WorkspaceState | null }>("/api/settings?key=workspace")
      .then(({ value }) => setWs(value?.v === 1 && value.panels?.length ? value : defaults(snap.symbols)))
      .catch(() => setWs(defaults(snap.symbols)));
  }, [snap, ws]);

  const persist = useCallback((next: WorkspaceState) => {
    clearTimeout(saveTimer.current);
    saveTimer.current = setTimeout(() => {
      api("/api/settings", { method: "PUT", body: JSON.stringify({ key: "workspace", value: next }) }).catch(() => {});
    }, 700);
  }, []);
  const update = useCallback(
    (fn: (w: WorkspaceState) => WorkspaceState) =>
      setWs((cur) => {
        if (!cur) return cur;
        const next = fn(cur);
        persist(next);
        return next;
      }),
    [persist],
  );

  // Only commit the layout when a drag/resize ends: no React work while the panel moves
  const commit = useCallback(
    (layout: Layout) => update((w) => ({ ...w, layout: layout.map(({ i, x, y, w: ww, h }) => ({ i, x, y, w: ww, h })) })),
    [update],
  );
  // charts pause redrawing while a panel moves (see TradeChart), then catch up and re-measure
  const dragOn = useCallback(() => document.body.classList.add("ws-dragging"), []);
  // react-grid-layout 2.x only re-renders the dragged panel when it crosses into a new grid cell (its memo
  // ignores the free drag position), so the panel jumped cell by cell. Move it with the pointer ourselves,
  // using the same maths as the library so its own re-renders land on the same spot.
  const dragFrom = useRef<{ p: number[]; left: number; top: number } | null>(null);
  const pointer = (e: Event | null, el: HTMLElement) => {
    const parent = el.offsetParent as HTMLElement | null;
    if (!e || !parent) return null;
    const t = "touches" in e ? ((e as TouchEvent).touches[0] ?? (e as TouchEvent).changedTouches[0]) : (e as MouseEvent);
    if (!t) return null;
    const r = parent.getBoundingClientRect();
    return [t.clientX + parent.scrollLeft - r.left, t.clientY + parent.scrollTop - r.top];
  };
  const onDragStart = useCallback((...a: unknown[]) => {
    dragOn();
    const [e, el] = [a[4] as Event | null, a[5] as HTMLElement | undefined];
    const p = el && pointer(e, el);
    if (!el || !p) return (dragFrom.current = null);
    const r = el.getBoundingClientRect();
    const pr = (el.offsetParent as HTMLElement).getBoundingClientRect();
    const parent = el.offsetParent as HTMLElement;
    dragFrom.current = { p, left: r.left - pr.left + parent.scrollLeft, top: r.top - pr.top + parent.scrollTop };
  }, [dragOn]);
  const onDrag = useCallback((...a: unknown[]) => {
    const [e, el, f] = [a[4] as Event | null, a[5] as HTMLElement | undefined, dragFrom.current];
    const p = el && f && pointer(e, el);
    if (!el || !f || !p) return;
    el.style.transform = `translate(${f.left + p[0] - f.p[0]}px, ${f.top + p[1] - f.p[1]}px)`;
  }, []);
  // same for resizing: the frame follows the pointer, the placeholder shows the cell size it will snap to
  const sizeFrom = useRef<{ p: number[]; w: number; h: number; left: number; minW: number; minH: number; dir: string } | null>(null);
  const px = (n: number, col: number) => n * col + Math.max(0, n - 1) * GAP;
  const onResizeStart = useCallback((...a: unknown[]) => {
    dragOn();
    const [item, e, handle] = [a[1] as LayoutItem | undefined, a[4] as Event | null, a[5] as HTMLElement | undefined];
    const el = handle?.closest(".react-grid-item") as HTMLElement | null;
    const p = el && pointer(e, el);
    if (!el || !p || !item) return (sizeFrom.current = null);
    const col = (width - 2 * 16 - GAP * (COLS - 1)) / COLS;
    const dir = [...(handle?.classList ?? [])].find((c) => c.startsWith("react-resizable-handle-"))?.slice(23) ?? "se";
    sizeFrom.current = { p, w: el.offsetWidth, h: el.offsetHeight, left: el.offsetLeft + (new DOMMatrixReadOnly(getComputedStyle(el).transform).m41 || 0),
      minW: px(item.minW ?? 1, col), minH: px(item.minH ?? 1, ROW), dir };
  }, [dragOn, width]);
  const onResize = useCallback((...a: unknown[]) => {
    const [e, handle, f] = [a[4] as Event | null, a[5] as HTMLElement | undefined, sizeFrom.current];
    const el = handle?.closest(".react-grid-item") as HTMLElement | null;
    const p = el && f && pointer(e, el);
    if (!el || !f || !p) return;
    if (f.dir.includes("e")) el.style.width = `${Math.min(width - 16 - f.left, Math.max(f.minW, f.w + p[0] - f.p[0]))}px`;
    if (f.dir.includes("s")) el.style.height = `${Math.max(f.minH, f.h + p[1] - f.p[1])}px`;
  }, [width]);
  const dragOff = useCallback(() => {
    document.body.classList.remove("ws-dragging");
    window.dispatchEvent(new Event("ws-drag-end")); // live data catches up
    requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  }, []);
  const setPanel = useCallback((i: string, patch: Partial<Panel>) => update((w) => ({ ...w, panels: w.panels.map((p) => (p.i === i ? { ...p, ...patch } : p)) })), [update]);
  const removePanel = (i: string) => update((w) => ({ ...w, panels: w.panels.filter((p) => p.i !== i), layout: w.layout.filter((l) => l.i !== i) }));
  const onHeight = useCallback((id: string, px: number) => setAutoH((h) => (h[id] === rowsFor(px) ? h : { ...h, [id]: rowsFor(px) })), []);
  const addPanel = (type: PanelType) => {
    setMenu(false);
    update((w) => {
      if (type !== "chart" && w.panels.some((p) => p.type === type)) return w; // one of each, except charts
      const i = type === "chart" ? `chart-${Date.now().toString(36)}` : type;
      const y = Math.max(0, ...w.layout.map((l) => l.y + l.h));
      const size = { chart: { w: 9, h: 16 }, account: { w: 6, h: 8 }, ticket: { w: 6, h: 18 }, positions: { w: 18, h: 9 }, news: { w: 6, h: 12 }, checklist: { w: 6, h: 9 } }[type];
      return {
        ...w,
        panels: [...w.panels, { i, type, ...(type === "chart" ? { symbol: symbols[0], tf: "M15", indicators: ["VOL"] } : {}) }],
        layout: [...w.layout, { i, x: 0, y, ...size }],
      };
    });
  };
  const reset = () => {
    if (!snap || !window.confirm("Återställ arbetsytan till standardlayouten?")) return;
    setMenu(false);
    const d = defaults(snap.symbols);
    setWs(d);
    persist(d);
  };

  // full screen: Esc closes it, and it closes if that chart is removed
  useEffect(() => {
    if (!full) return;
    const key = (e: KeyboardEvent) => e.key === "Escape" && setFull(null);
    window.addEventListener("keydown", key);
    document.body.classList.add("chart-full");
    return () => {
      window.removeEventListener("keydown", key);
      document.body.classList.remove("chart-full");
    };
  }, [full]);
  useEffect(() => {
    if (full && ws && !ws.panels.some((p) => p.i === full)) setFull(null);
  }, [full, ws]);

  /** Phones: hold a panel's header still for a moment, then drag it up or down; the others make room. */
  const holdToMove = (id: string, e: React.PointerEvent) => {
    if (e.pointerType === "mouse" && e.button !== 0) return;
    if ((e.target as HTMLElement).closest("button, select, summary, input, a, label, details, .select, .tf-group")) return;
    const stack = stackRef.current;
    const main = stack?.closest(".main") as HTMLElement | null;
    if (!stack || !main) return;
    const touch = e.pointerType !== "mouse";
    const sx = e.clientX, sy = e.clientY;
    let y = sy, live = false, raf = 0;
    let els: HTMLElement[] = [], tops: number[] = [], hs: number[] = [], k = -1, scroll0 = 0, target = -1;
    const gap = parseFloat(getComputedStyle(stack).rowGap) || 14;
    const at = (ev: Event) => {
      const t = "touches" in ev ? ((ev as TouchEvent).touches[0] ?? (ev as TouchEvent).changedTouches[0]) : (ev as PointerEvent);
      return t ? { x: t.clientX, y: t.clientY } : null;
    };
    const place = () => {
      const dy = y - sy + main.scrollTop - scroll0;
      els[k].style.transform = `translateY(${dy}px) scale(1.02)`;
      const mid = tops[k] + hs[k] / 2 + dy;
      target = els.filter((_, j) => j !== k && tops[j] + hs[j] / 2 < mid).length;
      els.forEach((el, j) => {
        if (j === k) return;
        const shift = j < k && j >= target ? hs[k] + gap : j > k && j <= target ? -(hs[k] + gap) : 0;
        el.style.transform = shift ? `translateY(${shift}px)` : "";
      });
    };
    const edge = () => { // scroll the page when the panel is held near the top or bottom
      const top = 90, bottom = window.innerHeight - 140;
      const v = y < top ? -Math.min(14, (top - y) / 4) : y > bottom ? Math.min(14, (y - bottom) / 4) : 0;
      if (v) { main.scrollTop += v; place(); }
      raf = requestAnimationFrame(edge);
    };
    const start = () => {
      els = [...stack.children] as HTMLElement[];
      k = els.findIndex((el) => el.dataset.id === id);
      if (k < 0) return stop();
      live = true;
      tops = els.map((el) => el.offsetTop);
      hs = els.map((el) => el.offsetHeight);
      scroll0 = main.scrollTop;
      target = k;
      setLifted(id);
      document.body.classList.add("panel-moving");
      navigator.vibrate?.(12);
      place();
      raf = requestAnimationFrame(edge);
    };
    const timer = setTimeout(start, 380);
    const move = (ev: Event) => {
      const p = at(ev);
      if (!p) return;
      if (!live) {
        if (Math.hypot(p.x - sx, p.y - sy) > 8) stop(); // a scroll or a swipe, not a hold
        return;
      }
      if (ev.cancelable) ev.preventDefault(); // no page scroll while a panel is held
      y = p.y;
      place();
    };
    const end = () => {
      if (live && target >= 0 && target !== k) {
        const ids = els.map((el) => el.dataset.id as string);
        const [moved] = ids.splice(k, 1);
        ids.splice(target, 0, moved);
        update((w) => ({ ...w, mobile: ids }));
      }
      stop();
    };
    function stop() {
      clearTimeout(timer);
      cancelAnimationFrame(raf);
      els.forEach((el) => (el.style.transform = ""));
      if (live) {
        setLifted(null);
        document.body.classList.remove("panel-moving");
      }
      live = false;
      window.removeEventListener(touch ? "touchmove" : "pointermove", move);
      window.removeEventListener(touch ? "touchend" : "pointerup", end);
      window.removeEventListener(touch ? "touchcancel" : "pointercancel", stop);
    }
    window.addEventListener(touch ? "touchmove" : "pointermove", move, { passive: false });
    window.addEventListener(touch ? "touchend" : "pointerup", end);
    window.addEventListener(touch ? "touchcancel" : "pointercancel", stop);
  };

  // Narrow window: a stacked layout so panels never get too thin (the saved layout is kept for wide screens)
  const compact = width < 1100;
  const layout = useMemo<LayoutItem[]>(() => {
    if (!ws) return [];
    if (compact) {
      let y = 0;
      const out: LayoutItem[] = [];
      const charts = ws.panels.filter((p) => p.type === "chart");
      charts.forEach((p, n) => {
        const half = charts.length > 1 && width >= 900;
        out.push({ i: p.i, x: half ? (n % 2) * 12 : 0, y, w: half ? 12 : 24, h: 15, static: true });
        if (!half || n % 2 === 1 || n === charts.length - 1) y += 15;
      });
      const side = ws.panels.filter((p) => p.type === "account" || p.type === "ticket" || p.type === "checklist");
      // side panels two by two (account | ticket, then the checklist), each row as tall as its tallest
      for (let n = 0; n < side.length; n += 2) {
        const row = side.slice(n, n + 2);
        row.forEach((p, k) => out.push({ i: p.i, x: row.length > 1 ? k * 12 : 0, y, w: row.length > 1 ? 12 : 24, h: autoH[p.i] ?? 12, static: true }));
        y += Math.max(0, ...row.map((p) => autoH[p.i] ?? 12));
      }
      ws.panels.filter((p) => p.type === "positions").forEach((p) => out.push({ i: p.i, x: 0, y, w: 24, h: 9, static: true }));
      ws.panels.filter((p) => p.type === "news").forEach((p) => out.push({ i: p.i, x: 0, y: y + 9, w: 24, h: 12, static: true }));
      return out;
    }
    return ws.layout.map((l) => {
      const t = ws.panels.find((p) => p.i === l.i)?.type ?? "chart";
      const auto = AUTO_HEIGHT.includes(t) ? autoH[l.i] : undefined;
      return auto
        ? { ...l, h: auto, minH: auto, maxH: auto, minW: MIN[t].w, resizeHandles: ["e"] }
        : { ...l, minW: MIN[t].w, minH: MIN[t].h, resizeHandles: ["se", "e", "s"] };
    });
  }, [ws, autoH, compact, width]);

  if (!snap || !ws) {
    return (
      <div className="workspace-root" ref={containerRef}>
        <div className="content"><div className="empty">Ansluter till servern…</div></div>
      </div>
    );
  }

  const charts = ws.panels.filter((p) => p.type === "chart");
  const ticketSymbol = active ?? charts[0]?.symbol ?? snap.symbols[0];
  const head = (p: Panel) => (p.type === "chart" ? <ChartHeader p={p} symbols={symbols} setPanel={setPanel} full={full === p.i} onFull={setFull} /> : <span className="panel-title">{TITLES[p.type]}</span>);
  const body = (p: Panel) => {
    if (p.i === full) return <div className="full-placeholder">Visas i helskärm</div>;
    const b = <PanelBody p={p} snap={snap} ticketSymbol={ticketSymbol} setActive={setActive} />;
    return AUTO_HEIGHT.includes(p.type) && !mobile ? <Measure id={p.i} onHeight={onHeight}>{b}</Measure> : b;
  };

  // phones: the saved order first, panels it doesn't know (new ones) after, in their usual order
  const stacked = [...charts.slice(0, 1), ...ws.panels.filter((p) => p.type !== "chart")];
  const rank = (p: Panel) => { const n = ws.mobile?.indexOf(p.i) ?? -1; return n < 0 ? 1000 + stacked.indexOf(p) : n; };
  stacked.sort((a, b) => rank(a) - rank(b));
  const fullPanel = full ? ws.panels.find((p) => p.i === full) : undefined;

  return (
    <div className="workspace-root" ref={containerRef}>
      {fullPanel && createPortal(
        <div className="panel chart chart-full-view" role="dialog" aria-label="Graf i helskärm">
          <div className="panel-head"><ChartHeader p={fullPanel} symbols={symbols} setPanel={setPanel} full onFull={setFull} /></div>
          <div className="panel-body"><PanelBody p={fullPanel} snap={snap} ticketSymbol={ticketSymbol} setActive={setActive} /></div>
          <FloatingTicket snap={snap} symbol={fullPanel.symbol ?? ticketSymbol} onSymbol={setActive} />
        </div>,
        document.body,
      )}
      <div className="toolbar">
        <h1>Trading</h1>
        <span className="spacer" />
        <div className="add-menu">
          <button className="btn btn-sm" onClick={() => setMenu((m) => !m)}><IconPlus size={14} /> Lägg till ruta</button>
          {menu && (
            <>
              <div className="click-away" onClick={() => setMenu(false)} />
              <div className="menu-pop">
                {(["chart", "account", "ticket", "positions", "news", "checklist"] as PanelType[]).map((t) => (
                  <button key={t} disabled={t !== "chart" && ws.panels.some((p) => p.type === t)} onClick={() => addPanel(t)}>{TITLES[t]}</button>
                ))}
                <hr />
                <button onClick={reset}>Återställ layout</button>
              </div>
            </>
          )}
        </div>
      </div>
      {mobile ? (
        <div className="content stack" ref={stackRef}>
          {stacked.map((p) => (
            <div key={p.i} data-id={p.i} className={`panel ${p.type} mobile ${lifted === p.i ? "lifted" : ""}`}>
              <div className="panel-head" onPointerDown={(e) => holdToMove(p.i, e)} title="Håll in för att flytta rutan">{head(p)}</div>
              <div className="panel-body">{body(p)}</div>
            </div>
          ))}
        </div>
      ) : (
        <div className="workspace">
          {mounted && (
            <GridLayout
              width={width}
              layout={layout}
              gridConfig={{ cols: COLS, rowHeight: ROW, margin: [GAP, GAP], containerPadding: [16, 14] }}
              dragConfig={{ handle: ".panel-drag", threshold: 0 }}
              onDragStart={onDragStart}
              onDrag={onDrag}
              onResizeStart={onResizeStart}
              onResize={onResize}
              onDragStop={(l: Layout) => { dragFrom.current = null; dragOff(); if (!compact) commit(l); }}
              onResizeStop={(l: Layout) => { sizeFrom.current = null; dragOff(); if (!compact) commit(l); }}
            >
              {ws.panels.map((p) => (
                <div key={p.i} className={`panel ${p.type}`} onMouseDown={() => p.type === "chart" && p.symbol && setActive(p.symbol)}>
                  <div className="panel-head">
                    <span className="panel-drag" title="Dra för att flytta"><IconGrip /></span>
                    {head(p)}
                    <span className="spacer panel-drag" />
                    <button className="icon-btn" onClick={() => removePanel(p.i)} title="Stäng ruta" aria-label="Stäng ruta"><IconX /></button>
                  </div>
                  <div className="panel-body">{body(p)}</div>
                </div>
              ))}
            </GridLayout>
          )}
        </div>
      )}
    </div>
  );
}
