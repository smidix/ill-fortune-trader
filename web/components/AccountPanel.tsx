"use client";
import { useEffect, useState } from "react";
import { Help } from "./Help";
import { usd, tone } from "@/lib/format";
import type { Snapshot } from "@/lib/types";
import { Flash } from "./Flash";
import { IconCheck, IconLock } from "./Icons";

export function StatusBanner({ snap }: { snap: Snapshot }) {
  const st = snap.status;
  if (st.locked) {
    return (
      <div className="banner banner-lock" role="status">
        <span className="icon"><IconLock /></span>
        <div>
          <strong>Handeln är låst för idag</strong>
          <span className="small muted">{st.lock_reason}. Stängning av positioner fungerar fortfarande.</span>
        </div>
      </div>
    );
  }
  if (st.target_reached) {
    return (
      <div className="banner banner-done" role="status">
        <span className="icon"><IconCheck /></span>
        <div>
          <strong>Klar för idag</strong>
          <span className="small muted">Dagsmålet ({usd(st.rules.profit_target_min)}–{usd(st.rules.profit_target_max)}) är nått. Bra jobbat – stäng datorn.</span>
        </div>
      </div>
    );
  }
  return null;
}

export function AccountPanel({ snap }: { snap: Snapshot }) {
  const { account: a, status: st } = snap;
  const limit = st.rules.daily_loss_limit;
  const max = Math.max(limit, st.rules.profit_target_max);
  const clamp = Math.max(-max, Math.min(max, st.pnl_today));
  const w = (Math.abs(clamp) / max) * 50;
  const pnlColor = st.pnl_today >= 0 ? "var(--green)" : "var(--red)";
  // the arrow at the bottom folds the details away: equity, today and floating P/L stay (remembered per device)
  const [open, setOpen] = useState(true);
  useEffect(() => { try { if (localStorage.getItem("account-open") === "0") setOpen(false); } catch {} }, []);
  const toggle = () => {
    setOpen((o) => {
      try { localStorage.setItem("account-open", o ? "0" : "1"); } catch {}
      return !o;
    });
  };
  const floating = <div className="kv"><span>Flytande</span><span className={`num ${tone(a.profit)}`}>{usd(a.profit, true)}</span></div>;
  return (
    <div className="account">
      <StatusBanner snap={snap} />
      <div className="small muted">Equity</div>
      <div className="big"><Flash value={a.equity}>{usd(a.equity)}</Flash></div>

      <div style={{ marginTop: 14 }} className="row">
        <span className="muted">Idag</span>
        <span className={`spacer`} />
        <Flash value={st.pnl_today} className={tone(st.pnl_today)}>
          <strong style={{ fontSize: 16 }}>{usd(st.pnl_today, true)}</strong>
        </Flash>
      </div>
      <div className="pnl-track" aria-hidden>
        <div className="pnl-target" style={{ left: `${50 + (st.rules.profit_target_min / max) * 50}%`, width: `${((st.rules.profit_target_max - st.rules.profit_target_min) / max) * 50}%` }} />
        <div className="pnl-fill" style={{ background: pnlColor, left: clamp >= 0 ? "50%" : `${50 - w}%`, width: `${w}%` }} />
        <div className="pnl-mid" />
      </div>
      <div className="pnl-scale num">
        <span>−{limit}</span>
        <span>0</span>
        <span>+{st.rules.profit_target_max}</span>
      </div>

      {!open && <div style={{ marginTop: 12 }}>{floating}</div>}
      {open && <div style={{ marginTop: 12 }}>
        <div className="kv"><span>Saldo</span><span className="num">{usd(a.balance)}</span></div>
        {(a.credit ?? 0) !== 0 && (
          <div className="kv"><span className="lbl-help">Kredit<Help>Bonus/kredit från brokern. Den räknas in i equity och kan användas som marginal, men är inte dina pengar och kan inte tas ut.</Help></span><span className="num">{usd(a.credit ?? 0)}</span></div>
        )}
        {floating}
        <div className="kv"><span>Fri marginal</span><span className="num">{usd(a.margin_free)}</span></div>
        {(st.other_accounts?.length ?? 0) > 0 && st.pnl_today_all !== undefined && (
          <div className="kv">
            <span className="lbl-help">Alla konton idag<Help>Förlustgränsen gäller dina egna affärer på alla riktiga konton tillsammans (demokonton räknas för sig och syns inte här). Här räknas dagens resultat på {st.other_accounts!.length === 1 ? "ditt andra konto" : `dina ${st.other_accounts!.length} andra konton`} in, som det senast sågs.</Help></span>
            <span className={`num ${tone(st.pnl_today_all)}`}>{usd(st.pnl_today_all, true)}</span>
          </div>
        )}
        <div className="kv"><span>Kvar till förlustgräns</span><span className="num">{usd(st.remaining_loss_allowance)}</span></div>
      </div>}
      <button type="button" className="acc-toggle" aria-expanded={open} onClick={toggle}
        aria-label={open ? "Dölj detaljer" : "Visa saldo, kredit, marginal och förlustgräns"} title={open ? "Dölj detaljer" : "Visa detaljer"}>
        <svg viewBox="0 0 24 24" className={open ? "up" : ""}><path d="M6 9l6 6 6-6" /></svg>
      </button>
    </div>
  );
}
