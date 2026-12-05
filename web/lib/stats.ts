import { dayKey } from "./format";
import type { Trade } from "./types";

export interface DayStat {
  day: string; // YYYY-MM-DD (local)
  pnl: number;
  trades: number;
  wins: number;
}

export interface Stats {
  count: number;
  wins: number;
  losses: number;
  winRate: number;
  profitFactor: number | null;
  net: number;
  grossWin: number;
  grossLoss: number;
  avgWin: number;
  avgLoss: number;
  payoff: number | null; // avg win / |avg loss|
  expectancy: number;
  maxDrawdown: number; // largest peak-to-trough drop of the cumulative P/L (positive number)
  avgHoldMin: number;
  bestDay: DayStat | null;
  worstDay: DayStat | null;
  greenDays: number;
  redDays: number;
  longs: { count: number; net: number; winRate: number };
  shorts: { count: number; net: number; winRate: number };
  bySymbol: { symbol: string; count: number; net: number }[];
  byDay: DayStat[];
  byWeekday: { label: string; pnl: number; trades: number }[];
  byHour: { hour: number; pnl: number; trades: number }[];
  equity: { t: number; equity: number; pnl: number; label: string }[];
}

const WD = ["Mån", "Tis", "Ons", "Tor", "Fre", "Lör", "Sön"];

function side(trades: Trade[]) {
  const net = trades.reduce((s, t) => s + t.net_profit, 0);
  return { count: trades.length, net, winRate: trades.length ? trades.filter((t) => t.net_profit > 0).length / trades.length : 0 };
}

export function computeStats(input: Trade[]): Stats {
  const trades = [...input].sort((a, b) => a.close_time - b.close_time);
  const wins = trades.filter((t) => t.net_profit > 0);
  const losses = trades.filter((t) => t.net_profit < 0);
  const grossWin = wins.reduce((s, t) => s + t.net_profit, 0);
  const grossLoss = Math.abs(losses.reduce((s, t) => s + t.net_profit, 0));
  const net = grossWin - grossLoss;
  const avgWin = wins.length ? grossWin / wins.length : 0;
  const avgLoss = losses.length ? -grossLoss / losses.length : 0;

  // cumulative P/L curve and max drawdown
  let cum = 0, peak = 0, maxDd = 0;
  const equity = trades.map((t) => {
    cum += t.net_profit;
    peak = Math.max(peak, cum);
    maxDd = Math.max(maxDd, peak - cum);
    return { t: t.close_time, equity: Math.round(cum * 100) / 100, pnl: t.net_profit, label: `${t.side === "buy" ? "Köp" : "Sälj"} ${t.symbol}` };
  });

  const days = new Map<string, DayStat>();
  const wd = WD.map((label) => ({ label, pnl: 0, trades: 0 }));
  const hours = Array.from({ length: 24 }, (_, hour) => ({ hour, pnl: 0, trades: 0 }));
  const sym = new Map<string, { symbol: string; count: number; net: number }>();
  for (const t of trades) {
    const k = dayKey(t.close_time);
    const d = days.get(k) ?? { day: k, pnl: 0, trades: 0, wins: 0 };
    d.pnl += t.net_profit;
    d.trades += 1;
    if (t.net_profit > 0) d.wins += 1;
    days.set(k, d);
    const date = new Date(t.close_time * 1000);
    const w = wd[(date.getDay() + 6) % 7];
    w.pnl += t.net_profit;
    w.trades += 1;
    const h = hours[new Date(t.open_time * 1000).getHours()];
    h.pnl += t.net_profit;
    h.trades += 1;
    const s = sym.get(t.symbol) ?? { symbol: t.symbol, count: 0, net: 0 };
    s.count += 1;
    s.net += t.net_profit;
    sym.set(t.symbol, s);
  }
  const byDay = [...days.values()].sort((a, b) => a.day.localeCompare(b.day));
  const sortedDays = [...byDay].sort((a, b) => b.pnl - a.pnl);

  return {
    count: trades.length,
    wins: wins.length,
    losses: losses.length,
    winRate: trades.length ? wins.length / trades.length : 0,
    profitFactor: grossLoss > 0 ? grossWin / grossLoss : grossWin > 0 ? Infinity : null,
    net,
    grossWin,
    grossLoss,
    avgWin,
    avgLoss,
    payoff: avgLoss ? avgWin / Math.abs(avgLoss) : null,
    expectancy: trades.length ? net / trades.length : 0,
    maxDrawdown: maxDd,
    avgHoldMin: trades.length ? trades.reduce((s, t) => s + (t.close_time - t.open_time), 0) / trades.length / 60 : 0,
    bestDay: sortedDays[0] && sortedDays[0].pnl > 0 ? sortedDays[0] : null,
    worstDay: sortedDays.length && sortedDays[sortedDays.length - 1].pnl < 0 ? sortedDays[sortedDays.length - 1] : null,
    greenDays: byDay.filter((d) => d.pnl > 0).length,
    redDays: byDay.filter((d) => d.pnl < 0).length,
    longs: side(trades.filter((t) => t.side === "buy")),
    shorts: side(trades.filter((t) => t.side === "sell")),
    bySymbol: [...sym.values()].sort((a, b) => b.net - a.net),
    byDay,
    byWeekday: wd.slice(0, 5).concat(wd.slice(5).filter((x) => x.trades > 0)),
    byHour: hours.filter((h) => h.trades > 0),
    equity,
  };
}
