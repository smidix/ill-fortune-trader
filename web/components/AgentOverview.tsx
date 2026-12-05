"use client";
// Tapping an agent: a quick overview - result for today / 7 / 30 days with a curve, open positions, the latest trades
// and everything it did (settings changes included). "Redigera" opens the settings.
import dynamic from "next/dynamic";
import { useEffect, useMemo, useState } from "react";
import { api } from "@/lib/api";
import { num, time as fmtTime, tone, usd } from "@/lib/format";
import type { Agent, AgentEvent, AgentWhy, Trade } from "@/lib/types";
import { AgentAvatar } from "./AgentAvatar";
import { Drawer } from "./Drawer";
import { Feed, type FeedItem } from "./Feed";
import { Segmented } from "./Segmented";
import { Toggle } from "./Toggle";

const EquityChart = dynamic(() => import("./JournalCharts").then((m) => m.EquityChart), { ssr: false, loading: () => <div className="chart-ph" /> });
type Period = "1" | "7" | "30";
const LABEL: Record<Period, string> = { "1": "Idag", "7": "7 dagar", "30": "30 dagar" };

export function AgentOverview({ a, accountLabel, state, feed, onEdit, onToggle, onClose }: {
  a: Agent; accountLabel: string; state: { label: string; detail: string; tone: string };
  feed: FeedItem[]; onEdit: () => void; onToggle: (v: boolean) => void; onClose: () => void;
}) {
  const [period, setPeriod] = useState<Period>("7");
  const from = useMemo(() => {
    if (period === "1") { const d = new Date(); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; }
    return Date.now() / 1000 - Number(period) * 86400;
  }, [period]);
  // The snapshot only carries the agent's latest trades; the bridge's archive has all of them for the period.
  const [archived, setArchived] = useState<Trade[] | null>(null);
  useEffect(() => {
    let live = true;
    api<{ trades: Trade[] }>(`/api/journal?days=31&scope=agent:${a.id}`).then((r) => live && setArchived(r.trades)).catch(() => {});
    return () => { live = false; };
  }, [a.id]);
  const trades = useMemo(() => {
    const byId = new Map<number, Trade & Partial<AgentWhy>>();
    for (const t of archived ?? []) byId.set(t.position_id, t);
    for (const t of a.snapshot?.trades ?? []) byId.set(t.position_id, { ...byId.get(t.position_id), ...t });
    return [...byId.values()].filter((t) => t.close_time >= from).sort((x, y) => x.close_time - y.close_time);
  }, [a, archived, from]);
  const pos = a.snapshot?.positions ?? [];
  const net = trades.reduce((s, t) => s + t.net_profit, 0);
  const wins = trades.filter((t) => t.net_profit > 0);
  const losses = trades.filter((t) => t.net_profit <= 0);
  const floating = pos.reduce((s, p) => s + p.profit, 0);
  const curve = useMemo(() => {
    let eq = 0;
    return trades.map((t) => {
      eq += t.net_profit;
      return { t: t.close_time, equity: Math.round(eq * 100) / 100, pnl: t.net_profit, label: `${t.side === "buy" ? "Köp" : "Sälj"} · ${fmtTime(t.close_time)}` };
    });
  }, [trades]);
  const how = a.strategy?.template === "ai" ? "Tänker själv" : "Följer regler";

  return (
    <Drawer wide onClose={onClose}
      title={<span className="ov-title"><AgentAvatar emoji={a.config?.look?.emoji} color={a.config?.look?.color} name={a.name} size={30} dim={!a.enabled} /><span className="ov-name">{a.name}</span></span>}
      subtitle={`${how} · ${a.strategy_name}${a.strategy ? ` · ${a.strategy.symbol} ${a.strategy.timeframe}` : ""} · ${accountLabel}`}
      footer={<>
        <Toggle on={a.enabled} label={a.enabled ? "På" : "Av"} onChange={onToggle} />
        <span className="small muted">{a.enabled ? "På" : "Avstängd"}</span>
        <span className="spacer" />
        <button className="btn btn-primary" onClick={onEdit}>Redigera</button>
      </>}>
      <div className={`ag-state s-${state.tone}`}>{state.label}{state.detail && <span className="muted"> · {state.detail}</span>}</div>

      <Segmented label="Period" value={period} onChange={setPeriod}
        options={[{ value: "1", label: "Idag" }, { value: "7", label: "7 dagar" }, { value: "30", label: "30 dagar" }]} />
      <div className="kpis">
        <div className="kpi"><div className="kpi-label">Resultat {LABEL[period].toLowerCase()}</div><div className={`kpi-value ${tone(net)}`}>{usd(net, true)}</div><div className="kpi-sub">stängda affärer</div></div>
        <div className="kpi"><div className="kpi-label">Affärer</div><div className="kpi-value">{trades.length}</div><div className="kpi-sub">{trades.length ? `${Math.round((wins.length / trades.length) * 100)} % vinnare` : "–"}</div></div>
        <div className="kpi kpi-pair"><div className="kpi-label">Snitt vinst / förlust</div><div className="kpi-value"><span className="pos">{wins.length ? usd(wins.reduce((s, t) => s + t.net_profit, 0) / wins.length) : "–"}</span> <span className="muted">/</span> <span className="neg">{losses.length ? usd(losses.reduce((s, t) => s + t.net_profit, 0) / losses.length) : "–"}</span></div></div>
        <div className="kpi"><div className="kpi-label">Öppet nu</div><div className={`kpi-value ${pos.length ? tone(floating) : ""}`}>{pos.length ? usd(floating, true) : "–"}</div><div className="kpi-sub">{pos.length} positioner</div></div>
      </div>
      {curve.length > 1 ? <EquityChart data={curve} /> : <div className="empty small">{curve.length ? "En affär i perioden" : "Inga stängda affärer i perioden"}</div>}

      {pos.length > 0 && (
        <>
          <h3 className="ag-h">Öppna positioner</h3>
          <div className="ag-pos">
            {pos.map((p) => (
              <div key={p.ticket} className="ag-pos-row">
                <span className={`badge ${p.side === "buy" ? "badge-buy" : "badge-sell"}`}>{p.side === "buy" ? "Köp" : "Sälj"}</span>
                <span className="ag-pos-lot">{num(p.volume)} lot</span>
                <span className="ag-pos-lv">in {p.price_open} · SL {p.sl}{p.tp ? ` · TP ${p.tp}` : ""} · {fmtTime(p.time)}</span>
                <strong className={`ag-pos-pl ${tone(p.profit)}`}>{usd(p.profit, true)}</strong>
              </div>
            ))}
          </div>
        </>
      )}

      <h3 className="ag-h">Senaste affärer</h3>
      {trades.length === 0 ? <div className="empty small">Inga stängda affärer {LABEL[period].toLowerCase()}</div> : (
        <div className="table-wrap">
          <table className="ptable">
            <thead><tr><th>Stängd</th><th>Typ</th><th>Lot</th><th>P/L</th><th>In → ut</th></tr></thead>
            <tbody>{trades.slice().reverse().slice(0, 30).map((t) => (
              <tr key={t.position_id} title={t.signal?.reason || t.ai?.reason || ""}>
                <td>{fmtTime(t.close_time)}</td>
                <td><span className={`badge ${t.side === "buy" ? "badge-buy" : "badge-sell"}`}>{t.side === "buy" ? "Köp" : "Sälj"}</span></td>
                <td className="num">{num(t.volume)}</td>
                <td className={`num strong ${tone(t.net_profit)}`}>{usd(t.net_profit, true)}</td>
                <td className="num">{t.open_price} → {t.close_price}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}

      <h3 className="ag-h">Aktivitet</h3>
      <Feed items={feed} height={200} empty="Inget har hänt än" />
    </Drawer>
  );
}

export type { AgentEvent };
