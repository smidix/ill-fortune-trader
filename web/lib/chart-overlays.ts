"use client";
import { registerOverlay, type OverlayFigure, type OverlayTemplate } from "klinecharts";
import { registerChartIndicators } from "./chart-indicators";

// Custom overlays for KLineChart:
//  - tradeLine:   full-width line with a label, for position entry / SL / TP and pending orders (not user-editable)
//  - rectangle:   a drawing tool (two clicks), like TradingView's rectangle
//  - ruler:       measures a move – price change (and %), bars and time between two clicks
//  - longPosition / shortPosition: TradingView's position tool - entry, a green target zone and a red stop zone
//  - tradeMark / tradePath: past trades (B/S circles, exit X and the line between) when "Tidigare affärer" is on

export interface TradeLineData {
  label: string;
  color: string;
  dashed?: boolean;
}

export interface TradeMarkData {
  id: number; // position id of the past trade
  letter: string;
  color: string;
  big?: boolean;
}

let registered = false;

export function registerChartOverlays() {
  if (registered) return;
  registered = true;
  registerChartIndicators();

  const tradeLine: OverlayTemplate<TradeLineData> = {
    name: "tradeLine",
    totalStep: 1,
    lock: true,
    needDefaultPointFigure: false,
    needDefaultXAxisFigure: false,
    needDefaultYAxisFigure: false,
    createPointFigures: ({ coordinates, bounding, overlay }) => {
      const d = overlay.extendData;
      const y = coordinates[0]?.y;
      if (y === undefined || !d) return [];
      return [
        {
          type: "line",
          ignoreEvent: true,
          attrs: { coordinates: [{ x: 0, y }, { x: bounding.width, y }] },
          styles: { color: d.color, size: 1, style: d.dashed ? "dashed" : "solid", dashedValue: [5, 4] },
        },
        {
          type: "text",
          ignoreEvent: true,
          attrs: { x: 10, y, text: d.label, baseline: "middle", align: "left" },
          styles: {
            color: "#ffffff", size: 11, weight: 600, backgroundColor: d.color, borderRadius: 4, borderSize: 0,
            paddingLeft: 7, paddingRight: 7, paddingTop: 3, paddingBottom: 3,
          },
        },
      ];
    },
    createYAxisFigures: ({ coordinates, bounding, overlay, chart }) => {
      const d = overlay.extendData;
      const y = coordinates[0]?.y;
      const v = overlay.points[0]?.value;
      if (y === undefined || v === undefined || !d) return [];
      const p = chart.getSymbol()?.pricePrecision ?? 2;
      return {
        type: "text",
        ignoreEvent: true,
        attrs: { x: 0, y, text: v.toFixed(p), baseline: "middle", align: "left", width: bounding.width },
        styles: { color: "#ffffff", size: 11, backgroundColor: d.color, borderSize: 0, borderRadius: 2, paddingLeft: 4, paddingRight: 4, paddingTop: 3, paddingBottom: 3 },
      };
    },
  };

  const rectangle: OverlayTemplate = {
    name: "rectangle",
    totalStep: 3,
    needDefaultPointFigure: true,
    needDefaultXAxisFigure: true,
    needDefaultYAxisFigure: true,
    styles: { polygon: { color: "rgba(41, 151, 255, 0.12)" } },
    createPointFigures: ({ coordinates }) => {
      if (coordinates.length < 2) return [];
      const [a, b] = coordinates;
      return [
        {
          type: "polygon",
          attrs: { coordinates: [a, { x: b.x, y: a.y }, b, { x: a.x, y: b.y }] },
          styles: { style: "stroke_fill" },
        },
      ];
    },
  };

  // arrow: a trend line with an arrow head at the second point
  const arrow: OverlayTemplate = {
    name: "arrow",
    totalStep: 3,
    needDefaultPointFigure: true,
    needDefaultXAxisFigure: true,
    needDefaultYAxisFigure: true,
    createPointFigures: ({ coordinates, overlay, chart }) => {
      if (coordinates.length < 2) return [];
      const [a, b] = coordinates;
      const color = overlay.styles?.line?.color ?? chart.getStyles().overlay.line.color;
      const ang = Math.atan2(b.y - a.y, b.x - a.x);
      const len = Math.min(14, Math.hypot(b.x - a.x, b.y - a.y) / 2);
      const wing = (d: number) => ({ x: b.x - len * Math.cos(ang + d), y: b.y - len * Math.sin(ang + d) });
      return [
        { type: "line", attrs: { coordinates: [a, b] } },
        { type: "polygon", attrs: { coordinates: [b, wing(0.45), wing(-0.45)] }, styles: { style: "fill", color } },
      ];
    },
  };

  // tradeMark: a past trade on the chart – a filled circle with a letter (B = köp, S = sälj, X = stängd).
  // Clickable (the chart shows only that trade then); everything else about it is locked.
  const tradeMark: OverlayTemplate<TradeMarkData> = {
    name: "tradeMark",
    totalStep: 1,
    lock: true,
    needDefaultPointFigure: false,
    needDefaultXAxisFigure: false,
    needDefaultYAxisFigure: false,
    createPointFigures: ({ coordinates, overlay }) => {
      const d = overlay.extendData;
      const c = coordinates[0];
      if (!c || !d) return [];
      const r = d.big ? 10 : 8;
      return [
        { type: "circle", attrs: { x: c.x, y: c.y, r }, styles: { style: "stroke_fill", color: d.color, borderColor: "#ffffff", borderSize: 1.5 } },
        {
          type: "text", ignoreEvent: true,
          attrs: { x: c.x, y: c.y + 0.5, text: d.letter, align: "center", baseline: "middle" },
          styles: { color: "#ffffff", size: d.big ? 11 : 10, weight: 700, backgroundColor: "transparent", borderSize: 0, paddingLeft: 0, paddingRight: 0, paddingTop: 0, paddingBottom: 0 },
        },
      ];
    },
  };

  // tradePath: dashed line from a past trade's entry to its exit (gain/loss colour)
  const tradePath: OverlayTemplate<{ color: string }> = {
    name: "tradePath",
    totalStep: 2,
    lock: true,
    needDefaultPointFigure: false,
    needDefaultXAxisFigure: false,
    needDefaultYAxisFigure: false,
    createPointFigures: ({ coordinates, overlay }) => {
      if (coordinates.length < 2) return [];
      return [{ type: "line", ignoreEvent: true, attrs: { coordinates: [coordinates[0], coordinates[1]] },
        styles: { color: overlay.extendData?.color ?? "#888", size: 1.5, style: "dashed", dashedValue: [5, 4] } }];
    },
  };

  // longPosition / shortPosition: click 1 = entry, click 2 = how wide and how far (target and stop start 1:1);
  // afterwards the target (point 1) and the stop (point 2) are dragged up/down only, the entry (point 0) moves the
  // entry and the left edge, the grip on the right edge sets the width, and dragging a zone moves the whole tool.
  // Points: [entry, target, stop]; target and stop share the right edge (kept in sync in TradeChart).
  const cssVar = (n: string, fb: string) =>
    (typeof document !== "undefined" && getComputedStyle(document.documentElement).getPropertyValue(n).trim()) || fb;
  const positionTool = (name: string, long: boolean): OverlayTemplate => ({
    name,
    totalStep: 3,
    needDefaultPointFigure: true,
    needDefaultXAxisFigure: true,
    needDefaultYAxisFigure: true,
    createPointFigures: ({ coordinates, overlay, chart }) => {
      if (coordinates.length < 2) return [];
      const [e, t0] = coordinates;
      const pts = overlay.points;
      const entry = pts[0]?.value, raw = pts[1]?.value;
      if (entry === undefined || raw === undefined) return [];
      // while drawing there is no stop yet: the target goes the tool's way (up for long) and the stop mirrors it (1:1)
      const drawing = pts.length < 3;
      const target = drawing ? entry + Math.abs(raw - entry) * (long ? 1 : -1) : raw;
      const t = drawing ? { x: t0.x, y: e.y + Math.abs(t0.y - e.y) * (long ? -1 : 1) } : t0;
      const stop = drawing ? 2 * entry - target : pts[2].value!;
      const sY = drawing ? 2 * e.y - t.y : coordinates[2].y;
      const x0 = Math.min(e.x, t.x), x1 = Math.max(e.x, t.x);
      const up = cssVar("--up", "#30d158"), down = cssVar("--down", "#ff453a");
      const fill = (c: string) => {
        const h = /^#([0-9a-f]{6})$/i.exec(c)?.[1];
        return h ? `rgba(${parseInt(h.slice(0, 2), 16)}, ${parseInt(h.slice(2, 4), 16)}, ${parseInt(h.slice(4, 6), 16)}, 0.22)` : c;
      };
      // the zones take the pointer: hovering shows the handles, a click selects, dragging inside moves the whole tool
      const box = (y: number, c: string) => ({
        type: "polygon",
        attrs: { coordinates: [{ x: x0, y: e.y }, { x: x1, y: e.y }, { x: x1, y }, { x: x0, y }] },
        styles: { style: "fill", color: fill(c) },
      });
      const prec = chart.getSymbol()?.pricePrecision ?? 2;
      const gain = (target - entry) * (long ? 1 : -1), risk = (entry - stop) * (long ? 1 : -1);
      const rr = risk > 0 ? gain / risk : 0;
      const pct = (d: number) => `${((d / entry) * 100).toFixed(2).replace(".", ",")} %`;
      const fmt = (v: number) => v.toFixed(prec);
      const label = (y: number, text: string, c: string, below: boolean) => ({
        type: "text", ignoreEvent: true,
        attrs: { x: (x0 + x1) / 2, y: y + (below ? 4 : -4), text, align: "center", baseline: below ? "top" : "bottom" },
        styles: { color: "#ffffff", size: 11, weight: 600, backgroundColor: c, borderRadius: 4, borderSize: 0,
          paddingLeft: 6, paddingRight: 6, paddingTop: 3, paddingBottom: 3 },
      });
      const tUp = t.y < e.y, sUp = sY < e.y;
      return [
        box(t.y, up),
        box(sY, down),
        { type: "line", attrs: { coordinates: [{ x: x0, y: e.y }, { x: x1, y: e.y }] },
          styles: { color: cssVar("--text-2", "#999"), size: 1 } },
        // grip on the right edge: drag sideways to make the box wider or narrower (handled in TradeChart)
        { type: "rect", key: "width", attrs: { x: x1 - 3, y: e.y - 9, width: 6, height: 18 },
          styles: { style: "stroke_fill", color: cssVar("--text-2", "#999"), borderColor: "#ffffff", borderSize: 1, borderRadius: 3 } },
        label(t.y, `Mål ${fmt(target)} · ${gain >= 0 ? "+" : ""}${fmt(gain)} (${pct(gain)})`, up, !tUp),
        label(sY, `Stopp ${fmt(stop)} · −${fmt(Math.abs(risk))} (${pct(Math.abs(risk))})`, down, !sUp),
        { type: "text", ignoreEvent: true,
          attrs: { x: (x0 + x1) / 2, y: e.y, text: `${long ? "Lång" : "Kort"} · R:R ${rr.toFixed(2).replace(".", ",")}`, align: "center", baseline: "middle" },
          styles: { color: "#ffffff", size: 11, weight: 600, backgroundColor: cssVar("--crosshair-label", "#555"), borderRadius: 4,
            borderSize: 0, paddingLeft: 6, paddingRight: 6, paddingTop: 2, paddingBottom: 2 } },
      ];
    },
  });

  // Ruler (TradingView's "Mätverktyg"): two clicks; a box with arrows and a label with the price move (and %) and how
  // long it took (bars and time). Blue when the second point is higher, red when lower.
  const duration = (secs: number) => {
    const m = Math.round(Math.abs(secs) / 60);
    const d = Math.floor(m / 1440), h = Math.floor((m % 1440) / 60), min = m % 60;
    return [d && `${d} d`, h && `${h} h`, (min || (!d && !h)) && `${min} min`].filter(Boolean).join(" ");
  };
  const ruler: OverlayTemplate = {
    name: "ruler",
    totalStep: 3,
    needDefaultPointFigure: true,
    needDefaultXAxisFigure: true,
    needDefaultYAxisFigure: true,
    createPointFigures: ({ coordinates, overlay, chart }) => {
      if (coordinates.length < 2) return [];
      const [a, b] = coordinates;
      const [pa, pb] = overlay.points;
      if (pa?.value === undefined || pb?.value === undefined) return [];
      const rise = pb.value >= pa.value;
      const c = rise ? "#2962ff" : cssVar("--down", "#ff453a");
      const h = /^#([0-9a-f]{6})$/i.exec(c)?.[1];
      const rgb = h ? `${parseInt(h.slice(0, 2), 16)}, ${parseInt(h.slice(2, 4), 16)}, ${parseInt(h.slice(4, 6), 16)}` : "10, 132, 255";
      const x0 = Math.min(a.x, b.x), x1 = Math.max(a.x, b.x), y0 = Math.min(a.y, b.y), y1 = Math.max(a.y, b.y);
      const mx = (x0 + x1) / 2, my = (y0 + y1) / 2;
      const prec = chart.getSymbol()?.pricePrecision ?? 2;
      const diff = pb.value - pa.value;
      const pct = pa.value ? (diff / pa.value) * 100 : 0;
      const sign = diff >= 0 ? "+" : "−";
      // bars between the points: counted from the chart's candles by time (saved drawings keep only timestamps);
      // past the last candle each step is one more bar
      const list = chart.getDataList();
      const step = list.length > 1 ? list[list.length - 1].timestamp - list[list.length - 2].timestamp : 0;
      const indexOf = (ts?: number, di?: number) => {
        if (ts === undefined || !list.length) return di ?? null;
        const last = list[list.length - 1].timestamp;
        if (ts > last && step > 0) return list.length - 1 + Math.round((ts - last) / step);
        let lo = 0, hi = list.length - 1;
        while (lo < hi) { const m = (lo + hi) >> 1; if (list[m].timestamp < ts) lo = m + 1; else hi = m; }
        return lo;
      };
      const ia = indexOf(pa.timestamp, pa.dataIndex), ib = indexOf(pb.timestamp, pb.dataIndex);
      const bars = ia !== null && ib !== null ? ib - ia : null;
      const secs = pa.timestamp !== undefined && pb.timestamp !== undefined ? (pb.timestamp - pa.timestamp) / 1000 : null;
      const line1 = `${sign}${Math.abs(diff).toFixed(prec)} (${sign}${Math.abs(pct).toFixed(2).replace(".", ",")} %)`;
      const line2 = [bars !== null && `${Math.abs(bars)} staplar`, secs !== null && duration(secs)].filter(Boolean).join(" · ");
      const head = 5;
      // arrow heads point where the measurement went: up/down at the vertical line, left/right at the horizontal one
      const vy = b.y, hx = b.x;
      const vDir = b.y < a.y ? 1 : -1, hDir = b.x > a.x ? -1 : 1;
      const stroke = { color: c, size: 1 };
      const below = !rise; // the label sits on the far side of the move
      const tag = (y: number, text: string, base: "top" | "bottom") => ({
        type: "text", ignoreEvent: true,
        attrs: { x: mx, y, text, align: "center", baseline: base },
        styles: { color: "#ffffff", size: 11, weight: 600, backgroundColor: c, borderRadius: 4, borderSize: 0,
          paddingLeft: 6, paddingRight: 6, paddingTop: 3, paddingBottom: 3 },
      });
      return [
        { type: "polygon", attrs: { coordinates: [{ x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: y1 }, { x: x0, y: y1 }] },
          styles: { style: "fill", color: `rgba(${rgb}, 0.16)` } },
        { type: "line", ignoreEvent: true, attrs: { coordinates: [{ x: mx, y: a.y }, { x: mx, y: vy }] }, styles: stroke },
        { type: "line", ignoreEvent: true, attrs: { coordinates: [{ x: mx - head, y: vy + vDir * head }, { x: mx, y: vy }, { x: mx + head, y: vy + vDir * head }] }, styles: stroke },
        { type: "line", ignoreEvent: true, attrs: { coordinates: [{ x: a.x, y: my }, { x: hx, y: my }] }, styles: stroke },
        { type: "line", ignoreEvent: true, attrs: { coordinates: [{ x: hx + hDir * head, y: my - head }, { x: hx, y: my }, { x: hx + hDir * head, y: my + head }] }, styles: stroke },
        tag(below ? y1 + 6 : y0 - 28, line1, below ? "top" : "bottom"),
        tag(below ? y1 + 28 : y0 - 6, line2, below ? "top" : "bottom"),
      ];
    },
  };

  // Fibonacci tools like TradingView's: every level its own colour, the zone between two levels lightly filled,
  // "level (price)" on the left. Retracement replaces KLineChart's own fibonacciLine (saved drawings keep working):
  // two clicks, 1 at the first point and 0 at the second. The trend-based extension takes three clicks (A, B, C):
  // levels are C + level × (B − A).
  const FIB_COLORS: Record<string, string> = {
    "0": "#787b86", "0.236": "#f23645", "0.382": "#ff9800", "0.5": "#4caf50", "0.618": "#089981", "0.786": "#00bcd4",
    "1": "#787b86", "1.272": "#9c27b0", "1.618": "#2962ff", "2": "#e91e63", "2.618": "#f23645",
  };
  const rgba = (hex: string, a: number) => {
    const h = /^#([0-9a-f]{6})$/i.exec(hex)?.[1] ?? "787b86";
    return `rgba(${parseInt(h.slice(0, 2), 16)}, ${parseInt(h.slice(2, 4), 16)}, ${parseInt(h.slice(4, 6), 16)}, ${a})`;
  };
  type Chart = Parameters<NonNullable<OverlayTemplate["createPointFigures"]>>[0]["chart"];
  const fibFigures = (chart: Chart, levels: number[], at: (l: number) => number, x0: number, x1: number) => {
    const prec = chart.getSymbol()?.pricePrecision ?? 2;
    const rows = levels.map((l) => {
      const price = at(l);
      const y = chart.convertToPixel({ value: price }, { paneId: "candle_pane" }) as { y?: number };
      return { l, price, y: y?.y ?? 0, color: FIB_COLORS[String(l)] ?? "#787b86" };
    });
    const figs: OverlayFigure[] = [];
    for (let i = 0; i + 1 < rows.length; i++) {
      const a = rows[i], b = rows[i + 1];
      figs.push({ type: "polygon", attrs: { coordinates: [{ x: x0, y: a.y }, { x: x1, y: a.y }, { x: x1, y: b.y }, { x: x0, y: b.y }] },
        styles: { style: "fill", color: rgba(b.color, 0.12) } });
    }
    for (const r of rows) {
      figs.push({ type: "line", attrs: { coordinates: [{ x: x0, y: r.y }, { x: x1, y: r.y }] }, styles: { color: r.color, size: 1 } });
      figs.push({ type: "text", ignoreEvent: true,
        // labels left of the lines, like TradingView; inside when the drawing starts at the chart's left edge
        attrs: { x: x0 > 110 ? x0 - 4 : x0 + 4, y: r.y, text: `${String(r.l).replace(".", ",")} (${r.price.toFixed(prec)})`,
          align: x0 > 110 ? "right" : "left", baseline: x0 > 110 ? "middle" : "bottom" },
        styles: { color: r.color, size: 11, weight: 500, backgroundColor: "transparent", borderSize: 0, paddingLeft: 0, paddingRight: 0 } });
    }
    return figs;
  };
  const trendLine = (pts: { x: number; y: number }[]): OverlayFigure => ({
    type: "line", ignoreEvent: true, attrs: { coordinates: pts },
    styles: { color: "#787b86", size: 1, style: "dashed", dashedValue: [4, 4] },
  });
  const fibRetracement: OverlayTemplate = {
    name: "fibonacciLine",
    totalStep: 3,
    needDefaultPointFigure: true,
    needDefaultXAxisFigure: true,
    needDefaultYAxisFigure: true,
    createPointFigures: ({ coordinates, overlay, chart }) => {
      const [p0, p1] = overlay.points;
      if (coordinates.length < 2 || p0?.value === undefined || p1?.value === undefined) return [];
      const [a, b] = coordinates;
      const hi = p0.value, lo = p1.value;
      const levels = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1, 1.618, 2.618];
      return [trendLine([a, b]), ...fibFigures(chart, levels, (l) => lo + (hi - lo) * l, Math.min(a.x, b.x), Math.max(a.x, b.x))];
    },
  };
  const fibExtension: OverlayTemplate = {
    name: "fibExtension",
    totalStep: 4,
    needDefaultPointFigure: true,
    needDefaultXAxisFigure: true,
    needDefaultYAxisFigure: true,
    createPointFigures: ({ coordinates, overlay, chart }) => {
      const pts = overlay.points;
      if (coordinates.length < 2) return [];
      if (coordinates.length < 3 || pts[2]?.value === undefined) return [trendLine(coordinates.slice(0, 2))];
      const [a, b, c] = coordinates;
      const move = pts[1].value! - pts[0].value!, base = pts[2].value!;
      const levels = [0, 0.382, 0.618, 1, 1.272, 1.618, 2, 2.618];
      const x1 = Math.max(c.x + 40, c.x + Math.abs(b.x - a.x));
      return [trendLine([a, b, c]), ...fibFigures(chart, levels, (l) => base + move * l, c.x, x1)];
    },
  };

  // Price alert (the bell): one click sets it; a dashed amber line across the chart with a bell label and its price
  // on the axis. Drag it up/down to move it, select + Delete removes it. The bridge sends the push (notify.py).
  const ALERT = "#ff9f0a";
  const priceAlert: OverlayTemplate = {
    name: "priceAlert",
    totalStep: 2,
    needDefaultPointFigure: false,
    needDefaultXAxisFigure: false,
    needDefaultYAxisFigure: false,
    createPointFigures: ({ coordinates, bounding, overlay, chart }) => {
      const y = coordinates[0]?.y, v = overlay.points[0]?.value;
      if (y === undefined || v === undefined) return [];
      const prec = chart.getSymbol()?.pricePrecision ?? 2;
      const note = typeof overlay.extendData === "object" && overlay.extendData ? (overlay.extendData as { note?: string }).note : "";
      return [
        // a wide invisible band takes the pointer so the thin line is easy to grab
        { type: "rect", attrs: { x: 0, y: y - 5, width: bounding.width, height: 10 }, styles: { style: "fill", color: "rgba(0,0,0,0)" } },
        { type: "line", ignoreEvent: true, attrs: { coordinates: [{ x: 0, y }, { x: bounding.width, y }] },
          styles: { color: ALERT, size: 1, style: "dashed", dashedValue: [6, 4] } },
        { type: "text", attrs: { x: bounding.width - 8, y, text: `🔔 ${v.toFixed(prec)}${note ? ` · ${note}` : ""}`, baseline: "middle", align: "right" },
          styles: { color: "#1c1c1e", size: 11, weight: 600, backgroundColor: ALERT, borderRadius: 4, borderSize: 0,
            paddingLeft: 6, paddingRight: 6, paddingTop: 3, paddingBottom: 3 } },
      ];
    },
    createYAxisFigures: ({ coordinates, bounding, overlay, chart }) => {
      const y = coordinates[0]?.y, v = overlay.points[0]?.value;
      if (y === undefined || v === undefined) return [];
      const p = chart.getSymbol()?.pricePrecision ?? 2;
      return { type: "text", ignoreEvent: true, attrs: { x: 0, y, text: v.toFixed(p), baseline: "middle", align: "left", width: bounding.width },
        styles: { color: "#1c1c1e", size: 11, backgroundColor: ALERT, borderSize: 0, borderRadius: 2, paddingLeft: 4, paddingRight: 4, paddingTop: 3, paddingBottom: 3 } };
    },
  };

  registerOverlay(positionTool("longPosition", true));
  registerOverlay(positionTool("shortPosition", false));
  registerOverlay(tradeMark);
  registerOverlay(tradePath);
  registerOverlay(arrow);
  registerOverlay(tradeLine);
  registerOverlay(rectangle);
  registerOverlay(ruler);
  registerOverlay(fibRetracement);
  registerOverlay(fibExtension);
  registerOverlay(priceAlert);
}

export { DRAW_TOOLS } from "./draw-tools";
