"use client";
import { useHoverName } from "./Help";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { dispose, init, type Chart, type DeepPartial, type KLineData, type Overlay, type Styles } from "klinecharts";
import { api, bridge } from "@/lib/api";
import { setFocusedPosition, useFocusedPosition } from "@/lib/focus";
import { DRAW_TOOLS, registerChartOverlays, type TradeLineData, type TradeMarkData } from "@/lib/chart-overlays";
import { num, time as fmtTime, usd } from "@/lib/format";
import { INDICATORS } from "@/lib/indicators";
import type { Candle, Drawing, PendingOrder, Position, TPPlan, Trade } from "@/lib/types";
import { useSnap } from "./LiveProvider";
import { AskLine } from "./AskLine";
import { TradeHandles } from "./TradeHandles";

const TF: Record<string, { ms: number; period: { type: "minute" | "hour" | "day"; span: number } }> = {
  M1: { ms: 60e3, period: { type: "minute", span: 1 } },
  M5: { ms: 300e3, period: { type: "minute", span: 5 } },
  M15: { ms: 900e3, period: { type: "minute", span: 15 } },
  M30: { ms: 1800e3, period: { type: "minute", span: 30 } },
  H1: { ms: 3600e3, period: { type: "hour", span: 1 } },
  H4: { ms: 14400e3, period: { type: "hour", span: 4 } },
  D1: { ms: 86400e3, period: { type: "day", span: 1 } },
};
const PAGE = 600;
const MAIN_PANE = "candle_pane";

const css = (n: string) => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
const toK = (c: Candle): KLineData => ({ timestamp: c.time * 1000, open: c.open, high: c.high, low: c.low, close: c.close, volume: c.volume });

// compact chart (legends on touch only, drawing tools behind a button): phone-sized window or a very narrow panel
const isCompact = (el: HTMLElement | null) => window.innerWidth <= 760 || (el?.parentElement?.clientWidth ?? 1000) < 340;

/** 0..1 perceived brightness of a CSS colour (hex or rgb[a]); unknown -> 0 (treated as dark). */
function luminance(c: string): number {
  let r = 0, g = 0, b = 0;
  const hex = c.trim().match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (hex) {
    const h = hex[1].length === 3 ? hex[1].split("").map((x) => x + x).join("") : hex[1];
    [r, g, b] = [0, 2, 4].map((i) => parseInt(h.slice(i, i + 2), 16));
  } else {
    const m = c.match(/rgba?\(([^)]+)\)/);
    if (m) [r, g, b] = m[1].split(",").map((x) => parseFloat(x));
  }
  return (0.299 * r + 0.587 * g + 0.114 * b) / 255;
}
/** Text that stays readable on the given label colours (white labels in the monochrome preset need dark text). */
const textOn = (...bg: string[]) => (Math.max(...bg.map(luminance)) > 0.6 ? "#111214" : "#ffffff");

const HLINE_FEATURE = "add-hline";

function theme(narrow = false): DeepPartial<Styles> {
  const up = css("--candle-up") || css("--up"), down = css("--candle-down") || css("--down"), grid = css("--grid"), text = css("--text-2"), sep = css("--sep"), acc = css("--accent");
  const label = { color: "#fff", backgroundColor: css("--crosshair-label"), borderColor: css("--crosshair-label"), size: 11, paddingLeft: 6, paddingRight: 6, paddingTop: 3, paddingBottom: 3, borderRadius: 3 };
  return {
    grid: { horizontal: { color: grid }, vertical: { color: grid } },
    candle: {
      bar: { upColor: up, downColor: down, noChangeColor: text, upBorderColor: up, downBorderColor: down, upWickColor: up, downWickColor: down },
      priceMark: {
        high: { color: text }, low: { color: text },
        last: { upColor: up, downColor: down, line: { style: "dashed", dashedValue: [3, 3], size: 1 }, text: { borderRadius: 3, size: 11, color: textOn(up, down) } },
      },
      // legends only while pointing at the chart on narrow charts, so they never cover candles and price marks
      tooltip: { showRule: narrow ? "follow_cross" : "always", title: { show: false }, legend: { color: text, size: 11 } },
    },
    indicator: { tooltip: { showRule: "follow_cross", legend: { color: text, size: 11 } } },
    xAxis: { axisLine: { color: sep }, tickLine: { color: sep }, tickText: { color: text, size: 11 } },
    yAxis: { axisLine: { color: sep }, tickLine: { color: sep }, tickText: { color: text, size: 11 } },
    separator: { color: sep },
    crosshair: {
      horizontal: {
        line: { color: text, style: "dashed", dashedValue: [4, 3] }, text: label,
        // a "+" next to the price label on the right edge: click = horizontal line at that price (like TradingView)
        // a round button in the price label's colour, right up against the label
        // (drawn as text: KLineChart only rounds the background of text features)
        features: [{
          id: HLINE_FEATURE, position: "right", type: "icon_font", size: 15, borderRadius: 9,
          marginLeft: 0, marginTop: 0, marginRight: 1, marginBottom: 0, paddingLeft: 4, paddingTop: 1, paddingRight: 4, paddingBottom: 1,
          color: "#fff", activeColor: "#fff", backgroundColor: css("--crosshair-label"), activeBackgroundColor: acc,
          content: { family: "-apple-system, system-ui, sans-serif", code: "+" },
        }],
      },
      vertical: { line: { color: text, style: "dashed", dashedValue: [4, 3] }, text: label },
    },
    overlay: {
      line: { color: acc }, polygon: { color: "rgba(41,151,255,0.12)", borderColor: acc },
      point: { color: acc, borderColor: "rgba(41,151,255,0.35)", activeColor: acc, activeBorderColor: "rgba(41,151,255,0.35)" },
      text: { color: acc }, rectText: { backgroundColor: acc, borderColor: acc, color: textOn(acc) },
    },
  };
}

