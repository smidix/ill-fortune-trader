"use client";
import { Area, AreaChart, Bar, BarChart, CartesianGrid, Cell, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import { usd } from "@/lib/format";

// Gain/loss colours come from CSS tokens (--up / --down), validated for colour-blind separation
// in both themes. Polarity is always also shown by position (above/below zero) and the +/− sign.
const AXIS = { stroke: "var(--text-3)", fontSize: 11, tickLine: false, axisLine: false } as const;
// $ tick labels: whole dollars for large ranges, cents for small ones
const money = (v: number) => {
  const a = Math.abs(v);
  const s = a >= 100 ? a.toFixed(0) : a >= 10 ? String(Math.round(a * 10) / 10) : String(Math.round(a * 100) / 100);
  return `${v < 0 ? "−" : ""}$${s}`;
};

function Tip({ active, payload, title, rows }: { active?: boolean; payload?: { payload: Record<string, unknown> }[]; title: (p: Record<string, unknown>) => string; rows: (p: Record<string, unknown>) => [string, string][] }) {
  if (!active || !payload?.length) return null;
  const p = payload[0].payload;
  return (
    <div className="chart-tip">
      <div className="chart-tip-title">{title(p)}</div>
      {rows(p).map(([k, v]) => (
        <div key={k} className="chart-tip-row"><span>{k}</span><strong className="num">{v}</strong></div>
      ))}
    </div>
  );
}

export function EquityChart({ data }: { data: { t: number; equity: number; pnl: number; label: string }[] }) {
  const pts = [{ t: data[0] ? data[0].t - 1 : 0, equity: 0, pnl: 0, label: "Start" }, ...data];
  const last = pts[pts.length - 1]?.equity ?? 0;
  const color = last >= 0 ? "var(--up)" : "var(--down)";
  return (
    <ResponsiveContainer width="100%" height={220}>
      <AreaChart data={pts} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
        <defs>
          <linearGradient id="eqfill" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stopColor={color} stopOpacity={0.28} />
            <stop offset="100%" stopColor={color} stopOpacity={0} />
          </linearGradient>
        </defs>
        <CartesianGrid vertical={false} stroke="var(--grid-strong)" />
        <XAxis dataKey="t" {...AXIS} tickFormatter={(t) => (t ? new Date(t * 1000).toLocaleDateString("sv-SE", { day: "numeric", month: "short" }) : "")} minTickGap={40} />
        <YAxis {...AXIS} width={56} tickFormatter={money} domain={[(min: number) => Math.min(0, min), (max: number) => Math.max(0, max)]} />
        <ReferenceLine y={0} stroke="var(--text-3)" strokeDasharray="3 3" />
        <Tooltip
          cursor={{ stroke: "var(--text-3)", strokeDasharray: "3 3" }}
          content={<Tip title={(p) => (p.t ? new Date((p.t as number) * 1000).toLocaleString("sv-SE", { dateStyle: "medium", timeStyle: "short" }) : "Start")} rows={(p) => [["Kumulativt", usd(p.equity as number, true)], ["Trade", `${p.label} ${usd(p.pnl as number, true)}`]]} />}
        />
        <Area type="monotone" dataKey="equity" stroke={color} strokeWidth={2} fill="url(#eqfill)" dot={false} activeDot={{ r: 4, strokeWidth: 2, stroke: "var(--panel)" }} />
      </AreaChart>
    </ResponsiveContainer>
  );
}

export function PnlBars<T extends { pnl: number; trades: number }>({ data, xKey, xFormat, title, height = 200 }: { data: T[]; xKey: keyof T & string; xFormat?: (v: unknown) => string; title: (p: T) => string; height?: number }) {
  return (
    <ResponsiveContainer width="100%" height={height}>
      <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }} barCategoryGap="18%">
        <CartesianGrid vertical={false} stroke="var(--grid-strong)" />
        <XAxis dataKey={xKey as string} {...AXIS} tickFormatter={xFormat} minTickGap={8} />
        <YAxis {...AXIS} width={56} tickFormatter={money} domain={[(min: number) => Math.min(0, min), (max: number) => Math.max(0, max)]} />
        <ReferenceLine y={0} stroke="var(--text-3)" />
        <Tooltip
          cursor={{ fill: "var(--sep)" }}
          content={<Tip title={(p) => title(p as unknown as T)} rows={(p) => [["P/L", usd(p.pnl as number, true)], ["Trades", String(p.trades)]]} />}
        />
        <Bar dataKey="pnl" maxBarSize={28} isAnimationActive>
          {data.map((d, i) => (
            <Cell key={i} fill={d.pnl >= 0 ? "var(--up)" : "var(--down)"} radius={(d.pnl >= 0 ? [4, 4, 0, 0] : [0, 0, 4, 4]) as unknown as number} />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
