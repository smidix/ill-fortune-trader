"use client";
import { Select } from "./Select";
import { useEffect, useMemo, useRef, useState } from "react";
import { playSound } from "@/lib/sounds";
import { bridge } from "@/lib/api";
import { num, usd } from "@/lib/format";
import type { Side, Snapshot } from "@/lib/types";
import { Flash } from "./Flash";
import { Toggle } from "./Toggle";
import { useLive } from "./LiveProvider";
import { Segmented } from "./Segmented";
import { useToast } from "./Toast";

type Kind = "market" | "limit" | "stop";
type Preview = { ok: true; risk_at_sl: number | null; remaining_loss_allowance: number } | { ok: false; code: string; message: string };

// Quick stops as a loss in dollars at the chosen lot size: the SL price is worked out from the contract size
const SL_USD = [30, 50, 100];
const LOT_QUICK = [0.1];
const KIND_LABEL: Record<Kind, string> = { market: "Marknad", limit: "Limit", stop: "Stop" };

export function OrderTicket({ snap, symbol, onSymbol }: { snap: Snapshot; symbol: string; onSymbol: (s: string) => void }) {
  const { ticks, refresh } = useLive();
  const toast = useToast();
  const maxLot = snap.status.rules.max_lot_by_symbol?.[symbol] ?? snap.status.rules.max_lot;
  const [kind, setKind] = useState<Kind>("market");
  const [side, setSide] = useState<Side>("buy");
  const [volume, setVolume] = useState(Math.min(0.01, maxLot));
  useEffect(() => setVolume((v) => Math.min(v, maxLot)), [maxLot]); // each symbol has its own cap
  const [price, setPrice] = useState("");
  const [sl, setSl] = useState("");
  const [tpOn, setTpOn] = useState(false);
  const [tp, setTp] = useState("");
  const [tp1On, setTp1On] = useState(false); // partial take profit before the final TP
  const [tp1, setTp1] = useState("");
  const [tp1Pct, setTp1Pct] = useState<"25" | "50" | "75">("50");
  const [breakeven, setBreakeven] = useState(true);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [busy, setBusy] = useState(false);

  const tick = ticks[symbol];
  const market = tick ? (side === "buy" ? tick.ask : tick.bid) : null;
  const entry = kind === "market" ? market : Number(price) || null;
  const locked = snap.status.locked;
  // own (manual) positions and pending orders against the server's max - agents' (agent:<id>) don't count
  const manual = (c?: string) => !(c ?? "").startsWith("agent:");
  const openNow = snap.positions.filter((p) => manual(p.comment)).length + snap.orders.filter((o) => manual(o.comment)).length;
  const maxOpen = snap.status.rules.max_open_positions;

  useEffect(() => {
    setSl("");
    setSlUsd(null);
    setTp("");
    setTp1("");
    setPrice("");
  }, [symbol, side, kind]);

  const body = useMemo(
    () => ({
      symbol, side, kind, volume,
      price: kind === "market" ? null : Number(price) || null,
      sl: sl ? Number(sl) : null,
      tp: tpOn && tp ? Number(tp) : null,
    }),
    [symbol, side, kind, volume, price, sl, tp, tpOn],
  );

  useEffect(() => {
    if (!sl) return setPreview(null);
    const t = setTimeout(() => {
      bridge<Preview>("orders/preview", { method: "POST", body: JSON.stringify(body) }).then(setPreview).catch(() => setPreview(null));
    }, 250);
    return () => clearTimeout(t);
  }, [body, sl, snap.positions.length, snap.orders.length, locked]);

  // does the account have free margin for this size? (the broker refuses with "No money" otherwise)
  const [margin, setMargin] = useState<{ required: number; free: number; ok: boolean; max_volume: number } | null>(null);
  const marginPrice = kind === "market" ? null : Number(price) || null;
  useEffect(() => {
    const t = setTimeout(() => {
      const q = new URLSearchParams({ symbol, side, volume: volume.toFixed(2), ...(marginPrice ? { price: String(marginPrice) } : {}) });
      bridge<{ required: number; free: number; ok: boolean; max_volume: number }>(`orders/margin?${q}`).then(setMargin).catch(() => setMargin(null));
    }, 250);
    return () => clearTimeout(t);
  }, [symbol, side, volume, marginPrice, snap.positions.length, snap.orders.length]);

  const slDist = entry && sl ? Math.abs(entry - Number(sl)) : null;
  const risk = preview && preview.ok ? preview.risk_at_sl : null;
  const reward = risk && slDist && tpOn && tp && entry ? (risk * Math.abs(Number(tp) - entry)) / slDist : null;
  const rr = reward && risk ? reward / risk : null;

  // SL from a dollar amount: loss = contract size × lot × price distance (USD-quoted instruments)
  const [contract, setContract] = useState<{ size: number; digits: number } | null>(null);
  useEffect(() => {
    setContract(null);
    bridge<{ contract_size: number; digits: number }>(`symbols/${encodeURIComponent(symbol)}`)
      .then((sp) => setContract({ size: sp.contract_size, digits: sp.digits })).catch(() => {});
  }, [symbol]);
  const [slUsd, setSlUsd] = useState<number | null>(null); // the chip in use; a typed SL clears it
  const slFromUsd = (usdLoss: number) => {
    if (!entry || !contract || !(contract.size * volume)) return;
    const d = usdLoss / (contract.size * volume);
    setSl((side === "buy" ? entry - d : entry + d).toFixed(contract.digits || 2));
    setSlUsd(usdLoss);
  };
  useEffect(() => { if (slUsd) slFromUsd(slUsd); }, [volume]); // eslint-disable-line react-hooks/exhaustive-deps -- same dollars at a new lot size
  const setRR = (r: number) => {
    if (!entry || !slDist) return;
    setTpOn(true);
    setTp((side === "buy" ? entry + slDist * r : entry - slDist * r).toFixed(2));
  };
  const setTp1RR = (r: number) => entry && slDist && setTp1((side === "buy" ? entry + slDist * r : entry - slDist * r).toFixed(2));
  const tp1Vol = Math.floor((volume * Number(tp1Pct)) / 100 / 0.01 + 1e-9) * 0.01;
  const tp1Possible = tp1Vol >= 0.01 - 1e-9 && volume - tp1Vol >= 0.01 - 1e-9;
  const tp1Reward = risk && slDist && tp1 && entry ? (risk * Math.abs(Number(tp1) - entry) * (tp1Vol / volume)) / slDist : null;
  const nudgePrice = (dir: number) => {
    const base = Number(price) || market || 0;
    const step = symbol.startsWith("BTC") ? 10 : 0.5;
    setPrice((base + dir * step).toFixed(2));
  };
  // quick lot button: the first click sets 0,1 lot, each further click adds 0,1 (0,3 = three clicks); any other
  // change of the lot starts over
  const quickLot = useRef<number | null>(null);
  const addQuick = (q: number) => {
    const base = quickLot.current !== null && Math.abs(quickLot.current - volume) < 1e-9 ? volume : 0;
    const v = Math.min(maxLot, Math.round((base + q) * 100) / 100);
    quickLot.current = v;
    setVolume(v);
  };
  const stepVol = (dir: number) => setVolume((v) => Math.min(maxLot, Math.max(0.01, Math.round((v + dir * 0.01) * 100) / 100)));

  const submit = async () => {
    setBusy(true);
    try {
      const res = await bridge<{ result: { position?: number; order?: number } }>("orders", { method: "POST", body: JSON.stringify(body) });
      toast(kind === "market" ? `${side === "buy" ? "Köpt" : "Sålt"} ${volume.toFixed(2)} ${symbol}` : `${KIND_LABEL[kind]}order lagd @ ${price}`);
      const ticket = res.result?.position ?? res.result?.order;
      if (tpOn && tp1On && tp1 && ticket && tp1Possible) {
        // the partial take profit is run by the bridge (MT5 only has one TP per position)
        await bridge(`positions/${ticket}/tp-plan`, {
          method: "PUT",
          body: JSON.stringify({ levels: [{ price: Number(tp1), volume: Number(tp1Vol.toFixed(2)) }], breakeven }),
        }).then(() => toast(`TP1: ${tp1Vol.toFixed(2)} lot @ ${tp1}${breakeven ? " · SL till entry efter" : ""}`))
          .catch((e) => toast(`Ordern lades, men TP1 kunde inte sättas: ${(e as Error).message}`, true));
      }
      setSl("");
      setSlUsd(null);
      setTp("");
      setTp1("");
      setPrice("");
      await refresh();
    } catch (e) {
      toast((e as Error).message, true);
      playSound("rejected");
    } finally {
      setBusy(false);
    }
  };

  const noMargin = margin !== null && !margin.ok;
  const blocked = locked || !sl || busy || (kind !== "market" && !price) || (preview !== null && !preview.ok) || noMargin;
  const verb = side === "buy" ? "Köp" : "Sälj";

  return (
    <div className="ticket">
      <div className="ticket-top">
        <Select className="select" value={symbol} onChange={(e) => onSymbol(e.target.value)} aria-label="Symbol">
          {snap.symbols.map((s) => <option key={s} value={s}>{s}</option>)}
        </Select>
        <Segmented<Kind> label="Ordertyp" value={kind} onChange={setKind} options={(["market", "limit", "stop"] as Kind[]).map((k) => ({ value: k, label: KIND_LABEL[k] }))} />
      </div>

      <div className="side-tiles">
        <button type="button" className={`side-tile sell ${side === "sell" ? "on" : ""}`} onClick={() => setSide("sell")} aria-pressed={side === "sell"}>
          <span className="tile-label"><span className="tile-arrow" aria-hidden>▼</span>Sälj</span>
          {tick ? <Flash value={tick.bid} className="tile-px">{num(tick.bid)}</Flash> : <span className="tile-px">–</span>}
        </button>
        <span className="spread num" title="Spread">{tick ? num(tick.ask - tick.bid) : ""}</span>
        <button type="button" className={`side-tile buy ${side === "buy" ? "on" : ""}`} onClick={() => setSide("buy")} aria-pressed={side === "buy"}>
          <span className="tile-label">Köp<span className="tile-arrow" aria-hidden>▲</span></span>
          {tick ? <Flash value={tick.ask} className="tile-px">{num(tick.ask)}</Flash> : <span className="tile-px">–</span>}
        </button>
      </div>

      <div className="ticket-grid">
        <div className="field">
          <label>
            <span>Lot</span>
            <span className="lot-quick">
              {LOT_QUICK.map((q) => (
                <button key={q} type="button" className="chip" disabled={volume >= maxLot - 1e-9 && quickLot.current === volume}
                  title={`Första klicket: ${q.toFixed(2).replace(".", ",")} lot, varje klick till: +${q.toFixed(2).replace(".", ",")}`} onClick={() => addQuick(q)}>
                  {q.toFixed(1).replace(".", ",")}
                </button>
              ))}
              <span>max {maxLot.toFixed(2)}</span>
            </span>
          </label>
          <div className="stepper">
            <button type="button" onClick={() => stepVol(-1)} aria-label="Minska">−</button>
            <input inputMode="decimal" value={volume.toFixed(2)} onChange={(e) => { const v = Number(e.target.value.replace(",", ".")); if (!Number.isNaN(v)) setVolume(Math.min(maxLot, Math.max(0.01, v))); }} />
            <button type="button" onClick={() => stepVol(1)} aria-label="Öka">+</button>
          </div>
          {margin && (
            <span className={`small ${margin.ok ? "muted" : "neg"}`}>
              Marginal {num(margin.required)} av {usd(margin.free)}
            </span>
          )}
        </div>
        {kind !== "market" ? (
          <div className="field">
            <label><span>{KIND_LABEL[kind]}pris</span><button type="button" className="link-btn" onClick={() => market && setPrice(market.toFixed(2))}>marknad</button></label>
            <div className="stepper">
              <button type="button" onClick={() => nudgePrice(-1)} aria-label="Lägre">−</button>
              <input inputMode="decimal" placeholder={market ? num(market) : "Pris"} value={price} onChange={(e) => setPrice(e.target.value.replace(",", "."))} />
              <button type="button" onClick={() => nudgePrice(1)} aria-label="Högre">+</button>
            </div>
          </div>
        ) : (
          <div className="field">
            <label>Pris</label>
            <div className="readonly num">{market ? num(market) : "–"} <span className="muted small">marknad</span></div>
          </div>
        )}
      </div>

      <div className="sltp">
        <div className="sltp-head">
          <span>Stop loss</span>
          <span className="chips">{SL_USD.map((d) => (
            <button key={d} type="button" className="chip" aria-pressed={slUsd === d} disabled={!entry || !contract} title={`SL där affären förlorar ${d} USD med ${volume.toFixed(2)} lot`} onClick={() => slFromUsd(d)}>−{d} $</button>
          ))}</span>
          <Toggle on locked label="Stop loss" />
        </div>
        <div className="sltp-row">
          <input className="input" inputMode="decimal" placeholder="SL-pris" value={sl} onChange={(e) => { setSl(e.target.value.replace(",", ".")); setSlUsd(null); }} />
          <span className="sltp-val neg num">{risk !== null ? `−${usd(risk)}` : ""}</span>
        </div>
      </div>

      <div className={`sltp ${tpOn ? "" : "off"}`}>
        <div className="sltp-head">
          <span>Take profit</span>
          <span className="chips">{[1, 2, 3].map((r) => <button key={r} type="button" className="chip" disabled={!slDist} onClick={() => setRR(r)}>1:{r}</button>)}</span>
          <Toggle on={tpOn} onChange={setTpOn} label="Take profit" />
        </div>
        {tpOn && (
          <div className="sltp-row">
            <input className="input" inputMode="decimal" placeholder={tp1On ? "Slut-TP (resten)" : "TP-pris"} value={tp} onChange={(e) => setTp(e.target.value.replace(",", "."))} />
            <span className="sltp-val pos num">{reward !== null ? `+${usd(tp1On && tp1Possible ? (reward * (volume - tp1Vol)) / volume : reward)}` : ""}</span>
          </div>
        )}
        {tpOn && (
          <div className="tp1">
            <div className="sltp-head">
              <span>Delmål TP1</span>
              {tp1On && <span className="chips">{[1, 1.5, 2].map((r) => <button key={r} type="button" className="chip" disabled={!slDist} onClick={() => setTp1RR(r)}>1:{r}</button>)}</span>}
              <span className="spacer" />
              <Toggle on={tp1On} onChange={setTp1On} label="Delmål TP1" />
            </div>
            {tp1On && (
              <>
                <div className="sltp-row">
                  <input className="input" inputMode="decimal" placeholder="TP1-pris" value={tp1} onChange={(e) => setTp1(e.target.value.replace(",", "."))} />
                  <span className="sltp-val pos num">{tp1Reward !== null ? `+${usd(tp1Reward)}` : ""}</span>
                </div>
                <div className="tp1-opts">
                  <Segmented<"25" | "50" | "75"> label="Andel vid TP1" value={tp1Pct} onChange={setTp1Pct}
                    options={[{ value: "25", label: "25 %" }, { value: "50", label: "50 %" }, { value: "75", label: "75 %" }]} />
                  <label className="tp1-be"><Toggle on={breakeven} onChange={setBreakeven} label="SL till entry efter TP1" /><span>SL till entry efter TP1</span></label>
                </div>
                <div className="small muted">
                  {tp1Possible ? `Stänger ${tp1Vol.toFixed(2)} lot vid TP1, resten (${(volume - tp1Vol).toFixed(2)}) går mot slut-TP.` : "Kräver större lot – både delen och resten måste vara minst 0,01."}
                </div>
              </>
            )}
          </div>
        )}
      </div>

      {noMargin && (
        <div className="notice notice-err">
          Marginalen räcker inte: {volume.toFixed(2)} lot kräver {usd(margin!.required)}, men bara {usd(margin!.free)} är ledigt.{" "}
          {margin!.max_volume > 0
            ? <button type="button" className="link-btn" onClick={() => setVolume(Math.min(maxLot, margin!.max_volume))}>Använd {Math.min(maxLot, margin!.max_volume).toFixed(2)} lot</button>
            : "Stäng en position eller sätt in pengar."}
        </div>
      )}
      {preview && !preview.ok && <div className="notice notice-err">{preview.message}</div>}
      <div className="ticket-sum num">
        <div><span className="muted">Risk</span><strong>{risk !== null ? usd(risk) : "–"}</strong></div>
        <div><span className="muted">R:R</span><strong>{rr ? `1:${rr.toFixed(1)}` : "–"}</strong></div>
        <div><span className="muted">Kvar idag</span><strong>{usd(snap.status.remaining_loss_allowance)}</strong></div>
        <div title={`Max ${maxOpen} egna affärer samtidigt – väntande ordrar räknas in`}><span className="muted">Öppna</span>
          <strong className={openNow >= maxOpen ? "neg" : ""}>{openNow} / {maxOpen}</strong></div>
      </div>

      <button className={`btn btn-lg btn-go ${side === "buy" ? "btn-buy" : "btn-sell"}`} disabled={blocked} onClick={submit}>
        {busy && <span className="spin" aria-hidden />}
        {locked ? "Låst för idag" : busy ? "Skickar…" : kind === "market" ? `${verb} ${volume.toFixed(2)} ${symbol}` : `${verb} ${KIND_LABEL[kind].toLowerCase()} ${volume.toFixed(2)} @ ${price || "–"}`}
      </button>
    </div>
  );
}