// two-point line tools that Shift keeps horizontal
const LEVEL_TOOLS = new Set(["segment", "arrow", "rayLine", "straightLine"]);
const POSITION_TOOLS = new Set(["longPosition", "shortPosition"]);

interface Props {
  symbol: string;
  timeframe: string;
  positions: Position[];
  orders: PendingOrder[];
  indicators: string[];
  plans?: TPPlan[];
  bare?: boolean; // only the candles: drawings, indicators, trades, orders, past trades and the ask line hidden (the eye)
  history?: boolean; // past trades as B/S circles (the button next to the eye)
}

const HISTORY_DAYS = 120;

/** "1 h 33 min", "2 d 4 h", "45 s" */
function span(sec: number): string {
  const s = Math.max(0, Math.round(sec));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), h = Math.floor(m / 60), d = Math.floor(h / 24);
  if (d) return `${d} d ${h % 24} h`;
  if (h) return `${h} h ${m % 60} min`;
  return `${m} min`;
}

export function TradeChart({ symbol, timeframe, positions, orders, indicators, plans = [], bare = false, history = false }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const chartRef = useRef<Chart | null>(null);
  const pushBar = useRef<((k: KLineData) => void) | null>(null);
  const loadGen = useRef(0);
  const selected = useRef<string | null>(null);
  const hovering = useRef(false);
  const [tool, setTool] = useState<string | null>(null);
  const [magnet, setMagnet] = useState(false);
  const [ready, setReady] = useState(0);
  const [narrow, setNarrow] = useState(false);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [dataVer, setDataVer] = useState(0); // older bars loaded: past-trade circles are placed again
  const [trades, setTrades] = useState<Trade[]>([]);
  const [picked, setPicked] = useState<number | null>(null);
  const markHit = useRef(false);
  const downAt = useRef<{ x: number; y: number } | null>(null);
  const hover = useHoverName();
  const { onTick, epoch } = useSnap();
  // a position picked in Positioner & ordrar: only its lines on this chart (if it is this symbol's)
  const focus = useFocusedPosition();
  const focusHere = focus != null && positions.some((p) => p.ticket === focus && p.symbol === symbol);
  const shown = useMemo(() => (focusHere ? positions.filter((p) => p.ticket === focus) : positions), [positions, focus, focusHere]);
  const bareRef = useRef(bare);
  bareRef.current = bare;
  // set while the chart's drawings are cleared to load another symbol's: that is no delete (KLineChart calls
  // onRemoved for each, and they used to be deleted on the server - switching symbol lost the old one's drawings)
  const unloading = useRef(false);

  // ---- drawings persistence --------------------------------------------------
  const save = useCallback(
    (o: Overlay) => {
      if (o.groupId !== "drawings") return;
      const d: Drawing = {
        id: o.id, symbol, name: o.name,
        points: o.points.filter((p) => p.timestamp !== undefined && p.value !== undefined).map((p) => ({ timestamp: p.timestamp!, value: p.value! })),
        styles: o.styles ?? null, extendData: o.extendData ?? null,
      };
      if (d.points.length) api("/api/drawings", { method: "PUT", body: JSON.stringify(d) }).catch(() => {});
    },
    [symbol],
  );
  // Shift while drawing (or dragging a point of) a line keeps it horizontal, like TradingView
  const shiftDown = useRef(false);
  useEffect(() => {
    const on = (e: KeyboardEvent) => { shiftDown.current = e.shiftKey; };
    const off = () => { shiftDown.current = false; };
    window.addEventListener("keydown", on);
    window.addEventListener("keyup", on);
    window.addEventListener("blur", off);
    return () => { window.removeEventListener("keydown", on); window.removeEventListener("keyup", on); window.removeEventListener("blur", off); };
  }, []);
  const level = useCallback((overlay: Overlay, moved?: number) => {
    if (!shiftDown.current || !LEVEL_TOOLS.has(overlay.name) || overlay.points.length < 2) return;
    const pts = overlay.points;
    // the point being moved follows the other one; while drawing that is the last point
    const i = moved ?? pts.length - 1;
    const anchor = pts[i === 0 ? 1 : 0]?.value;
    if (anchor === undefined || pts[i]?.value === anchor) return;
    // in place: the overlay is the chart's own object (overrideOverlay in the middle of drawing breaks the drawing)
    pts[i].value = anchor;
  }, []);
  const positionStop = (overlay: Overlay) => {
    if (!POSITION_TOOLS.has(overlay.name) || overlay.points.length !== 2) return;
    const [e, t] = overlay.points;
    if (e.value === undefined || t.value === undefined) return;
    const d = Math.abs(t.value - e.value) * (overlay.name === "longPosition" ? 1 : -1);
    t.value = e.value + d; // the target the tool's way, as drawn
    overlay.points.push({ ...t, value: e.value - d }); // in place, like level()
  };
  // Dragging a position tool. Target and stop handles only change the price (the box keeps its width); the grip
  // on the right edge only changes the width (the chart moved the whole tool - put it back first). Target and stop
  // share the right edge.
  const posStart = useRef<Overlay["points"] | null>(null);
  const positionDrag = (overlay: Overlay, key: string, x?: number) => {
    const start = posStart.current;
    if (!POSITION_TOOLS.has(overlay.name) || overlay.points.length < 3 || !start || start.length < 3) return;
    const m = /point_(\d+)/.exec(key);
    if (m && (m[1] === "1" || m[1] === "2")) {
      const p = overlay.points[Number(m[1])];
      p.timestamp = start[1].timestamp;
      p.dataIndex = start[1].dataIndex;
      return;
    }
    if (key !== "width" || x === undefined) return;
    overlay.points = start.map((p) => ({ ...p }));
    const conv = chartRef.current?.convertFromPixel([{ x }], { paneId: "candle_pane" });
    const at = Array.isArray(conv) ? conv[0] : conv;
    const ts = at?.timestamp, left = overlay.points[0].timestamp;
    if (ts === undefined || left === undefined || ts <= left) return;
    for (const i of [1, 2]) { overlay.points[i].timestamp = ts; overlay.points[i].dataIndex = at?.dataIndex; }
  };
  const handlers = useCallback(
    () => ({
      groupId: "drawings",
      onDrawing: ({ overlay }: { overlay: Overlay }) => { level(overlay); return false; },
      onPressedMoveStart: ({ overlay }: { overlay: Overlay }) => {
        posStart.current = POSITION_TOOLS.has(overlay.name) ? overlay.points.map((p) => ({ ...p })) : null;
      },
      onPressedMoving: ({ overlay, figure, x }: { overlay: Overlay; figure?: { key?: string }; x?: number }) => {
        const m = /point_(\d+)/.exec(figure?.key ?? "");
        if (m) level(overlay, Number(m[1]));
        positionDrag(overlay, figure?.key ?? "", x);
        return false;
      },
      onDrawEnd: ({ overlay }: { overlay: Overlay }) => {
        level(overlay);
        positionStop(overlay);
        if (overlay.name === "simpleAnnotation") {
          const text = window.prompt("Text för anteckningen", "");
          if (text) chartRef.current?.overrideOverlay({ id: overlay.id, extendData: text });
          overlay.extendData = text || overlay.extendData;
        }
        save(overlay);
        setTool(null);
      },
      onPressedMoveEnd: ({ overlay }: { overlay: Overlay }) => save(overlay),
      onRemoved: ({ overlay }: { overlay: Overlay }) => {
        if (overlay.groupId === "drawings" && !unloading.current) api(`/api/drawings?id=${encodeURIComponent(overlay.id)}`, { method: "DELETE" }).catch(() => {});
      },
      onSelected: ({ overlay }: { overlay: Overlay }) => { selected.current = overlay.id; },
      onDeselected: () => { selected.current = null; },
    }),
    [save, level],
  );
  // the position tools: the stop starts mirrored to the target (1:1); target and stop share the box's right edge

  // ---- create chart once -----------------------------------------------------
  useEffect(() => {
    registerChartOverlays();
    if (!box.current) return;
    let isNarrow = isCompact(box.current);
    setNarrow(isNarrow);
    const c = init(box.current, { styles: theme(isNarrow) });
    if (!c) return;
    chartRef.current = c;
    c.setBarSpace(8); // = DEFAULT_BAR_SPACE (reset view)
    let raf = 0;
    const el = box.current;
    const ro = new ResizeObserver(() => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        if (document.body.classList.contains("ws-dragging")) return; // resized once when the drag ends
        const n = isCompact(el);
        if (n !== isNarrow) {
          isNarrow = n;
          setNarrow(n);
          c.setStyles(theme(n));
        }
        c.resize();
      });
    });
    ro.observe(box.current);
    const onWinResize = () => requestAnimationFrame(() => c.resize()); // e.g. after a panel drag/resize ends
    window.addEventListener("resize", onWinResize);
    const mq = window.matchMedia("(prefers-color-scheme: dark)");
    const onScheme = () => c.setStyles(theme(isNarrow));
    mq.addEventListener("change", onScheme);
    window.addEventListener("appearance", onScheme); // candle colours changed in Inställningar
    const onKey = (e: KeyboardEvent) => {
      if (!hovering.current || !selected.current) return;
      if (e.key === "Delete" || e.key === "Backspace") {
        c.removeOverlay({ id: selected.current });
        selected.current = null;
      }
      if (e.key === "Escape") setTool(null);
    };
    window.addEventListener("keydown", onKey);
    // KLineChart zooms the price axis the "wrong" way for most people (scrolling down stretched the prices out).
    // Over the price axis, flip the wheel: scroll down = prices squeezed together (more range visible).
    const flipped = new WeakSet<Event>();
    const onWheel = (e: WheelEvent) => {
      if (flipped.has(e) || !e.deltaY) return;
      const y = c.getSize("candle_pane", "yAxis");
      if (!y) return;
      const x = e.clientX - el.getBoundingClientRect().left;
      if (x < y.left || x > y.left + y.width) return;
      e.stopImmediatePropagation();
      e.preventDefault();
      const ev = new WheelEvent("wheel", { deltaX: e.deltaX, deltaY: -e.deltaY, deltaMode: e.deltaMode, clientX: e.clientX,
        clientY: e.clientY, screenX: e.screenX, screenY: e.screenY, ctrlKey: e.ctrlKey, shiftKey: e.shiftKey, bubbles: true, cancelable: true });
      flipped.add(ev);
      e.target?.dispatchEvent(ev);
    };
    el.addEventListener("wheel", onWheel, { capture: true, passive: false });
    setReady((n) => n + 1);
    return () => {
      el.removeEventListener("wheel", onWheel, { capture: true });
      ro.disconnect();
      cancelAnimationFrame(raf);
      mq.removeEventListener("change", onScheme);
      window.removeEventListener("appearance", onScheme);
      window.removeEventListener("resize", onWinResize);
      window.removeEventListener("keydown", onKey);
      dispose(c);
      chartRef.current = null;
    };
  }, []);

  // ---- "+" on the price label: a horizontal line at that price, saved like any drawing -------------------
  useEffect(() => {
    const c = chartRef.current;
    if (!c) return;
    const onFeature = (data?: unknown) => {
      const { crosshair, feature } = (data ?? {}) as { crosshair?: { x?: number; y?: number }; feature?: { id?: string } };
      if (feature?.id !== HLINE_FEATURE || crosshair?.y == null) return;
      const pt = c.convertFromPixel([{ x: crosshair.x ?? 0, y: crosshair.y }], { paneId: "candle_pane" }) as { value?: number; timestamp?: number }[];
      const value = pt[0]?.value;
      if (value == null) return;
      // the "+" sits at the right edge, usually past the last bar: a point there has no bar, and KLineChart then
      // draws nothing - anchor the line on a real bar (it is horizontal, so which one doesn't matter)
      const bars = c.getDataList();
      const last = bars[bars.length - 1]?.timestamp;
      const ts = Math.min(pt[0]?.timestamp ?? last ?? Date.now(), last ?? Infinity);
      const id = c.createOverlay({ name: "horizontalStraightLine", ...handlers(), points: [{ value, timestamp: ts }],
        visible: !bareRef.current });
      const made = typeof id === "string" ? c.getOverlays({ id })[0] : null;
      if (made) save(made); // created complete, so onDrawEnd never fires
    };
    c.subscribeAction("onCrosshairFeatureClick", onFeature);
    return () => c.unsubscribeAction("onCrosshairFeatureClick", onFeature);
  }, [handlers, save, ready]);

  // ---- data: symbol / timeframe, history paging, live bars ----------------------
  useEffect(() => {
    const c = chartRef.current;
    if (!c) return;
    const tf = TF[timeframe] ?? TF.M5;
    // A page still loading when the symbol or timeframe changes belongs to the old chart: dropped, never added
    // (it used to be prepended to the new data - a block of newer bars of another timeframe on the left)
    const gen = ++loadGen.current;
    c.setDataLoader({
      getBars: async ({ type, timestamp, callback }) => {
        try {
          if (type === "init") {
            const cs = await bridge<Candle[]>(`candles?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&count=${PAGE}`);
            if (gen !== loadGen.current) return;
            callback(cs.map(toK), { forward: cs.length >= PAGE / 2, backward: false });
            setDataVer((v) => v + 1);
          } else if (type === "forward" && timestamp) {
            // older bars, to the left
            const cs = await bridge<Candle[]>(`candles?symbol=${encodeURIComponent(symbol)}&timeframe=${timeframe}&count=${PAGE}&before=${Math.floor(timestamp / 1000)}`);
            if (gen !== loadGen.current) return;
            if (c.getDataList()[0]?.timestamp !== timestamp) { callback([], { forward: true, backward: false }); return; } // asked again from the new first bar
            const older = cs.map(toK).filter((k) => k.timestamp < timestamp);
            callback(older, { forward: older.length > 0, backward: false });
            if (older.length) setDataVer((v) => v + 1);
          } else {
            callback([], false);
          }
        } catch {
          callback([], false);
        }
      },
      subscribeBar: ({ callback }) => { pushBar.current = callback; },
      unsubscribeBar: () => { pushBar.current = null; },
    });
    c.setSymbol({ ticker: symbol, pricePrecision: 2, volumePrecision: 0 });
    c.setPeriod(tf.period);
  }, [symbol, timeframe, ready]);

  // the price stream came back after a break (sleep, network): the ticks in between are lost, reload the bars
  useEffect(() => {
    if (epoch) chartRef.current?.resetData();
  }, [epoch]);

  useEffect(() => {
    const tf = (TF[timeframe] ?? TF.M5).ms;
    // Ticks arrive up to 10x/s; the chart is redrawn at most 4x/s and not at all while a panel is being dragged
    // or resized (redrawing every canvas made dragging laggy). Highs/lows between redraws are kept.
    let pend: { hi: number; lo: number; close: number; n: number; time: number } | null = null;
    const flush = () => {
      const c = chartRef.current;
      if (!pend || !c || !pushBar.current || document.body.classList.contains("ws-dragging")) return;
      const p = pend;
      pend = null;
      const list = c.getDataList();
      const last = list[list.length - 1];
      if (!last) return;
      if (p.time >= last.timestamp + tf) {
        const ts = last.timestamp + Math.floor((p.time - last.timestamp) / tf) * tf;
        pushBar.current({ timestamp: ts, open: p.close, high: p.close, low: p.close, close: p.close, volume: p.n });
      } else {
        pushBar.current({ ...last, high: Math.max(last.high, p.hi), low: Math.min(last.low, p.lo), close: p.close, volume: (last.volume ?? 0) + p.n });
      }
    };
    const iv = setInterval(flush, 250);
    const off = onTick((t) => {
      if (t.symbol !== symbol) return;
      const px = t.bid;
      if (pend && t.time_msc >= Math.floor(pend.time / tf) * tf + tf) flush(); // new bar: draw the old one first
      pend = pend ? { hi: Math.max(pend.hi, px), lo: Math.min(pend.lo, px), close: px, n: pend.n + 1, time: t.time_msc }
                  : { hi: px, lo: px, close: px, n: 1, time: t.time_msc };
    });
    return () => {
      clearInterval(iv);
      off();
    };
  }, [symbol, timeframe, onTick]);

  // ---- saved drawings for this symbol -------------------------------------------
  useEffect(() => {
    const c = chartRef.current;
    if (!c) return;
    let cancelled = false;
    unloading.current = true;
    try { c.removeOverlay({ groupId: "drawings" }); } finally { unloading.current = false; }
    api<Drawing[]>(`/api/drawings?symbol=${encodeURIComponent(symbol)}`)
      .then((ds) => {
        if (cancelled) return;
        for (const d of ds) {
          c.createOverlay({
            ...handlers(), id: d.id, name: d.name, points: d.points, visible: !bareRef.current,
            ...(d.styles ? { styles: d.styles as object } : {}),
            ...(d.extendData !== null && d.extendData !== undefined ? { extendData: d.extendData } : {}),
          });
        }
      })
      .catch(() => {});
    return () => { cancelled = true; };
  }, [symbol, handlers, ready]);

  // ---- price alerts (the bell): the bridge keeps them and sends the push; the chart shows the active ones -------
  const alertsUnloading = useRef(false);
  const alertBusy = useRef(false); // being dragged or drawn: no refresh under the pointer
  const alertKey = useRef("");
  const [alertsRev, setAlertsRev] = useState(0);
  const toolRef = useRef(tool);
  toolRef.current = tool;
  const alertId = (o: Overlay) => (o.extendData as { id?: number } | undefined)?.id;
  const roundPrice = (v: number) => Number(v.toFixed(chartRef.current?.getSymbol()?.pricePrecision ?? 2));
  const alertHandlers = useCallback(
    () => ({
      groupId: "alerts",
      onDrawEnd: ({ overlay }: { overlay: Overlay }) => {
        setTool(null);
        const price = overlay.points[0]?.value;
        if (price === undefined) return;
        bridge<{ id: number; note: string }>("alerts", { method: "POST", body: JSON.stringify({ symbol, price: roundPrice(price) }) })
          .then((a) => { chartRef.current?.overrideOverlay({ id: overlay.id, extendData: { id: a.id, note: a.note } }); alertKey.current = ""; })
          .catch((e) => {
            alertsUnloading.current = true;
            try { chartRef.current?.removeOverlay({ id: overlay.id }); } finally { alertsUnloading.current = false; }
            window.alert(`Kunde inte sätta larmet: ${(e as Error).message}`);
          });
      },
      onPressedMoveStart: () => { alertBusy.current = true; },
      // a click selects it for Delete (KLineChart's onSelected doesn't come for this one-point line)
      onClick: ({ overlay }: { overlay: Overlay }) => { alertBusy.current = false; selected.current = overlay.id; },
      // phones have no Delete key: a double tap asks to remove it
      onDoubleClick: ({ overlay }: { overlay: Overlay }) => {
        alertBusy.current = false;
        const v = overlay.points[0]?.value;
        if (window.confirm(`Ta bort prislarmet${v !== undefined ? ` vid ${roundPrice(v)}` : ""}?`)) chartRef.current?.removeOverlay({ id: overlay.id });
        return true;
      },
      onPressedMoving: ({ overlay }: { overlay: Overlay }) => {
        for (const pt of overlay.points) pt.timestamp = Date.now(); // up/down only
        return false;
      },
      onPressedMoveEnd: ({ overlay }: { overlay: Overlay }) => {
        alertBusy.current = false;
        const id = alertId(overlay), price = overlay.points[0]?.value;
        if (!id || price === undefined) return;
        bridge(`alerts/${id}`, { method: "PATCH", body: JSON.stringify({ price: roundPrice(price) }) })
          .catch(() => {})
          .finally(() => { alertKey.current = ""; setAlertsRev((r) => r + 1); });
      },
      onRemoved: ({ overlay }: { overlay: Overlay }) => {
        const id = alertId(overlay);
        if (id && !alertsUnloading.current) bridge(`alerts/${id}`, { method: "DELETE" }).catch(() => {});
      },
      onSelected: ({ overlay }: { overlay: Overlay }) => { selected.current = overlay.id; },
      onDeselected: () => { selected.current = null; },
    }),
    [symbol],
  );
  useEffect(() => {
    const c = chartRef.current;
    if (!c) return;
    let cancelled = false;
    alertKey.current = "";
    const load = () => {
      if (alertBusy.current || toolRef.current === "priceAlert") return;
      bridge<{ id: number; price: number; note: string }[]>(`alerts?symbol=${encodeURIComponent(symbol)}`)
        .then((list) => {
          const key = JSON.stringify([bareRef.current, list.map((a) => [a.id, a.price, a.note])]);
          if (cancelled || alertBusy.current || toolRef.current === "priceAlert" || key === alertKey.current) return;
          alertKey.current = key;
          alertsUnloading.current = true;
          try { c.removeOverlay({ groupId: "alerts" }); } finally { alertsUnloading.current = false; }
          if (bareRef.current) return;
          for (const a of list) {
            c.createOverlay({ name: "priceAlert", ...alertHandlers(), points: [{ value: a.price, timestamp: Date.now() }],
              extendData: { id: a.id, note: a.note }, zLevel: 2 });
          }
        })
        .catch(() => {});
    };
    load();
    const t = window.setInterval(load, 15000); // reached alerts disappear (the bridge has pushed them)
    return () => { cancelled = true; window.clearInterval(t); };
  }, [symbol, ready, bare, alertsRev, alertHandlers]);

  // ---- indicators -------------------------------------------------------------
  useEffect(() => {
    const c = chartRef.current;
    if (!c) return;
    for (const ind of INDICATORS) c.removeIndicator({ name: ind.name });
    for (const name of bare ? [] : indicators) {
      const ind = INDICATORS.find((i) => i.name === name);
      if (!ind) continue;
      if (ind.main) c.createIndicator({ name, paneId: MAIN_PANE }, true);
      else c.createIndicator({ name, paneId: `pane_${name}` });
    }
  }, [indicators.join(","), bare, ready]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- the eye: hide / show all drawings (indicators above; trades, orders and past trades below) --------
  useEffect(() => {
    chartRef.current?.overrideOverlay({ groupId: "drawings", visible: !bare });
  }, [bare, ready]);

  // ---- positions & pending orders on the chart -----------------------------------------
  const tradeKey = JSON.stringify([
    orders.filter((o) => o.symbol === symbol).map((o) => [o.ticket, o.price, o.sl, o.tp, o.kind, o.side, o.volume]),
  ]);
  useEffect(() => {
    const c = chartRef.current;
    if (!c) return;
    c.removeOverlay({ groupId: "trade" });
    if (bare) return;
    const green = css("--up"), red = css("--down"), acc = css("--accent"), orange = css("--orange");
    const line = (value: number, data: TradeLineData) =>
      c.createOverlay({ name: "tradeLine", groupId: "trade", lock: true, points: [{ value, timestamp: Date.now() }], extendData: data });
    // entry / SL / TP lines of positions are interactive HTML (TradeHandles): the line is enough, no entry arrow
    for (const o of orders.filter((x) => x.symbol === symbol)) {
      line(o.price, { label: `${o.side === "buy" ? "KÖP" : "SÄLJ"} ${o.kind.toUpperCase()} ${o.volume.toFixed(2)}`, color: orange || acc, dashed: true });
      if (o.sl) line(o.sl, { label: "SL", color: red, dashed: true });
      if (o.tp) line(o.tp, { label: "TP", color: green, dashed: true });
    }
  }, [tradeKey, symbol, bare, ready]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---- past trades: B (köp) / S (sälj) circles at the entry; a click shows only that trade with its exit ----
  const openHere = positions.filter((p) => p.symbol === symbol).map((p) => p.ticket).join(","); // a close -> reload
  useEffect(() => {
    setPicked(null);
    if (!history) { setTrades([]); return; }
    let dead = false;
    const load = () => bridge<Trade[]>(`trades?days=${HISTORY_DAYS}`)
      .then((ts) => { if (!dead) setTrades(ts.filter((t) => t.symbol === symbol)); })
      .catch(() => {});
    load();
    const iv = setInterval(load, 120e3);
    return () => { dead = true; clearInterval(iv); };
  }, [history, symbol]);
  useEffect(() => {
    if (!history || !openHere) return;
    const t = setTimeout(() => bridge<Trade[]>(`trades?days=${HISTORY_DAYS}`).then((ts) => setTrades(ts.filter((x) => x.symbol === symbol))).catch(() => {}), 1500);
    return () => clearTimeout(t);
  }, [openHere]); // eslint-disable-line react-hooks/exhaustive-deps
  const pickedTrade = picked == null ? null : trades.find((t) => t.position_id === picked) ?? null;
  useEffect(() => {
    const c = chartRef.current;
    if (!c) return;
    c.removeOverlay({ groupId: "history" });
    if (!history || bare || !trades.length) return;
    // the bar a moment falls in (KLineChart would round to the nearest bar)
    const list = c.getDataList();
    const bar = (sec: number) => {
      const t = sec * 1000;
      if (!list.length || t < list[0].timestamp) return t;
      let lo = 0, hi = list.length - 1;
      while (lo < hi) {
        const mid = (lo + hi + 1) >> 1;
        if (list[mid].timestamp <= t) lo = mid; else hi = mid - 1;
      }
      return list[lo].timestamp;
    };
    const up = css("--up"), down = css("--down"), purple = css("--purple") || "#af52de";
    const mark = (sec: number, value: number, d: TradeMarkData) =>
      c.createOverlay({
        name: "tradeMark", groupId: "history", lock: true, points: [{ timestamp: bar(sec), value }], extendData: d, zLevel: 1,
        onClick: () => { markHit.current = true; setPicked((p) => (p === d.id ? null : d.id)); },
        onRightClick: (e) => { (e as { preventDefault?: () => void }).preventDefault?.(); }, // never removed by a right click
      });
    const t = pickedTrade;
    if (t) {
      c.createOverlay({ name: "tradePath", groupId: "history", lock: true, extendData: { color: t.net_profit >= 0 ? up : down },
        points: [{ timestamp: bar(t.open_time), value: t.open_price }, { timestamp: bar(t.close_time), value: t.close_price }] });
      mark(t.close_time, t.close_price, { id: t.position_id, letter: "X", color: purple, big: true });
      mark(t.open_time, t.open_price, { id: t.position_id, letter: t.side === "buy" ? "B" : "S", color: t.side === "buy" ? up : down, big: true });
      return;
    }
    for (const x of trades) mark(x.open_time, x.open_price, { id: x.position_id, letter: x.side === "buy" ? "B" : "S", color: x.side === "buy" ? up : down });
  }, [history, bare, trades, pickedTrade, dataVer, ready]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {
    if (picked == null) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setPicked(null); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [picked]);
  // a click on the chart that is not on a circle (and not a drag) shows all past trades again
  const mainHandlers = {
    onPointerDown: (e: React.PointerEvent) => { downAt.current = { x: e.clientX, y: e.clientY }; },
    onClick: (e: React.MouseEvent) => {
      const d = downAt.current, hit = markHit.current;
      markHit.current = false;
      if (picked == null || hit || !d || Math.hypot(e.clientX - d.x, e.clientY - d.y) > 5) return;
      if ((e.target as HTMLElement).closest(".trade-card, .focus-pill, .th-row, button")) return;
      setPicked(null);
    },
  };

  // ---- toolbar actions -------------------------------------------------------------
  const pick = (name: string | null) => {
    setTool(name);
    if (name === "priceAlert") chartRef.current?.createOverlay({ name, ...alertHandlers(), zLevel: 2 });
    else if (name) chartRef.current?.createOverlay({ name, ...handlers(), mode: magnet ? "weak_magnet" : "normal" });
  };
  // ---- view: reset, and the magnifier (drag over a part of the chart to zoom in on exactly that) ----------
  const DEFAULT_BAR_SPACE = 8;
  const resetView = () => {
    const c = chartRef.current;
    if (!c) return;
    setTool(null);
    c.setBarSpace(DEFAULT_BAR_SPACE);
    c.scrollToRealTime(200);
  };
  const [zoomBox, setZoomBox] = useState<{ x0: number; x1: number } | null>(null);
  const zoomStart = useRef<number | null>(null);
  const zoomTo = (xa: number, xb: number) => {
    const c = chartRef.current;
    if (!c) return;
    const [l, r] = [Math.min(xa, xb), Math.max(xa, xb)];
    if (r - l < 8) {
      c.zoomAtCoordinate(2, { x: r, y: 0 }, 200); // a click: zoom in 2x there
      return;
    }
    const pts = c.convertFromPixel([{ x: l, y: 0 }, { x: r, y: 0 }], { paneId: "candle_pane" }) as { dataIndex?: number }[];
    const ia = pts[0]?.dataIndex, ib = pts[1]?.dataIndex;
    if (ia == null || ib == null) return;
    const width = c.getSize("candle_pane", "main" as never)?.width ?? box.current?.clientWidth ?? 600;
    const bars = Math.max(3, ib - ia + 1);
    c.setBarSpace(Math.min(60, Math.max(1, width / bars)));
    // put the right edge of the selection at the right edge of the chart
    c.scrollToDataIndex(Math.min(ib, (c.getDataList().length || 1) - 1));
  };
  const zoomHandlers = {
    onPointerDown: (e: React.PointerEvent<HTMLDivElement>) => {
      const x = e.clientX - e.currentTarget.getBoundingClientRect().left;
      zoomStart.current = x;
      setZoomBox({ x0: x, x1: x });
      e.currentTarget.setPointerCapture(e.pointerId);
    },
    onPointerMove: (e: React.PointerEvent<HTMLDivElement>) => {
      if (zoomStart.current == null) return;
      const x = e.clientX - e.currentTarget.getBoundingClientRect().left;
      setZoomBox({ x0: zoomStart.current, x1: x });
    },
    onPointerUp: (e: React.PointerEvent<HTMLDivElement>) => {
      if (zoomStart.current == null) return;
      const x = e.clientX - e.currentTarget.getBoundingClientRect().left;
      zoomTo(zoomStart.current, x);
      zoomStart.current = null;
      setZoomBox(null);
      setTool(null); // one zoom per click on the tool, like TradingView
    },
  };

  const clearAll = () => {
    if (!window.confirm(`Ta bort alla ritningar på ${symbol}?`)) return;
    chartRef.current?.removeOverlay({ groupId: "drawings" });
    api(`/api/drawings?symbol=${encodeURIComponent(symbol)}`, { method: "DELETE" }).catch(() => {});
  };

  return (
    <div className="tchart" onMouseEnter={() => (hovering.current = true)} onMouseLeave={() => (hovering.current = false)}>
      {narrow && !toolsOpen ? (
        <button className="draw-toggle" title="Ritverktyg" aria-label="Visa ritverktyg" onClick={() => setToolsOpen(true)}>
          <svg viewBox="0 0 24 24"><path d="M4 20l4-1 11-11-3-3L5 16zM14 6l3 3" /></svg>
        </button>
      ) : (
      <div className="draw-bar" role="toolbar" aria-label="Ritverktyg">
        {narrow && (
          <button className="draw-btn" {...hover.bind("Dölj ritverktyg")} onClick={() => setToolsOpen(false)}>
            <svg viewBox="0 0 24 24"><path d="M15 18l-6-6 6-6" /></svg>
          </button>
        )}
        <button className={`draw-btn ${tool === null ? "on" : ""}`} {...hover.bind("Markör (Esc)")} onClick={() => pick(null)}>
          <svg viewBox="0 0 24 24"><path d="M5 3l14 8-6 2-2 6z" /></svg>
        </button>
        {DRAW_TOOLS.map((t) => (
          <button key={t.name} className={`draw-btn ${tool === t.name ? "on" : ""}`} {...hover.bind(t.label)} onClick={() => pick(t.name)}>
            <svg viewBox="0 0 24 24"><path d={t.icon} /></svg>
          </button>
        ))}
        <span className="draw-sep" />
        <button className={`draw-btn ${tool === "zoom" ? "on" : ""}`} {...hover.bind("Förstoringsglas – dra över det du vill zooma in på")} onClick={() => setTool(tool === "zoom" ? null : "zoom")}>
          <svg viewBox="0 0 24 24"><path d="M10.5 4a6.5 6.5 0 1 0 0 13a6.5 6.5 0 1 0 0-13zM15.5 15.5L20 20M10.5 8v5M8 10.5h5" /></svg>
        </button>
        <button className="draw-btn" {...hover.bind("Återställ vyn – senaste priset, normal zoom")} onClick={resetView}>
          <svg viewBox="0 0 24 24"><path d="M4 12a8 8 0 1 0 2.4-5.7M4 4v4h4" /></svg>
        </button>
        <span className="draw-sep" />
        <button className={`draw-btn ${magnet ? "on" : ""}`} {...hover.bind("Magnet – fäster punkter mot öppning, högsta, lägsta, stängning")} onClick={() => setMagnet((m) => !m)}>
          <svg viewBox="0 0 24 24"><path d="M6 3v8a6 6 0 0012 0V3M6 7h4M14 7h4" /></svg>
        </button>
        <button className="draw-btn" {...hover.bind("Ta bort alla ritningar")} onClick={clearAll}>
          <svg viewBox="0 0 24 24"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13" /></svg>
        </button>
      </div>
      )}
      {hover.node}
      <div className="tchart-main" {...(history ? mainHandlers : {})}>
        <div ref={box} className="tchart-canvas" />
        {tool === "zoom" && (
          <div className="zoom-capture" {...zoomHandlers}>
            {zoomBox && <div className="zoom-box" style={{ left: Math.min(zoomBox.x0, zoomBox.x1), width: Math.abs(zoomBox.x1 - zoomBox.x0) }} />}
            {!zoomBox && <div className="zoom-hint">Dra över det område du vill zooma in på · Esc avbryter</div>}
          </div>
        )}
        {!bare && <AskLine chart={chartRef.current} symbol={symbol} ready={ready} />}
        {!bare && <TradeHandles chart={chartRef.current} symbol={symbol} positions={shown} plans={plans} ready={ready} />}
        {!bare && pickedTrade && <TradeCard t={pickedTrade} onClose={() => setPicked(null)} />}
        {!bare && focusHere && (
          <button type="button" className="focus-pill" onClick={() => setFocusedPosition(null)}>
            Visar en position · <span>Visa alla</span>
          </button>
        )}
      </div>
    </div>
  );
}

/** The small box for a past trade picked on the chart. */
function TradeCard({ t, onClose }: { t: Trade; onClose: () => void }) {
  const buy = t.side === "buy";
  const move = (t.close_price - t.open_price) * (buy ? 1 : -1);
  const digits = Math.abs(t.open_price) >= 100 ? 2 : Math.abs(t.open_price) >= 10 ? 3 : 5;
  return (
    <div className="trade-card" role="dialog" aria-label="Affär">
      <div className="tc-head">
        <span className={`tc-dot ${buy ? "buy" : "sell"}`}>{buy ? "B" : "S"}</span>
        <strong>{buy ? "Köp" : "Sälj"} {num(t.volume)} {t.symbol}</strong>
        <button type="button" className="tc-x" onClick={onClose} aria-label="Stäng">×</button>
      </div>
      <dl>
        <dt>In</dt><dd>{num(t.open_price, digits)} <span>· {fmtTime(t.open_time)}</span></dd>
        <dt><span className="tc-dot exit">X</span> Ut</dt><dd>{num(t.close_price, digits)} <span>· {fmtTime(t.close_time)}</span></dd>
        <dt>Tid</dt><dd>{span(t.close_time - t.open_time)}</dd>
        <dt>Rörelse</dt><dd className={move > 0 ? "pos" : move < 0 ? "neg" : ""}>{move > 0 ? "+" : ""}{num(move, digits)}</dd>
        <dt>Resultat</dt>
        <dd className={`tc-res ${t.net_profit > 0 ? "pos" : t.net_profit < 0 ? "neg" : ""}`}>
          {usd(t.net_profit, true)}{t.costs ? <span> · avgifter {usd(t.costs)}</span> : null}
        </dd>
      </dl>
      {!t.closed && <div className="tc-note">Delvis stängd – resten är fortfarande öppen.</div>}
    </div>
  );
}
