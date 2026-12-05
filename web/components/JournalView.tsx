"use client";
import { DateField } from "./DateField";
import { Select } from "./Select";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, bridge } from "@/lib/api";
import { dayKey, num, pct, time, tone, usd } from "@/lib/format";
import { computeStats, type DayStat } from "@/lib/stats";
import type { JournalEntry, RuleEvent, Trade } from "@/lib/types";
import { IconChevronLeft, IconChevronRight } from "./Icons";
import dynamic from "next/dynamic";
import type { PnlBars as PnlBarsT } from "./JournalCharts";
// recharts is heavy: load it after the numbers are on screen
const EquityChart = dynamic(() => import("./JournalCharts").then((m) => m.EquityChart), { ssr: false, loading: () => <div className="chart-ph" /> });
const PnlBars = dynamic(() => import("./JournalCharts").then((m) => m.PnlBars), { ssr: false, loading: () => <div className="chart-ph" /> }) as unknown as typeof PnlBarsT;
import { Segmented } from "./Segmented";
import { useToast } from "./Toast";

const SETUPS = ["Breakout", "Pullback", "Range", "Trend", "Reversal", "Nyheter"];
const BREAKS = ["Ingen plan", "FOMO", "Hämnd-trade", "Överhandlade", "Flyttade SL", "För stor lot", "Stängde för tidigt"];
const MOODS = ["😖", "😕", "😐", "🙂", "😎"];
const WEEKDAYS = ["Mån", "Tis", "Ons", "Tor", "Fre", "Lör", "Sön"];

type Range = "month" | "30" | "90" | "year" | "all" | "custom";
const RANGES: { value: Range; label: string }[] = [
  { value: "month", label: "Månad" },
  { value: "30", label: "30 d" },
  { value: "90", label: "90 d" },
  { value: "year", label: "I år" },
  { value: "all", label: "Allt" },
  { value: "custom", label: "Anpassad" },
];
const isoDay = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
/** [from, to) in unix seconds for a custom period of whole local days */
function customSpan(from: string, to: string): [number, number] {
  const a = new Date(`${from}T00:00:00`).getTime() / 1000;
  const b = new Date(`${to}T00:00:00`).getTime() / 1000 + 86400;
  return a <= b ? [a, b] : [b - 86400, a + 86400];
}

function rangeStart(r: Range, now = new Date()): number {
  const d = new Date(now);
  if (r === "month") return new Date(d.getFullYear(), d.getMonth(), 1).getTime() / 1000;
  if (r === "year") return new Date(d.getFullYear(), 0, 1).getTime() / 1000;
  if (r === "all") return 0;
  return now.getTime() / 1000 - Number(r) * 86400;
}

type Scopes = {
  current: number;
  accounts: { login: number; demo: boolean; label: string; trades: number }[];
  agents: { id: number; name: string; login: number }[];
};

