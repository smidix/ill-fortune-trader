"use client";
import { registerIndicator, type IndicatorTemplate, type KLineData } from "klinecharts";

// Custom indicators drawn on the price pane:
//  - SESSIONS (killzones, like TradingView's KZP): Asia, London, New York AM and New York PM as boxes from the
//    session's first to last bar, spanning its high and low. The high and low continue as lines to the right until
//    price trades through them, labelled "ASIA High", "LNDN Low" ... Times in New York time (daylight saving right).
//    Hidden on 4-hour bars and above.
//  - FVG: fair value gaps (three-candle imbalances). Bullish when candle 3's low is above candle 1's high, bearish
//    when candle 3's high is below candle 1's low. A short box where the gap is (a few bars, not across the whole
//    chart); gaps price has since filled are fainter. Tiny gaps (< 15 % of the average bar) are skipped.

const ZONES = [
  { key: "asia", label: "ASIA", from: 20 * 60, to: 24 * 60, color: "41, 98, 255" },
  { key: "london", label: "LNDN", from: 2 * 60, to: 5 * 60, color: "242, 54, 69" },
  { key: "nyam", label: "NYAM", from: 9 * 60 + 30, to: 11 * 60, color: "8, 153, 129" },
  { key: "nypm", label: "NYPM", from: 13 * 60 + 30, to: 16 * 60, color: "217, 70, 239" },
] as const;

const nyFmt = new Intl.DateTimeFormat("en-GB", { timeZone: "America/New_York", hour: "numeric", minute: "numeric", hourCycle: "h23" });
function nyMinutes(ts: number): number {
  const parts = nyFmt.formatToParts(new Date(ts));
  return Number(parts.find((p) => p.type === "hour")?.value ?? 0) * 60 + Number(parts.find((p) => p.type === "minute")?.value ?? 0);
}

type Session = { zone: number; from: number; to: number; high: number; low: number; highEnd: number; lowEnd: number };
type SessionBar = { session?: Session };
type Gap = { from: number; to: number; filled: number; top: number; bottom: number; up: boolean };
type FvgBar = { gap?: Gap };

function stepMs(data: KLineData[]): number {
  if (data.length < 2) return 0;
  const n = Math.min(20, data.length - 1);
  const d: number[] = [];
  for (let i = data.length - n; i < data.length; i++) d.push(data[i].timestamp - data[i - 1].timestamp);
  return d.sort((a, b) => a - b)[Math.floor(d.length / 2)];
}

