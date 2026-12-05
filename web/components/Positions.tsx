"use client";
import { useEffect, useRef, useState } from "react";
import { bridge } from "@/lib/api";
import { num, time, tone, usd } from "@/lib/format";
import { setFocusedPosition, useFocusedPosition } from "@/lib/focus";
import type { PendingOrder, Position, TPPlan, Trade } from "@/lib/types";
import { Flash } from "./Flash";
import { useSnap } from "./LiveProvider";
import { Segmented } from "./Segmented";
import { useToast } from "./Toast";

function PositionRow({ p, plan, focused, picking, picked, onPick }: {
  p: Position; plan?: TPPlan; focused: boolean; picking: boolean; picked: boolean; onPick: (t: number) => void;
}) {
  const { refresh } = useSnap();
  const toast = useToast();
  const [confirm, setConfirm] = useState(false);
  const [edit, setEdit] = useState(false);
  const [sl, setSl] = useState(String(p.sl ?? ""));
  const [tp, setTp] = useState(String(p.tp ?? ""));
  const [busy, setBusy] = useState(false);

  const run = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try {
      await fn();
      toast(ok);
      setEdit(false);
      await refresh();
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  const close = () => {
    if (!confirm) {
      setConfirm(true);
      setTimeout(() => setConfirm(false), 3000);
      return;
    }
    run(() => bridge(`positions/${p.ticket}/close`, { method: "POST" }), `Stängd ${usd(p.profit, true)}`);
  };
  const half = Math.floor(p.volume / 2 / 0.01 + 1e-9) * 0.01;
  const closeHalf = () =>
    run(() => bridge(`positions/${p.ticket}/close`, { method: "POST", body: JSON.stringify({ volume: Number(half.toFixed(2)) }) }),
      `Stängde ${half.toFixed(2)} lot`);
  const save = () =>
    run(() => bridge(`positions/${p.ticket}`, { method: "PATCH", body: JSON.stringify({ sl: sl ? Number(sl) : null, tp: tp ? Number(tp) : null }) }), "SL/TP uppdaterad");

  // a click on the row (not its buttons/fields) shows only this position on the charts; again = all
  // while choosing positions to close, a click on the row ticks it instead
  const pick = (e: React.MouseEvent) => {
    if ((e.target as HTMLElement).closest("button, a, input:not(.pick-box)")) return;
    if (picking) {
      if (!(e.target as HTMLElement).closest(".pick-box")) onPick(p.ticket);
      return;
    }
    setFocusedPosition(focused ? null : p.ticket);
  };
  return (
    <tr className={`pos-row ${focused && !picking ? "focused" : ""} ${picked ? "picked" : ""}`} onClick={pick}
      title={picking ? "Välj för att stänga" : focused ? "Visa alla positioner i diagrammet" : "Visa bara den här positionen i diagrammet"}>
      {picking && <td className="pick-cell"><input type="checkbox" className="pick-box" checked={picked} onChange={() => onPick(p.ticket)} aria-label={`Välj ${p.symbol} ${p.volume.toFixed(2)}`} /></td>}
      <td><span className={`badge badge-${p.side}`}>{p.side === "buy" ? "KÖP" : "SÄLJ"}</span></td>
      <td><strong>{p.symbol}</strong></td>
      <td className="num">{p.volume.toFixed(2)}</td>
      <td className="num">{num(p.price_open)}</td>
      <td className="num">{num(p.price_current)}</td>
      <td className="num">{edit ? <input className="input input-sm" value={sl} onChange={(e) => setSl(e.target.value)} /> : p.sl ? num(p.sl) : "–"}</td>
      <td className="num">
        {edit ? <input className="input input-sm" value={tp} onChange={(e) => setTp(e.target.value)} /> : p.tp ? num(p.tp) : "–"}
        {!edit && plan?.levels.map((lv) => (
          <div key={lv.idx} className={`tp-lv ${lv.done ? "done" : ""}`} title={lv.done ? "Taget" : "Delmål som bridgen stänger"}>
            TP{lv.idx} {num(lv.price)} · {lv.volume.toFixed(2)}{lv.done ? " ✓" : ""}
          </div>
        ))}
      </td>
      <td className="num"><Flash value={p.profit} className={`${tone(p.profit)} strong`}>{usd(p.profit, true)}</Flash></td>
      <td className="actions">
        {picking ? null : edit ? (
          <>
            <button className="btn btn-sm btn-primary" disabled={busy} onClick={save}>Spara</button>
            <button className="btn btn-sm" onClick={() => setEdit(false)}>Avbryt</button>
          </>
        ) : (
          <>
            <button className="btn btn-sm" onClick={() => setEdit(true)}>SL/TP</button>
            {half >= 0.01 && p.volume - half >= 0.01 - 1e-9 && (
              <button className="btn btn-sm" disabled={busy} onClick={closeHalf} title={`Stäng ${half.toFixed(2)} lot`}>½</button>
            )}
            <button className={`btn btn-sm ${confirm ? "btn-sell" : "btn-danger-ghost"}`} disabled={busy} onClick={close}>{confirm ? "Bekräfta" : "Stäng"}</button>
          </>
        )}
      </td>
    </tr>
  );
}

function OrderRow({ o }: { o: PendingOrder }) {
  const { refresh } = useSnap();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const cancel = async () => {
    setBusy(true);
    try {
      await bridge(`orders/${o.ticket}`, { method: "DELETE" });
      toast("Order borttagen");
      await refresh();
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  return (
    <tr>
      <td><span className={`badge badge-${o.side}`}>{o.side === "buy" ? "KÖP" : "SÄLJ"} {o.kind.toUpperCase()}</span></td>
      <td><strong>{o.symbol}</strong></td>
      <td className="num">{o.volume.toFixed(2)}</td>
      <td className="num">{num(o.price)}</td>
      <td className="num muted">{time(o.time)}</td>
      <td className="num">{o.sl ? num(o.sl) : "–"}</td>
      <td className="num">{o.tp ? num(o.tp) : "–"}</td>
      <td />
      <td className="actions"><button className="btn btn-sm btn-danger-ghost" disabled={busy} onClick={cancel}>Ta bort</button></td>
    </tr>
  );
}

// "Historik": closed trades of the account shown, newest first (the last 90 days, like the chart's clock button).
// Fetched when the tab is opened and again when a position closes.
const HISTORY_DAYS = 90;
const HISTORY_PAGE = 100;
function History({ openCount }: { openCount: number }) {
  const [trades, setTrades] = useState<Trade[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [shown, setShown] = useState(HISTORY_PAGE);
  useEffect(() => {
    let gone = false;
    bridge<Trade[]>(`trades?days=${HISTORY_DAYS}`)
      .then((t) => { if (!gone) { setTrades(t); setErr(null); } })
      .catch((e) => { if (!gone) setErr((e as Error).message); });
    return () => { gone = true; };
  }, [openCount]);
  if (err && !trades) return <div className="empty">Kunde inte hämta historiken: {err}</div>;
  if (!trades) return <div className="empty">Hämtar historik…</div>;
  if (!trades.length) return <div className="empty">Inga stängda affärer de senaste {HISTORY_DAYS} dagarna</div>;
  const total = trades.reduce((a, t) => a + t.net_profit, 0);
  const wins = trades.filter((t) => t.net_profit > 0).length;
  const digits = (v: number) => (Math.abs(v) >= 100 ? 2 : Math.abs(v) >= 10 ? 3 : 5);
  return (
    <>
      <div className="hist-sum small">
        <span><span className="muted">Affärer</span> <strong className="num">{trades.length}</strong></span>
        <span><span className="muted">Vinnare</span> <strong className="num">{Math.round((wins / trades.length) * 100)} %</strong></span>
        <span><span className="muted">Totalt</span> <strong className={`num ${tone(total)}`}>{usd(total, true)}</strong></span>
        <span className="muted">senaste {HISTORY_DAYS} dagarna</span>
      </div>
      <div className="table-wrap">
        <table className="ptable">
          <thead>
            <tr><th>Typ</th><th>Symbol</th><th>Lot</th><th>Öppning</th><th>Stängning</th><th>Stängd</th><th>P/L</th></tr>
          </thead>
          <tbody>
            {trades.slice(0, shown).map((t) => (
              <tr key={t.position_id} title={`Öppnad ${time(t.open_time)}${t.costs ? ` · avgifter ${usd(t.costs)}` : ""}${t.closed ? "" : " · delvis stängd"}`}>
                <td><span className={`badge badge-${t.side}`}>{t.side === "buy" ? "KÖP" : "SÄLJ"}</span></td>
                <td><strong>{t.symbol}</strong></td>
                <td className="num">{t.volume.toFixed(2)}</td>
                <td className="num">{num(t.open_price, digits(t.open_price))}</td>
                <td className="num">{num(t.close_price, digits(t.close_price))}</td>
                <td className="num muted">{time(t.close_time)}</td>
                <td className={`num strong ${tone(t.net_profit)}`}>{usd(t.net_profit, true)}</td>
              </tr>
            ))}
          </tbody>
        </table>
        {trades.length > shown && (
          <button className="link-btn hist-more" onClick={() => setShown(shown + HISTORY_PAGE)}>Visa fler ({trades.length - shown} till)</button>
        )}
      </div>
    </>
  );
}

// "Stäng positioner": all of them (asked twice) or the ones you tick
function CloseMenu({ positions, picking, picked, setPicking, clearPicked }: {
  positions: Position[]; picking: boolean; picked: Set<number>; setPicking: (v: boolean) => void; clearPicked: () => void;
}) {
  const { refresh } = useSnap();
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const [confirmAll, setConfirmAll] = useState(false);
  const [busy, setBusy] = useState(false);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const off = (e: PointerEvent) => { if (!ref.current?.contains(e.target as Node)) { setOpen(false); setConfirmAll(false); } };
    document.addEventListener("pointerdown", off);
    return () => document.removeEventListener("pointerdown", off);
  }, [open]);
  const closeMany = async (tickets: number[]) => {
    setBusy(true);
    let ok = 0, pnl = 0;
    const failed: string[] = [];
    for (const t of tickets) {
      const p = positions.find((x) => x.ticket === t);
      try {
        await bridge(`positions/${t}/close`, { method: "POST" });
        ok += 1;
        pnl += p?.profit ?? 0;
      } catch (e) {
        failed.push((e as Error).message);
      }
    }
    setBusy(false);
    setOpen(false);
    setConfirmAll(false);
    setPicking(false);
    clearPicked();
    toast(failed.length ? `Stängde ${ok} av ${tickets.length} – ${failed[0]}` : `Stängde ${ok} ${ok === 1 ? "position" : "positioner"} (${usd(pnl, true)})`, failed.length > 0);
    await refresh();
  };
  if (picking) {
    return (
      <div className="close-bar">
        <span className="small muted">{picked.size} valda</span>
        <button className="btn btn-sm" onClick={() => { setPicking(false); clearPicked(); }} disabled={busy}>Avbryt</button>
        <button className="btn btn-sm btn-sell" disabled={busy || picked.size === 0} onClick={() => closeMany([...picked])}>
          {busy ? "Stänger…" : `Stäng valda${picked.size ? ` (${picked.size})` : ""}`}
        </button>
      </div>
    );
  }
  return (
    <div className="close-menu" ref={ref}>
      <button className="btn btn-sm btn-danger-ghost" aria-haspopup="menu" aria-expanded={open} disabled={busy} onClick={() => { setOpen(!open); setConfirmAll(false); }}>
        Stäng<span className="cm-long"> positioner</span> ▾
      </button>
      {open && (
        <div className="menu-pop" role="menu">
          {confirmAll ? (
            <div className="close-confirm">
              <div className="small">Stänga <strong>alla {positions.length}</strong> positioner nu? Totalt {usd(positions.reduce((a, p) => a + p.profit, 0), true)}.</div>
              <div className="row" style={{ gap: 6, marginTop: 8 }}>
                <button className="btn btn-sm" onClick={() => setConfirmAll(false)} disabled={busy}>Avbryt</button>
                <button className="btn btn-sm btn-sell" onClick={() => closeMany(positions.map((p) => p.ticket))} disabled={busy}>{busy ? "Stänger…" : "Ja, stäng alla"}</button>
              </div>
            </div>
          ) : (
            <>
              <button role="menuitem" onClick={() => setConfirmAll(true)}>Stäng alla ({positions.length})</button>
              <button role="menuitem" onClick={() => { setOpen(false); setFocusedPosition(null); setPicking(true); }}>Välj vilka som ska stängas…</button>
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function Positions({ positions, orders, plans = [] }: { positions: Position[]; orders: PendingOrder[]; plans?: TPPlan[] }) {
  const [tab, setTab] = useState<"pos" | "ord" | "hist">("pos");
  const [picking, setPicking] = useState(false);
  const [picked, setPicked] = useState<Set<number>>(new Set());
  const togglePick = (t: number) => setPicked((s) => { const n = new Set(s); if (n.has(t)) n.delete(t); else n.add(t); return n; });
  useEffect(() => { // closed elsewhere: drop it from the choice; nothing left: leave choosing
    setPicked((s) => new Set([...s].filter((t) => positions.some((p) => p.ticket === t))));
    if (!positions.length) setPicking(false);
  }, [positions]);
  const focus = useFocusedPosition();
  useEffect(() => { // the picked position was closed: show all again
    if (focus != null && !positions.some((p) => p.ticket === focus)) setFocusedPosition(null);
  }, [focus, positions]);
  const empty = tab === "pos" ? positions.length === 0 : orders.length === 0;
  // a click anywhere in the panel outside the picked row (and its buttons) shows all positions again
  const clearFocus = (e: React.MouseEvent) => {
    if (focus == null) return;
    if ((e.target as HTMLElement).closest("tr.pos-row, button, input, a, [role=tab], .menu-pop")) return;
    setFocusedPosition(null);
  };
  return (
    <div className="positions" onClick={clearFocus}>
      <div className="positions-head">
        <Segmented<"pos" | "ord" | "hist">
          label="Visa"
          value={tab}
          onChange={setTab}
          options={[{ value: "pos", label: `Positioner ${positions.length || ""}` }, { value: "ord", label: `Ordrar ${orders.length || ""}` },
            { value: "hist", label: "Historik" }]}
        />
        <span className="spacer" />
        {tab === "pos" && positions.length > 0 && (
          <CloseMenu positions={positions} picking={picking} picked={picked} setPicking={setPicking} clearPicked={() => setPicked(new Set())} />
        )}
      </div>
      {tab === "hist" ? <History openCount={positions.length} /> : empty ? (
        <div className="empty">{tab === "pos" ? "Inga öppna positioner" : "Inga väntande ordrar"}</div>
      ) : (
        <div className="table-wrap">
          <table className="ptable">
            <thead>
              <tr>
                {tab === "pos" && picking && <th className="pick-cell" />}
                <th>Typ</th><th>Symbol</th><th>Lot</th><th>{tab === "pos" ? "Öppning" : "Pris"}</th><th>{tab === "pos" ? "Nu" : "Lagd"}</th>
                <th>SL</th><th>TP</th><th>{tab === "pos" ? "P/L" : ""}</th><th />
              </tr>
            </thead>
            <tbody>
              {tab === "pos" ? positions.map((p) => <PositionRow key={p.ticket} p={p} plan={plans.find((x) => x.ticket === p.ticket)} focused={focus === p.ticket}
                picking={picking} picked={picked.has(p.ticket)} onPick={togglePick} />) : orders.map((o) => <OrderRow key={o.ticket} o={o} />)}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