// ---------- notes editor ----------
function Editor({ trade, entry, onClose, onSaved }: { trade: Trade; entry?: JournalEntry; onClose: () => void; onSaved: (e: JournalEntry) => void }) {
  const toast = useToast();
  const [e, setE] = useState<JournalEntry>(entry ?? { position_id: trade.position_id, setup: "", emotion: null, rule_breaks: [], notes: "" });
  const [busy, setBusy] = useState(false);
  const toggle = (x: string) => setE((s) => ({ ...s, rule_breaks: s.rule_breaks.includes(x) ? s.rule_breaks.filter((y) => y !== x) : [...s.rule_breaks, x] }));
  useEffect(() => {
    const k = (ev: KeyboardEvent) => ev.key === "Escape" && onClose();
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, [onClose]);
  const save = async () => {
    setBusy(true);
    try {
      const saved = await api<JournalEntry>("/api/journal", { method: "PUT", body: JSON.stringify({ ...e, login: trade.login }) });
      onSaved(saved);
      toast("Anteckning sparad");
      onClose();
    } catch (err) {
      toast((err as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  const hold = Math.round((trade.close_time - trade.open_time) / 60);
  return (
    <>
      <div className="sheet-backdrop" onClick={onClose} />
      <aside className="sheet" role="dialog" aria-label="Journalanteckning">
        <div className="row">
          <span className={`badge badge-${trade.side}`}>{trade.side === "buy" ? "KÖP" : "SÄLJ"}</span>
          <strong>{trade.symbol}</strong>
          <span className="muted num">{trade.volume.toFixed(2)}</span>
          <span className="spacer" />
          <strong className={`num big-pnl ${tone(trade.net_profit)}`}>{usd(trade.net_profit, true)}</strong>
        </div>
        <div className="sheet-meta num">
          <div><span>Öppnad</span>{time(trade.open_time)} @ {num(trade.open_price)}</div>
          <div><span>Stängd</span>{time(trade.close_time)} @ {num(trade.close_price)}</div>
          <div><span>Tid i trade</span>{hold < 60 ? `${hold} min` : `${(hold / 60).toFixed(1)} h`}</div>
          <div><span>Avgifter</span>{usd(trade.costs)}</div>
        </div>
        <div className="field">
          <label>Setup</label>
          <div className="chips">{SETUPS.map((s) => <button key={s} type="button" className="chip" aria-pressed={e.setup === s} onClick={() => setE({ ...e, setup: e.setup === s ? "" : s })}>{s}</button>)}</div>
        </div>
        <div className="field">
          <label>Känsla</label>
          <div className="emoji-scale">{MOODS.map((m, i) => <button key={m} type="button" aria-pressed={e.emotion === i + 1} onClick={() => setE({ ...e, emotion: e.emotion === i + 1 ? null : i + 1 })}>{m}</button>)}</div>
        </div>
        <div className="field">
          <label>Regelbrott</label>
          <div className="chips">{BREAKS.map((b) => <button key={b} type="button" className="chip warn" aria-pressed={e.rule_breaks.includes(b)} onClick={() => toggle(b)}>{b}</button>)}</div>
        </div>
        <div className="field">
          <label>Anteckningar</label>
          <textarea className="input" rows={6} value={e.notes} placeholder="Vad såg du? Vad gick bra/dåligt?" onChange={(ev) => setE({ ...e, notes: ev.target.value })} />
        </div>
        <div className="row" style={{ marginTop: "auto" }}>
          <button className="btn" onClick={onClose}>Avbryt</button>
          <span className="spacer" />
          <button className="btn btn-primary" disabled={busy} onClick={save}>Spara</button>
        </div>
      </aside>
    </>
  );
}

/** Calendar cells are small: whole dollars from 1 000 (−1 788 US$), thousands as k from 10 000 (−12,4k US$). */
function calUsd(v: number) {
  const a = Math.abs(v), sign = v < 0 ? "−" : "+";
  if (a >= 10_000) return `${sign}${(a / 1000).toFixed(1).replace(".", ",")}k US$`;
  if (a >= 1000) return `${sign}${Math.round(a).toLocaleString("sv-SE")} US$`;
  return usd(v, true);
}

// ---------- calendar ----------
function Calendar({ days, month, setMonth, selected, onSelect }: { days: Map<string, DayStat>; month: Date; setMonth: (d: Date) => void; selected: string | null; onSelect: (d: string | null) => void }) {
  const y = month.getFullYear(), m = month.getMonth();
  const first = new Date(y, m, 1);
  const offset = (first.getDay() + 6) % 7; // Monday first
  const daysIn = new Date(y, m + 1, 0).getDate();
  const cells: (number | null)[] = [...Array(offset).fill(null), ...Array.from({ length: daysIn }, (_, i) => i + 1)];
  while (cells.length % 7) cells.push(null);
  const weeks = Array.from({ length: cells.length / 7 }, (_, i) => cells.slice(i * 7, i * 7 + 7));
  const key = (d: number) => `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
  const monthStats = [...days.values()].filter((d) => d.day.startsWith(`${y}-${String(m + 1).padStart(2, "0")}`));
  const monthPnl = monthStats.reduce((s, d) => s + d.pnl, 0);
  const max = Math.max(1, ...monthStats.map((d) => Math.abs(d.pnl)));
  const today = dayKey(Date.now() / 1000);

  return (
    <div className="cal">
      <div className="cal-head">
        <button className="icon-btn" onClick={() => setMonth(new Date(y, m - 1, 1))} aria-label="Föregående månad"><IconChevronLeft /></button>
        <strong className="cal-title">{first.toLocaleDateString("sv-SE", { month: "long", year: "numeric" })}</strong>
        <button className="icon-btn" onClick={() => setMonth(new Date(y, m + 1, 1))} aria-label="Nästa månad"><IconChevronRight /></button>
        <span className="spacer" />
        <span className="muted small">{monthStats.length} handelsdagar</span>
        <strong className={`num ${tone(monthPnl)}`}>{usd(monthPnl, true)}</strong>
      </div>
      <div className="cal-grid">
        {[...WEEKDAYS, "Vecka"].map((d) => <div key={d} className="cal-wd">{d}</div>)}
        {weeks.map((w, wi) => {
          const wk = w.filter(Boolean).map((d) => days.get(key(d!))).filter(Boolean) as DayStat[];
          const wkPnl = wk.reduce((s, d) => s + d.pnl, 0);
          return [
            ...w.map((d, di) => {
              if (!d) return <div key={`${wi}-${di}`} className="cal-cell empty" />;
              const k = key(d);
              const s = days.get(k);
              const a = s ? 0.12 + 0.5 * Math.min(1, Math.abs(s.pnl) / max) : 0;
              const bg = s ? (s.pnl >= 0 ? `color-mix(in srgb, var(--up) ${a * 100}%, transparent)` : `color-mix(in srgb, var(--down) ${a * 100}%, transparent)`) : undefined;
              return (
                <button
                  key={k}
                  className={`cal-cell ${s ? "has" : ""} ${selected === k ? "sel" : ""} ${k === today ? "today" : ""}`}
                  style={{ background: bg }}
                  onClick={() => s && onSelect(selected === k ? null : k)}
                  disabled={!s}
                  title={s ? `${k}: ${usd(s.pnl, true)} · ${s.trades} trades · ${s.wins} vinster` : k}
                >
                  <span className="cal-d">{d}</span>
                  {s && (
                    <>
                      <span className="cal-pnl num" title={usd(s.pnl, true)}>{calUsd(s.pnl)}</span>
                      <span className="cal-n">{s.trades} {s.trades === 1 ? "trade" : "trades"}</span>
                    </>
                  )}
                </button>
              );
            }),
            <div key={`wk-${wi}`} className="cal-week">
              {wk.length ? <><span className={`num ${tone(wkPnl)}`} title={usd(wkPnl, true)}>{calUsd(wkPnl)}</span><span className="cal-n">{wk.reduce((s, d) => s + d.trades, 0)} trades</span></> : <span className="cal-n">–</span>}
            </div>,
          ];
        })}
      </div>
    </div>
  );
}

function Kpi({ label, value, sub, cls = "", pair = false }: { label: string; value: React.ReactNode; sub?: React.ReactNode; cls?: string; pair?: boolean }) {
  return (
    <div className={`kpi${pair ? " kpi-pair" : ""}`}>
      <div className="kpi-label">{label}</div>
      <div className={`kpi-value num ${cls}`}>{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
    </div>
  );
}

export function JournalView() {
  const [range, setRange] = useState<Range>("month");
  const [all, setAll] = useState<Trade[] | null>(null);
  const [entries, setEntries] = useState<Record<number, JournalEntry>>({});
  const [events, setEvents] = useState<RuleEvent[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [sel, setSel] = useState<Trade | null>(null);
  const [month, setMonth] = useState(() => new Date(new Date().getFullYear(), new Date().getMonth(), 1));
  const [day, setDay] = useState<string | null>(null);
  // which trades: this account (live from MT5) or, from the archive, all / demo / live accounts, one account, one agent
  const [scope, setScope] = useState("current");
  const [scopes, setScopes] = useState<Scopes | null>(null);
  useEffect(() => {
    bridge<Scopes>("trades/scopes").then(setScopes).catch(() => {});
    try {
      const saved = localStorage.getItem("journal-scope");
      if (saved) setScope(saved);
    } catch {}
  }, []);
  const pickScope = (v: string) => {
    setScope(v);
    setDay(null);
    setAll(null); // no numbers from the previous choice while the new ones load
    try {
      localStorage.setItem("journal-scope", v);
    } catch {}
  };
  const [from, setFrom] = useState(() => isoDay(new Date(Date.now() - 13 * 86400_000)));
  const [to, setTo] = useState(() => isoDay(new Date()));
  // how far back to load: two years, or further when a custom period starts earlier
  const days = Math.max(730, range === "custom" ? Math.ceil((Date.now() / 1000 - customSpan(from, to)[0]) / 86400) + 1 : 0);

  // only the newest request may fill the page: switching scope while an older (slower) request is still on its way
  // used to let that older answer - e.g. "this account" - overwrite the agent you had picked
  const reqId = useRef(0);
  const [ready, setReady] = useState(false);
  useEffect(() => setReady(true), []); // the saved scope is restored first, then we load once
  const load = useCallback(async () => {
    const id = ++reqId.current;
    try {
      setError(null);
      const [j, ev] = await Promise.all([
        api<{ trades: Trade[]; entries: JournalEntry[] }>(`/api/journal?days=${days}&scope=${encodeURIComponent(scope)}`),
        bridge<RuleEvent[]>("rules/events?limit=60"),
      ]);
      if (id !== reqId.current) return;
      setAll(j.trades);
      setEntries(Object.fromEntries(j.entries.map((e) => [e.position_id, e])));
      setEvents(ev.filter((e) => e.kind === "reject" || e.kind === "lock" || e.kind === "target"));
    } catch (e) {
      if (id === reqId.current) setError((e as Error).message);
    }
  }, [days, scope]);
  useEffect(() => {
    if (ready) load();
  }, [load, ready]);

  const trades = useMemo(() => {
    if (range !== "custom") return (all ?? []).filter((t) => t.close_time >= rangeStart(range));
    const [a, b] = customSpan(from, to);
    return (all ?? []).filter((t) => t.close_time >= a && t.close_time < b);
  }, [all, range, from, to]);
  const stats = useMemo(() => computeStats(trades), [trades]);
  const allDays = useMemo(() => new Map(computeStats(all ?? []).byDay.map((d) => [d.day, d])), [all]);
  const list = useMemo(() => (day ? (all ?? []).filter((t) => dayKey(t.close_time) === day) : trades).slice().sort((a, b) => b.close_time - a.close_time), [all, trades, day]);
  const pf = stats.profitFactor === null ? "–" : stats.profitFactor === Infinity ? "∞" : num(stats.profitFactor);

  return (
    <>
      <div className="toolbar">
        <h1>Journal</h1>
        <Select className="select j-scope" value={scope} onChange={(e) => pickScope(e.target.value)} aria-label="Vilka affärer">
          <option value="current">Det här kontot</option>
          <option value="all">Alla konton</option>
          <option value="demo">Alla demokonton</option>
          <option value="real">Alla livekonton</option>
          {scopes?.accounts.map((a) => (
            <option key={`l${a.login}`} value={`login:${a.login}`}>
              Konto {a.label ? `${a.label} (#${a.login})` : `#${a.login}`} · {a.demo ? "demo" : "live"}
            </option>
          ))}
          {scopes?.agents.map((a) => <option key={`a${a.id}`} value={`agent:${a.id}`}>Agent: {a.name} (#{a.login})</option>)}
        </Select>
        <Segmented<Range> label="Period" value={range} onChange={(r) => { setRange(r); setDay(null); }} options={RANGES} />
        {range === "custom" && (
          <div className="j-dates">
            <DateField ariaLabel="Från" value={from} max={to} onChange={(v) => { if (v) { setFrom(v); setDay(null); } }} />
            <span className="muted">–</span>
            <DateField ariaLabel="Till" value={to} min={from} onChange={(v) => { if (v) { setTo(v); setDay(null); } }} />
          </div>
        )}
      </div>
      <div className="content journal">
        {error && <div className="notice notice-err">{error}</div>}

        <section className="kpis">
          <Kpi label="Netto P/L" value={usd(stats.net, true)} cls={tone(stats.net)} sub={`${stats.count} trades`} />
          <Kpi label="Win rate" value={pct(stats.winRate)} sub={<span><span className="pos">{stats.wins} V</span> · <span className="neg">{stats.losses} F</span></span>} />
          <Kpi label="Profit factor" value={pf} sub={`${usd(stats.grossWin)} / ${usd(stats.grossLoss)}`} />
          <Kpi label="Förväntan / trade" value={usd(stats.expectancy, true)} cls={tone(stats.expectancy)} sub="snitt per trade" />
          <Kpi label="Snittvinst / -förlust" value={<><span className="pos">{usd(stats.avgWin)}</span> <span className="muted">/</span> <span className="neg">{usd(Math.abs(stats.avgLoss))}</span></>} pair sub={stats.payoff ? `kvot ${num(stats.payoff)}` : "–"} />
          <Kpi label="Max drawdown" value={stats.maxDrawdown ? `−${usd(stats.maxDrawdown)}` : usd(0)} cls={stats.maxDrawdown ? "neg" : ""} sub="största fall från topp" />
          <Kpi label="Gröna / röda dagar" value={<><span className="pos">{stats.greenDays}</span> <span className="muted">/</span> <span className="neg">{stats.redDays}</span></>} sub={stats.bestDay ? `bäst ${usd(stats.bestDay.pnl, true)}` : "–"} />
          <Kpi label="Snitt tid i trade" value={stats.avgHoldMin < 60 ? `${Math.round(stats.avgHoldMin)} min` : `${(stats.avgHoldMin / 60).toFixed(1)} h`} sub={stats.worstDay ? `sämst ${usd(stats.worstDay.pnl, true)}` : "–"} />
        </section>

        <div className="journal-top">
          <section className="jcard">
            <Calendar days={allDays} month={month} setMonth={setMonth} selected={day} onSelect={setDay} />
          </section>
          <section className="jcard">
            <h2>Kumulativ P/L</h2>
            {stats.count ? <EquityChart data={stats.equity} /> : <div className="empty">Inga stängda trades i perioden</div>}
            <h2 style={{ marginTop: 16 }}>P/L per dag</h2>
            {stats.byDay.length ? (
              <PnlBars data={stats.byDay} xKey="day" xFormat={(d) => new Date(String(d)).toLocaleDateString("sv-SE", { day: "numeric", month: "short" })} title={(p) => new Date(p.day).toLocaleDateString("sv-SE", { weekday: "long", day: "numeric", month: "long" })} height={170} />
            ) : <div className="empty">–</div>}
          </section>
        </div>

        <div className="journal-grid3">
          <section className="jcard">
            <h2>Per veckodag</h2>
            <PnlBars data={stats.byWeekday} xKey="label" title={(p) => p.label} height={170} />
          </section>
          <section className="jcard">
            <h2>Per timme (öppning)</h2>
            {stats.byHour.length ? <PnlBars data={stats.byHour} xKey="hour" xFormat={(h) => `${h}`} title={(p) => `Kl ${String(p.hour).padStart(2, "0")}–${String(p.hour + 1).padStart(2, "0")}`} height={170} /> : <div className="empty">–</div>}
          </section>
          <section className="jcard">
            <h2>Riktning & instrument</h2>
            <table className="mini">
              <tbody>
                <tr><td><span className="badge badge-buy">LONG</span></td><td className="num">{stats.longs.count} st</td><td className="num">{pct(stats.longs.winRate)}</td><td className={`num ${tone(stats.longs.net)}`}>{usd(stats.longs.net, true)}</td></tr>
                <tr><td><span className="badge badge-sell">SHORT</span></td><td className="num">{stats.shorts.count} st</td><td className="num">{pct(stats.shorts.winRate)}</td><td className={`num ${tone(stats.shorts.net)}`}>{usd(stats.shorts.net, true)}</td></tr>
                {stats.bySymbol.map((s) => (
                  <tr key={s.symbol}><td><strong>{s.symbol}</strong></td><td className="num">{s.count} st</td><td /><td className={`num ${tone(s.net)}`}>{usd(s.net, true)}</td></tr>
                ))}
              </tbody>
            </table>
          </section>
        </div>

        <div className="journal-bottom">
          <section className="jcard flush">
            <div className="jcard-head">
              <h2>{day ? new Date(day).toLocaleDateString("sv-SE", { weekday: "long", day: "numeric", month: "long" }) : "Trades"}</h2>
              {day && <button className="btn btn-sm" onClick={() => setDay(null)}>Visa alla</button>}
            </div>
            {all === null && <div className="empty">Laddar…</div>}
            {all !== null && list.length === 0 && <div className="empty">Inga trades i perioden.</div>}
            {list.length > 0 && (
              <div className="table-wrap">
                <table className="ptable">
                  <thead><tr><th>Stängd</th><th>Typ</th><th>Symbol</th><th>Lot</th><th>In → Ut</th><th>Tid</th><th>Setup</th><th>P/L</th></tr></thead>
                  <tbody>
                    {list.map((t) => {
                      const e = entries[t.position_id];
                      const hold = Math.round((t.close_time - t.open_time) / 60);
                      return (
                        <tr key={t.position_id} className="clickable" onClick={() => setSel(t)}>
                          <td className="num muted">{time(t.close_time)}</td>
                          <td><span className={`badge badge-${t.side}`}>{t.side === "buy" ? "KÖP" : "SÄLJ"}</span></td>
                          <td><strong>{t.symbol}</strong> {e?.emotion ? MOODS[e.emotion - 1] : ""}</td>
                          <td className="num">{t.volume.toFixed(2)}</td>
                          <td className="num">{num(t.open_price)} → {num(t.close_price)}</td>
                          <td className="num muted">{hold < 60 ? `${hold}m` : `${(hold / 60).toFixed(1)}h`}</td>
                          <td>
                            <span className="tags">
                              {e?.setup && <span className="tag">{e.setup}</span>}
                              {e?.rule_breaks.map((b) => <span key={b} className="tag warn">{b}</span>)}
                              {!e && <span className="small muted">+ anteckning</span>}
                            </span>
                          </td>
                          <td className={`num strong ${tone(t.net_profit)}`}>{usd(t.net_profit, true)}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
          <section className="jcard">
            <h2>Regelhändelser</h2>
            {events.length === 0 && <div className="empty">Inga regelbrott – snyggt.</div>}
            {events.map((e) => (
              <div key={e.id} className="event">
                <span className={`dot ${e.kind === "target" ? "on" : "off"}`} style={{ marginTop: 5, animation: "none" }} />
                <div>
                  <div>{e.message}</div>
                  <div className="muted">{time(e.ts)} · {e.code}</div>
                </div>
              </div>
            ))}
          </section>
        </div>
      </div>
      {sel && <Editor key={sel.position_id} trade={sel} entry={entries[sel.position_id]} onClose={() => setSel(null)} onSaved={(e) => setEntries((x) => ({ ...x, [e.position_id]: e }))} />}
    </>
  );
}