function cssColor(name: string, fallback: string): string {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}
function withAlpha(color: string, a: number): string {
  if (color.startsWith("#") && (color.length === 7 || color.length === 4)) {
    const hex = color.length === 4 ? color.slice(1).split("").map((c) => c + c).join("") : color.slice(1);
    const n = parseInt(hex, 16);
    return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${a})`;
  }
  return color.replace(/rgba?\(([^)]+)\)/, (_, c) => `rgba(${c.split(",").slice(0, 3).join(",")}, ${a})`);
}

const FONT = "600 10px -apple-system, BlinkMacSystemFont, system-ui, sans-serif";

let registered = false;
export function registerChartIndicators() {
  if (registered) return;
  registered = true;

  const sessions: IndicatorTemplate<SessionBar> = {
    name: "SESSIONS",
    shortName: "Sessioner",
    series: "price",
    figures: [],
    calc: (data) => {
      const out: SessionBar[] = data.map(() => ({}));
      const step = stepMs(data);
      if (!step || step >= 4 * 3_600_000) return out;
      const all: Session[] = [];
      let cur: Session | null = null;
      for (let i = 0; i < data.length; i++) {
        const k = data[i];
        const m = nyMinutes(k.timestamp);
        const zone = ZONES.findIndex((z) => m >= z.from && m < z.to);
        // a new session starts when the zone changes or there is a gap in time (weekend, missing data)
        const gap = i > 0 && k.timestamp - data[i - 1].timestamp > Math.max(step * 3, 3_600_000);
        if (cur && (zone !== cur.zone || gap)) cur = null;
        if (zone < 0) continue;
        if (!cur) {
          cur = { zone, from: i, to: i, high: k.high, low: k.low, highEnd: -1, lowEnd: -1 };
          all.push(cur);
          out[i].session = cur;
        } else {
          cur.to = i;
          cur.high = Math.max(cur.high, k.high);
          cur.low = Math.min(cur.low, k.low);
        }
      }
      // the high/low lines run until price trades through them
      for (const s of all) {
        s.highEnd = s.lowEnd = data.length - 1;
        let hiOpen = true;
        let loOpen = true;
        for (let j = s.to + 1; j < data.length && (hiOpen || loOpen); j++) {
          if (hiOpen && data[j].high > s.high) { s.highEnd = j; hiOpen = false; }
          if (loOpen && data[j].low < s.low) { s.lowEnd = j; loOpen = false; }
        }
      }
      return out;
    },
    draw: ({ ctx, chart, indicator, bounding, xAxis, yAxis }) => {
      const res = indicator.result;
      if (!res.length) return true;
      const { from, to } = chart.getVisibleRange();
      const half = chart.getBarSpace().halfGapBar;
      const x = (i: number) => xAxis.convertToPixel(i);
      ctx.save();
      ctx.beginPath();
      ctx.rect(bounding.left, bounding.top, bounding.width, bounding.height);
      ctx.clip();
      ctx.font = FONT;
      for (let i = 0; i < res.length; i++) {
        const s = res[i]?.session;
        if (!s || s.from > to + 1 || Math.max(s.highEnd, s.lowEnd) < from - 1) continue;
        const z = ZONES[s.zone];
        const x0 = x(s.from) - half;
        const x1 = x(s.to) + half;
        const yh = Math.round(yAxis.convertToPixel(s.high)) + 0.5;
        const yl = Math.round(yAxis.convertToPixel(s.low)) + 0.5;
        // the session box
        ctx.fillStyle = `rgba(${z.color}, 0.16)`;
        ctx.fillRect(x0, yh, x1 - x0, yl - yh);
        ctx.strokeStyle = `rgba(${z.color}, 0.85)`;
        ctx.lineWidth = 1;
        ctx.strokeRect(Math.round(x0) + 0.5, yh, Math.round(x1 - x0), yl - yh);
        // high and low continuing to the right
        const line = (y: number, end: number, label: string, above: boolean) => {
          const xe = x(end) + (end === res.length - 1 ? half : 0);
          if (xe <= x1 + 1) return;
          ctx.beginPath();
          ctx.moveTo(x1, y);
          ctx.lineTo(xe, y);
          ctx.stroke();
          const w = ctx.measureText(label).width;
          if (xe - x1 > w + 8) {
            ctx.fillStyle = `rgba(${z.color}, 0.95)`;
            ctx.textBaseline = above ? "bottom" : "top";
            ctx.fillText(label, xe - w - 2, above ? y - 2 : y + 2);
          }
        };
        line(yh, s.highEnd, `${z.label} High`, true);
        line(yl, s.lowEnd, `${z.label} Low`, false);
        if (x1 - x0 > 34) {
          ctx.fillStyle = `rgba(${z.color}, 0.95)`;
          ctx.textBaseline = "bottom";
          ctx.fillText(z.label, x0 + 3, yh - 2);
        }
      }
      ctx.restore();
      return true;
    },
  };

  const FVG_BARS = 6; // how far to the right of the gap the box reaches

  const fvg: IndicatorTemplate<FvgBar> = {
    name: "FVG",
    shortName: "FVG",
    series: "price",
    figures: [],
    calc: (data) => {
      const out: FvgBar[] = data.map(() => ({}));
      const n = data.length;
      let avg = 0;
      for (let i = 0; i < n; i++) {
        avg = i < 14 ? (avg * i + (data[i].high - data[i].low)) / (i + 1) : avg + (data[i].high - data[i].low - avg) / 14;
        if (i < 2) continue;
        const a = data[i - 2];
        const c = data[i];
        const min = avg * 0.15;
        let gap: Gap | null = null;
        if (c.low > a.high && c.low - a.high >= min) gap = { from: i - 1, to: Math.min(n - 1, i + FVG_BARS), filled: -1, top: c.low, bottom: a.high, up: true };
        else if (c.high < a.low && a.low - c.high >= min) gap = { from: i - 1, to: Math.min(n - 1, i + FVG_BARS), filled: -1, top: a.low, bottom: c.high, up: false };
        if (!gap) continue;
        for (let j = i + 1; j < n; j++) {
          if (gap.up ? data[j].low <= gap.bottom : data[j].high >= gap.top) {
            gap.filled = j;
            break;
          }
        }
        out[i].gap = gap;
      }
      return out;
    },
    draw: ({ ctx, chart, indicator, bounding, xAxis, yAxis }) => {
      const res = indicator.result;
      const { from, to } = chart.getVisibleRange();
      const half = chart.getBarSpace().halfGapBar;
      const up = cssColor("--up", "#22c55e");
      const down = cssColor("--down", "#ef4444");
      ctx.save();
      ctx.beginPath();
      ctx.rect(bounding.left, bounding.top, bounding.width, bounding.height);
      ctx.clip();
      ctx.font = FONT;
      ctx.textBaseline = "middle";
      for (let i = 0; i < res.length; i++) {
        const g = res[i]?.gap;
        if (!g || g.to < from - 1 || g.from > to + 1) continue;
        const open = g.filled < 0;
        const x0 = xAxis.convertToPixel(g.from) - half;
        const x1 = xAxis.convertToPixel(g.to) + half;
        const y0 = yAxis.convertToPixel(g.top);
        const y1 = yAxis.convertToPixel(g.bottom);
        const col = g.up ? up : down;
        ctx.fillStyle = withAlpha(col, open ? 0.22 : 0.1);
        ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
        if (y1 - y0 > 9 && x1 - x0 > 24) {
          ctx.fillStyle = withAlpha(col, open ? 0.95 : 0.55);
          ctx.fillText("FVG", x0 + 3, (y0 + y1) / 2);
        }
      }
      ctx.restore();
      return true;
    },
  };

  registerIndicator(sessions);
  registerIndicator(fvg);
}
