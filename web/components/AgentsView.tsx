"use client";
import { Select } from "./Select";
import { Help } from "./Help";
import { AgentSheet } from "./AgentSheet";
import { AgentAvatar } from "./AgentAvatar";
import { Drawer } from "./Drawer";
import { AgentOverview } from "./AgentOverview";
import { Lab } from "./Lab";
import { Feed, type FeedItem } from "./Feed";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { bridge } from "@/lib/api";
import { num, time as fmtTime, tone, usd } from "@/lib/format";
import type {
  Agent,
  AgentEvent,
  AgentWhy,
  AIProviderId,
  AIStrategy,
  AITestRun,
  BacktestResult,
  SavedAccount,
  Strategy,
  StrategyConfig,
  StrategyTemplate,
  TemplateId,
} from "@/lib/types";
import { IconPlus, IconTrash } from "./Icons";
import dynamic from "next/dynamic";
// recharts is heavy: only loaded when a backtest result is shown
const EquityChart = dynamic(() => import("./JournalCharts").then((m) => m.EquityChart), { ssr: false, loading: () => <div className="chart-ph" /> });
import { Segmented } from "./Segmented";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";
import { DateField } from "./DateField";
import { HoursField } from "./HoursField";

type Templates = { templates: Record<TemplateId, StrategyTemplate>; symbols: string[]; timeframes: string[]; max_lot: number };
type Accounts = { current: number; accounts: SavedAccount[] };

const WEEKDAYS = ["Mån", "Tis", "Ons", "Tor", "Fre", "Lör", "Sön"];
const KIND_LABEL: Record<AgentEvent["kind"], string> = {
  signal: "Signal", skip: "Avstod", ai: "AI", order: "Order", close: "Stängde", error: "Fel", info: "Info",
};

function blank(t: Templates, template: TemplateId = "ema_cross"): StrategyConfig {
  const tpl = t.templates[template];
  return {
    name: tpl.label,
    template,
    symbol: t.symbols[0],
    timeframe: "M15",
    params: Object.fromEntries(tpl.params.map((p) => [p.key, p.default])),
    risk: { atr_period: 14, sl_atr: 1.5, tp_atr: 3, sizing: "fixed", lot: 0.01, risk_usd: 20 },
    filters: { hours_from: 8, hours_to: 22, weekdays: [0, 1, 2, 3, 4], close_on_opposite: false, max_positions: 1 },
    ai_filter: { enabled: false, provider: "claude", instructions: "" },
    ...(template === "custom" ? { rules: { long: "crosses_above(ema(9), ema(21)) and rsi(14) < 70", short: "", exit_long: "", exit_short: "" } } : {}),
    ...(template === "ai" ? { ai_strategy: { provider: "claude" as AIProviderId, instructions: "" }, timeframe: "M15" } : {}),
    ...(template === "asia_sweep" ? {
      timeframe: "M5",
      risk: { atr_period: 14, sl_atr: 1.5, tp_atr: 0, sizing: "risk" as const, lot: 0.01, risk_usd: 20, sl_buffer_atr: 0.1, tp_r: 2 },
      filters: { hours_from: 9, hours_to: 22, weekdays: [0, 1, 2, 3, 4], close_on_opposite: false, max_positions: 1, close_hour: 22,
        news: { enabled: true, before: 30, after: 30, impact: "high" as const } },
    } : {}),
  };
}

function summary(s: StrategyConfig, t: Templates | null): string {
  const tpl = t?.templates[s.template];
  const params = tpl ? tpl.params.map((p) => `${p.label.replace(/ \(.*\)/, "")} ${s.params[p.key]}`).join(", ") : "";
  const size = s.risk.sizing === "fixed" ? `${num(s.risk.lot)} lot` : `risk ${usd(s.risk.risk_usd)}`;
  if (s.template === "custom") return `Egen regel · ${s.symbol} ${s.timeframe} · köp: ${s.rules?.long || "–"} · sälj: ${s.rules?.short || "–"}`;
  if (s.template === "ai") return `AI-styrd · ${s.symbol} ${s.timeframe} · ${(s.ai_strategy?.instructions ?? "").slice(0, 90)}…`;
  const sl = s.template === "asia_sweep" ? "SL vid svepet" : s.risk.sl_mode === "swing" ? `SL swing ${s.risk.swing_bars ?? 10}` : `SL ${s.risk.sl_atr}×ATR`;
  const tp = s.risk.tp_r ? ` · TP ${s.risk.tp_r}R` : s.risk.tp_atr ? ` · TP ${s.risk.tp_atr}×ATR` : "";
  const extra = [s.filters.news?.enabled ? "nyhetsfilter" : "", s.filters.close_hour ? `stänger kl ${s.filters.close_hour}` : "",
    s.filters.cooldown_bars ? `väntar ${s.filters.cooldown_bars} staplar` : ""].filter(Boolean).join(" · ");
  return `${tpl?.label ?? s.template} · ${s.symbol} ${s.timeframe} · ${params} · ${sl}${tp} · ${size}${s.ai_filter.enabled ? " · AI-filter" : ""}${extra ? ` · ${extra}` : ""}`;
}

const acctLabel = (a: Accounts | null, login: number) => {
  const x = a?.accounts.find((y) => y.login === login);
  return x?.label ? `${x.label} (#${login})` : `#${login}`;
};

function NumField({ label, value, onChange, step = 1, min, max, hint, help }: {
  label: string; value: number; onChange: (v: number) => void; step?: number; min?: number; max?: number; hint?: string; help?: ReactNode;
}) {
  return (
    <div className="field">
      <label className="lbl-help">{label}{help && <Help>{help}</Help>}</label>
      <input className="input" type="number" inputMode="decimal" value={Number.isFinite(value) ? value : ""} step={step} min={min} max={max}
        onChange={(e) => onChange(e.target.value === "" ? NaN : Number(e.target.value))} />
      {hint && <span className="small muted">{hint}</span>}
    </div>
  );
}

// ---- explanations shown behind the "?" -------------------------------------------
const PARAM_HELP: Record<string, ReactNode> = {
  fast: "Antal staplar i det snabba glidande medelvärdet (EMA). Lägre = reagerar snabbare, men ger fler falska signaler.",
  slow: "Antal staplar i det långsamma medelvärdet. Köp-signal när den snabba korsar upp genom den här, sälj när den korsar ner.",
  trend: "Ett långt medelvärde som visar huvudtrenden. Över det tas bara köp, under det bara sälj. 200 är vanligt. 0 stänger av filtret.",
  period: "Hur många staplar RSI räknas på. 14 är standard. Lägre = känsligare.",
  low: "RSI under den här nivån räknas som översålt. Köp-signal när RSI vänder upp igen över nivån.",
  high: "RSI över den här nivån räknas som överköpt. Sälj-signal när RSI vänder ner igen under nivån.",
  asia_from: "När Asia-sessionen börjar (svensk tid). Dess högsta och lägsta pris blir de nivåer som svepas.",
  asia_to: "När Asia-sessionen slutar. Efter det letar strategin efter ett svep av toppen eller botten.",
  swing: "Hur tydlig en swing måste vara: antal staplar på var sida som ska vara lägre (topp) eller högre (botten). 2 är vanligt.",
  max_wait: "Hur många staplar efter svepet CHOCH (strukturbrottet) får komma. Längre = fler men sämre affärer.",
  bias: "H1-trendens struktur (högre/lägre toppar och bottnar). 1 = handla inte emot den, 2 = handla bara med den, 0 = av.",
  fvg: "1 = kräver en fair value gap (prislucka) i vändningen efter svepet – ett tecken på kraftfull rörelse.",
  lookback: "Hur många staplar bakåt som räknas. Köp när priset stänger över högsta high under den perioden, sälj när det stänger under lägsta low.",
};
const HELP = {
  name: "Bara för dig – syns i listan och i notiser.",
  symbol: "Instrumentet strategin handlar, t.ex. guld (XAUUSD).",
  timeframe: "Stapelstorlek strategin tittar på. Agenten kollar en gång per stängd stapel: M15 = var 15:e minut, H1 = varje timme. Kortare = fler men brusigare signaler.",
  atr: "ATR (Average True Range) = hur mycket priset normalt rör sig per stapel. SL och TP sätts som en multipel av ATR, så avstånden anpassar sig efter hur volatil marknaden är.",
  sl: "Stop loss-avstånd i ATR. 1,5 betyder att SL läggs 1,5 × ATR från entry. Större = mer utrymme men större förlust om den slås ut.",
  tp: "Take profit-avstånd i ATR. 3 med SL 1,5 betyder att du siktar på dubbla risken (2R). 0 = ingen TP, positionen stängs av motsignal eller SL.",
  sizing: "Fast: samma lot varje gång. Risk i USD: lotten räknas ut så att du förlorar ungefär det beloppet om SL slås ut.",
  lot: "Positionens storlek. 0,01 lot guld ≈ 1 USD per 1 dollars prisrörelse. Agentens egen max lot (på agenten) gäller ovanpå – reglerna för manuell handel gäller inte strategier.",
  risk: "Hur mycket du är beredd att förlora per affär om SL slås ut. Lotten räknas ut från avståndet till SL, men blir aldrig större än agentens max lot.",
  hours: "Agenten öppnar bara nya affärer mellan de här klockslagen (svensk tid). Öppna positioner sköts ändå hela tiden.",
  days: "Dagar då agenten får öppna nya affärer.",
  maxPositions: "Hur många positioner (och väntande ordrar) den här agenten får ha öppna samtidigt. 1 = en åt gången: nya signaler ignoreras tills positionen är stängd. Kontots regel på servern gäller ovanpå, och risken i alla öppna positioner räknas mot dagens förlustgräns.",
  opposite: "Om strategin ger signal åt andra hållet stängs agentens position direkt, i stället för att vänta på SL eller TP.",
  aiFilter: "Innan varje affär får AI:n se signalen, de senaste staplarna och dina instruktioner och säger ja eller nej. Bra för att sortera bort uppenbart dåliga lägen. Kostar ett AI-anrop per signal.",
  slMode: "ATR: SL ett fast antal ATR från entry. Swing: SL strax bortom senaste lägsta botten (köp) eller högsta topp (sälj) – där marknaden visat att den vänder. Oftast närmare än en ATR-SL, så en liten risk räcker till minsta lot.",
  swingBars: "Hur många staplar bakåt (inklusive signalstapeln) SL letar efter lägsta botten / högsta topp.",
  slBuffer: "Lite extra avstånd bortom swingen/svepets extrem, i ATR, så att SL inte slås ut av en enstaka spik. 0,1 är vanligt.",
  tpR: "Take profit som en multipel av risken: 2 = TP dubbelt så långt bort som SL. Följer SL-avståndet automatiskt. 0 = använd TP × ATR i stället.",
  closeHour: "Agentens öppna positioner stängs vid det här klockslaget (svensk tid), t.ex. 22 för att inte ha något öppet över natten och dygnsskiftet. 0 = aldrig.",
  noLimit: "En limitentry köper under priset (eller säljer över det) och fylls bara om priset rör sig mot idén först – ofta precis när rekylen blir en vändning. Påslaget får AI:n bara gå in direkt eller med en stoppentry bortom en nivå, så att priset först bekräftar riktningen. AI:n får veta regeln och limitentries hoppas över, i testerna och live.",
  minSlAtr: "Hoppa över affärer där SL ligger närmare entryn än så här många ATR – en så tät stopp tas av vanligt brus innan idén hunnit prövas. 1 betyder minst en normal stapels rörelse. AI:n får veta gränsen. Gäller både i testerna och live.",
  minRr: "Hoppa över affärer där TP ligger närmare än så här många gånger risken (avståndet till SL). 1,5 betyder att en vinnare ska ge minst 1,5 gånger det en förlorare kostar. Med en spärr måste AI:n alltid sätta TP. Gäller både i testerna och live.",
  maxPos: "Hur många affärer strategin får ha öppna samtidigt. Över 1 kan den lägga till i samma riktning när ett nytt läge kommer (DCA) – varje affär får egen stop loss. En signal åt andra hållet stänger alla. Gäller också i Labbens AI-tester (backtest av regelstrategier kör en i taget). Agentens egen gräns under Gränser går före om den är satt.",
  cooldown: "Minsta antal staplar mellan två affärer. Ger mellanrum så att agenten inte går in igen direkt efter en affär.",
  news: "Använder den ekonomiska kalendern (samma källa som många handelsplattformar visar). Ingen ny affär från ett visst antal minuter före en nyhet till efter den, för valutorna i symbolen (guld och krypto räknas som USD). Öppna positioner påverkas inte.",
  btRange: "Välj en period för att testa på hela historiken från MT5, t.ex. 2020-01-01 – 2025-12-31. Går även på M1. Har MT5 inte så lång historik säger testet från vilket datum data finns.",
  stress: "Räknar med 50 % högre spread än MT5 rapporterar. En strategi som bara tjänar pengar med perfekt spread håller sällan live.",
  expectancy: "Genomsnittligt resultat per affär i R (risk-enheter). 0,2 R = i snitt 20 % av risken i vinst per affär. Över 0 är lönsamt före avgifter.",
  split: "Perioden delas: in-sample (början) och out-of-sample (slutet). Fungerar strategin bara i första delen är den troligen anpassad efter historiken och inte robust.",
  rules: "Villkor som skrivs som ett uttryck och utvärderas på varje stängd stapel. Se Syntax och funktioner nedan.",
};
const AI_HELP = {
  trigger: "Varje stapel: AI:n tillfrågas på varje stängd stapel (flest beslut, dyrast). Vid händelser: bara när något händer – strukturbrott, ny eller återtestad lucka (FVG), priset rör EMA 50, eller en öppen position – plus en rutinkoll var 4:e timme. Samma regel gäller live och i blindtestet, så testet speglar hur agenten beter sig.",
  learn: "Efter varje stängd affär granskar AI:n den: vad den såg, varför den gick in, hur det gick och vad priset gjorde efteråt. Lärdomen följer med i kommande beslut. Du ser och kan stänga av lärdomarna under Strategier → Blindtest & lärdomar.",
  knowledge: "AI:ns handbok: setups, regler, när den ska avstå. Skickas med varje beslut. Fyll på själv, låt AI-chatten skriva, eller lägg in principerna från ett blindtest.",
};
const STEPS = ["Grund", "Signal", "Risk", "När", "Testa & spara"] as const;
const TF_NAME: Record<string, string> = { M1: "1-minuts", M5: "5-minuts", M15: "15-minuts", M30: "30-minuts", H1: "timmes", H4: "4-timmars", D1: "dags" };

// ---- why an agent traded -------------------------------------------------------
const IND_LABEL: Record<string, string> = {
  ema_fast: "EMA snabb", ema_slow: "EMA långsam", ema_trend: "EMA trend", rsi: "RSI", atr: "ATR",
  donchian_high: "Högsta", donchian_low: "Lägsta", asia_high: "Asia topp", asia_low: "Asia botten", choch_level: "CHOCH-nivå", sweep_extreme: "Svepets extrem", h1_structure: "H1-struktur",
};

function Why({ w }: { w: AgentWhy }) {
  if (!w.signal && !w.ai) return <div className="small muted">Ingen motivering sparad för den här affären.</div>;
  return (
    <div className="ag-why">
      {w.signal && (
        <div>
          <span className="ag-why-k">Signal</span>
          {w.signal.reason}
          <div className="small muted">
            {Object.entries(w.signal.indicators).map(([k, v]) => `${IND_LABEL[k] ?? k} ${num(v, v < 10 ? 2 : 1)}`).join(" · ")}
          </div>
        </div>
      )}
      {w.ai && (
        <div>
          <span className="ag-why-k">{w.ai.approve ? "AI godkände" : "AI avslog"}</span>
          {w.ai.reason}
          {w.ai.analysis && <p className="ag-why-analysis">{w.ai.analysis}</p>}
        </div>
      )}
    </div>
  );
}

function AgentTrades({ a }: { a: Agent }) {
  const trades = a.snapshot?.trades ?? [];
  const pos = a.snapshot?.positions ?? [];
  if (!trades.length && !pos.length) return null;
  const st = a.snapshot?.stats;
  const count = st ? st.count_30d : trades.length;
  const net = st ? st.net_30d : trades.reduce((x, t) => x + t.net_profit, 0);
  const wins = st ? st.wins_30d : trades.filter((t) => t.net_profit > 0).length;
  return (
    <details className="ag-detail">
      <summary>
        Affärer och resonemang · {count} stängda (30 d)
        {count > 0 && (
          <> · <span className={tone(net)}>{usd(net, true)}</span> · {Math.round((wins / count) * 100)} % vinnare</>
        )}
      </summary>
      <div className="ag-trades">
        {pos.map((p) => (
          <details key={`p${p.ticket}`} className="ag-trade open">
            <summary>
              <span className="badge badge-demo">Öppen</span>
              <span className={`badge ${p.side === "buy" ? "badge-buy" : "badge-sell"}`}>{p.side === "buy" ? "Köp" : "Sälj"}</span>
              <span className="num">{num(p.volume)} {p.symbol} @ {p.price_open}</span>
              <span className="spacer" />
              <span className={`num strong ${tone(p.profit)}`}>{usd(p.profit, true)}</span>
            </summary>
            <div className="small muted">SL {p.sl}{p.tp ? ` · TP ${p.tp}` : ""}</div>
            <Why w={p} />
          </details>
        ))}
        {trades.map((t) => (
          <details key={t.position_id} className="ag-trade">
            <summary>
              <span className="small muted num">{fmtTime(t.open_time)}</span>
              <span className={`badge ${t.side === "buy" ? "badge-buy" : "badge-sell"}`}>{t.side === "buy" ? "Köp" : "Sälj"}</span>
              <span className="num">{num(t.volume)} {t.symbol} {num(t.open_price, 2)} → {num(t.close_price, 2)}</span>
              <span className="spacer" />
              <span className={`num strong ${tone(t.net_profit)}`}>{usd(t.net_profit, true)}</span>
            </summary>
            <div className="small muted">Stängd {fmtTime(t.close_time)} · {Math.round((t.close_time - t.open_time) / 60)} min</div>
            <Why w={t} />
          </details>
        ))}
      </div>
    </details>
  );
}

// ---- strategy editor + backtest -----------------------------------------------
function Editor({ t, initial, id, onDone }: { t: Templates; initial: StrategyConfig; id: number | null; onDone: (saved: boolean) => void }) {
  const toast = useToast();
  const [s, setS] = useState<StrategyConfig>(initial);
  const [bt, setBt] = useState<BacktestResult | null>(null);
  const [busy, setBusy] = useState<"" | "bt" | "save">("");
  const tpl = t.templates[s.template];
  const set = <K extends keyof StrategyConfig>(k: K, v: StrategyConfig[K]) => setS((x) => ({ ...x, [k]: v }));
  const ai: AIStrategy = s.ai_strategy ?? { provider: "claude", instructions: "" };
  const setAI = (patch: Partial<AIStrategy>) => setS((x) => ({ ...x, ai_strategy: { provider: "claude", instructions: "", ...x.ai_strategy, ...patch } }));

  const [range, setRange] = useState({ from: "", to: "", stress: false });
  const runBacktest = async () => {
    setBusy("bt");
    try {
      const body = range.from
        ? { strategy: s, date_from: range.from, date_to: range.to || undefined, spread_mult: range.stress ? 1.5 : 1 }
        : { strategy: s, bars: 3000, spread_mult: range.stress ? 1.5 : 1 };
      setBt(await bridge<BacktestResult>("strategies/backtest", { method: "POST", body: JSON.stringify(body) }));
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy("");
    }
  };
  const save = async () => {
    setBusy("save");
    try {
      await bridge(id ? `strategies/${id}` : "strategies", { method: id ? "PUT" : "POST", body: JSON.stringify(s) });
      toast("Strategin sparad");
      onDone(true);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy("");
    }
  };

  const eq = useMemo(() => {
    if (!bt) return [];
    const trades = [...bt.trades].reverse();
    return bt.equity.map(([ts, equity], i) => ({
      t: ts, equity, pnl: trades[i]?.pnl ?? 0,
      label: trades[i] ? `${trades[i].side === "buy" ? "Köp" : "Sälj"} · ${trades[i].exit_reason} · ${fmtTime(ts)}` : fmtTime(ts),
    }));
  }, [bt]);

  const [step, setStep] = useState(0);
  const last = STEPS.length - 1;
  const lbl = (text: string, help: ReactNode) => <label className="lbl-help">{text}<Help>{help}</Help></label>;

  // what ATR means for this symbol right now, so the numbers below aren't guesswork
  const [atr, setAtr] = useState<{ atr: number; contract: number } | null>(null);
  useEffect(() => {
    if (s.template === "ai") return;
    let gone = false;
    Promise.all([
      bridge<{ high: number; low: number; close: number }[]>(`candles?symbol=${encodeURIComponent(s.symbol)}&timeframe=${s.timeframe}&count=120`),
      bridge<{ contract_size: number }>(`symbols/${encodeURIComponent(s.symbol)}`),
    ]).then(([bars, spec]) => {
      const n = Math.max(2, s.risk.atr_period || 14);
      const tr = bars.slice(1).map((b, i) => Math.max(b.high - b.low, Math.abs(b.high - bars[i].close), Math.abs(b.low - bars[i].close)));
      const last = tr.slice(-n);
      if (!gone && last.length) setAtr({ atr: last.reduce((a, x) => a + x, 0) / last.length, contract: spec.contract_size || 1 });
    }).catch(() => !gone && setAtr(null));
    return () => { gone = true; };
  }, [s.symbol, s.timeframe, s.risk.atr_period, s.template]);
  const atrNow = atr ? (() => {
    const dist = (s.risk.sl_mode ?? "atr") === "atr" ? s.risk.sl_atr * atr.atr : null;
    const lot = s.risk.sizing === "fixed" ? s.risk.lot : null;
    const tf = TF_NAME[s.timeframe] ?? s.timeframe;
    return `Just nu rör sig ${s.symbol} i snitt ${num(atr.atr)} per ${tf}-stapel – det är ATR.`
      + (dist ? ` SL ${num(s.risk.sl_atr, 1)} × ATR ≈ ${num(dist)} i pris${lot ? ` ≈ ${usd(dist * atr.contract * lot)} med ${num(lot)} lot` : ""}.` : "");
  })() : null;

  return (
    <Drawer title={id ? `Redigera ${initial.name}` : "Ny strategi"} subtitle="Strategin är receptet: när den köper och säljer, SL/TP och handelstider" wide onClose={() => onDone(false)}>
    <section className="ag-editor-bare">

      <ol className="wiz-steps" aria-label="Steg">
        {STEPS.map((name, i) => (
          <li key={name}>
            <button type="button" className={`wiz-step ${i === step ? "on" : ""} ${i < step ? "done" : ""}`} onClick={() => setStep(i)} aria-current={i === step ? "step" : undefined}>
              <span className="wiz-n">{i < step ? "✓" : i + 1}</span>
              <span className="wiz-name">{name}</span>
            </button>
          </li>
        ))}
      </ol>

      <div className="wiz-body" key={step}>
        {step === 0 && (
          <>
            <p className="wiz-lead">Välj vilken sorts strategi agenten ska följa och vad den ska handla.</p>
            <div className="wiz-tpls" role="radiogroup" aria-label="Mall">
              {(Object.keys(t.templates) as TemplateId[]).map((k) => (
                <button key={k} type="button" role="radio" aria-checked={s.template === k} className={`wiz-tpl ${s.template === k ? "on" : ""}`}
                  onClick={() => {
                    const b = blank(t, k);
                    setS((x) => ({ ...x, template: b.template, params: b.params, rules: x.rules ?? b.rules, ai_strategy: x.ai_strategy ?? b.ai_strategy,
                      timeframe: b.template === "ai" && x.timeframe === "M1" ? "M15" : x.timeframe,
                      name: x.name === t.templates[x.template].label ? b.name : x.name }));
                  }}>
                  <strong>{t.templates[k].label}</strong>
                  <span className="small muted">{t.templates[k].description}</span>
                </button>
              ))}
            </div>
            <div className="ag-grid">
              <div className="field ag-wide">
                {lbl("Namn", HELP.name)}
                <input className="input" value={s.name} maxLength={60} onChange={(e) => set("name", e.target.value)} />
              </div>
              <div className="field">
                {lbl("Symbol", HELP.symbol)}
                <Select className="input" value={s.symbol} onChange={(e) => set("symbol", e.target.value)}>
                  {t.symbols.map((x) => <option key={x}>{x}</option>)}
                </Select>
              </div>
              <div className="field">
                {lbl("Tidsram", HELP.timeframe)}
                <Select className="input" value={s.timeframe} onChange={(e) => set("timeframe", e.target.value)}>
                  {t.timeframes.map((x) => <option key={x}>{x}</option>)}
                </Select>
              </div>
            </div>
          </>
        )}

        {step === 1 && (
          <>
            <p className="wiz-lead">{tpl.description}</p>
            {s.template === "custom" && (
              <>
                <h3 className="ag-h lbl-help">Regler<Help>{HELP.rules}</Help></h3>
                <div className="ag-rules">
                  {([["long", "Köp när"], ["short", "Sälj när"], ["exit_long", "Stäng köp när (valfritt)"], ["exit_short", "Stäng sälj när (valfritt)"]] as const).map(([k, label]) => (
                    <div className="field" key={k}>
                      <label>{label}</label>
                      <textarea className="input ag-rule" rows={2} spellCheck={false} maxLength={600} placeholder="t.ex. close > ema(50) and crosses_above(rsi(14), 30)"
                        value={s.rules?.[k] ?? ""} onChange={(e) => set("rules", { long: "", short: "", exit_long: "", exit_short: "", ...s.rules, [k]: e.target.value })} />
                    </div>
                  ))}
                </div>
                {tpl.syntax && (
                  <details className="ag-syntax">
                    <summary>Syntax och funktioner</summary>
                    <pre>{tpl.syntax}</pre>
                  </details>
                )}
              </>
            )}
            {s.template === "ai" && (
              <div className="ag-ai">
                <Segmented label="AI-leverantör" value={s.ai_strategy?.provider ?? "claude"} onChange={(v: AIProviderId) => set("ai_strategy", { instructions: "", ...s.ai_strategy, provider: v })}
                  options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />
                <textarea className="input" rows={6} maxLength={4000}
                  placeholder="Beskriv hur AI:n ska handla: när den ska gå in, var SL och TP ska ligga, när den ska avvakta eller stänga. T.ex. ”Handla bara i H1-trendens riktning, gå in på återtest av EMA 20 på M15, SL under senaste swing, TP minst 2R. Inga affärer kring amerikanska öppningen.”"
                  value={s.ai_strategy?.instructions ?? ""} onChange={(e) => set("ai_strategy", { provider: "claude", ...s.ai_strategy, instructions: e.target.value })} />
                <span className="small muted">AI:n får de senaste 60 staplarna, EMA/RSI/ATR, struktur på M15/H1/H4, nyheter, din position, kunskapsbanken och sina lärdomar – och bestämmer köp, sälj, stäng, flytta SL eller avvakta. Resonemanget syns under Händelser.</span>
                <div className="field">
                  <label className="lbl-help">När AI:n tillfrågas<Help>{AI_HELP.trigger}</Help></label>
                  <Segmented label="När AI:n tillfrågas" value={ai.trigger ?? "every_bar"} onChange={(v: "every_bar" | "events") => setAI({ trigger: v })}
                    options={[{ value: "every_bar", label: "Varje stapel" }, { value: "events", label: "Vid händelser" }]} />
                </div>
                <div className="set-row">
                  <div>
                    <div className="set-label lbl-help">Lär sig av sina affärer<Help>{AI_HELP.learn}</Help></div>
                    <div className="small muted">Granskar varje stängd affär och skriver en lärdom som följer med i kommande beslut.</div>
                  </div>
                  <Toggle on={ai.learn !== false} onChange={(v) => setAI({ learn: v })} label="Lär sig" />
                </div>
                <div className="set-row">
                  <div>
                    <div className="set-label lbl-help">Snabb förgranskning<Help>En snabb, billig AI-modell tittar först på varje läge utan öppen position och släpper bara vidare det som kan vara intressant till den stora modellen. Den stora fattar fortfarande alla beslut om affärer. Gör blindtester och agenten flera gånger snabbare.</Help></div>
                    <div className="small muted">En snabb modell sållar bort lägen där inget händer.</div>
                  </div>
                  <Toggle on={ai.screen !== false} onChange={(v) => setAI({ screen: v })} label="Förgranskning" />
                </div>
                <h3 className="ag-h lbl-help">Kunskapsbank<Help>{AI_HELP.knowledge}</Help></h3>
                {(ai.knowledge ?? []).map((k, i) => (
                  <div key={i} className="ag-kb">
                    <div className="row" style={{ gap: 8 }}>
                      <input className="input" value={k.title} maxLength={80} placeholder="Rubrik, t.ex. FVG-rekyl"
                        onChange={(e) => setAI({ knowledge: (ai.knowledge ?? []).map((x, j) => (j === i ? { ...x, title: e.target.value } : x)) })} />
                      <button type="button" className="icon-btn" title="Ta bort avsnittet" aria-label="Ta bort avsnittet"
                        onClick={() => setAI({ knowledge: (ai.knowledge ?? []).filter((_, j) => j !== i) })}><IconTrash /></button>
                    </div>
                    <textarea className="input" rows={4} maxLength={4000} value={k.text}
                      placeholder="Vad AI:n ska veta: hur setupen ser ut, när den gäller, var SL och TP ska ligga, när den ska avstå."
                      onChange={(e) => setAI({ knowledge: (ai.knowledge ?? []).map((x, j) => (j === i ? { ...x, text: e.target.value } : x)) })} />
                  </div>
                ))}
                {(ai.knowledge?.length ?? 0) < 20 && (
                  <button type="button" className="btn btn-sm" onClick={() => setAI({ knowledge: [...(ai.knowledge ?? []), { title: "", text: "" }] })}>
                    <IconPlus size={14} /> Lägg till avsnitt
                  </button>
                )}
              </div>
            )}
            {tpl.params.length > 0 && (
              <div className="ag-grid">
                {tpl.params.map((p) => (
                  <NumField key={p.key} label={p.label} value={s.params[p.key]} step={p.step} min={p.min} max={p.max} help={PARAM_HELP[p.key]}
                    onChange={(v) => set("params", { ...s.params, [p.key]: v })} />
                ))}
              </div>
            )}
          </>
        )}

        {step === 2 && s.template === "ai" && (
          <>
            <p className="wiz-lead">AI:n bestämmer själv var stop loss och take profit ska ligga i varje affär. Här väljer du bara hur stor varje affär är.</p>
            <div className="ag-grid">
              <div className="field">
                {lbl("Storlek per affär", HELP.sizing)}
                <Segmented label="Lotstorlek" value={s.risk.sizing} onChange={(v) => set("risk", { ...s.risk, sizing: v })}
                  options={[{ value: "fixed", label: "Fast lot" }, { value: "risk", label: "Risk i USD" }]} />
              </div>
              {s.risk.sizing === "fixed" ? (
                <NumField label="Lot" value={s.risk.lot} step={0.01} min={0.01} max={100} hint="Samma storlek varje gång" help={HELP.lot}
                  onChange={(v) => set("risk", { ...s.risk, lot: v })} />
              ) : (
                <NumField label="Risk per affär (USD)" value={s.risk.risk_usd} step={1} min={1} hint="Lotten räknas ut från AI:ns SL" help={HELP.risk}
                  onChange={(v) => set("risk", { ...s.risk, risk_usd: v })} />
              )}
              <NumField label="Minsta vinst/risk" value={s.risk.min_rr ?? 0} step={0.1} min={0} max={10} hint="R, 0 = av" help={HELP.minRr}
                onChange={(v) => set("risk", { ...s.risk, min_rr: v })} />
              <NumField label="Minsta SL-avstånd" value={s.risk.min_sl_atr ?? 1} step={0.1} min={0} max={10} hint="× ATR, 0 = av" help={HELP.minSlAtr}
                onChange={(v) => set("risk", { ...s.risk, min_sl_atr: v })} />
            </div>
            <div className="set-row">
              <div>
                <div className="set-label lbl-help">Inga limitordrar<Help>{HELP.noLimit}</Help></div>
                <div className="small muted">Bara köp/sälj direkt eller med stoppentry – inga köp under priset i väntan på en rekyl.</div>
              </div>
              <Toggle on={!!s.risk.no_limit} onChange={(v) => set("risk", { ...s.risk, no_limit: v })} label="Inga limitordrar" />
            </div>
            <p className="small muted">Budget och förlustgränser ställer du på agenten under <strong>Gränser</strong> – där stänger den av sig själv när en gräns nås. Hur många affärer den får ha samtidigt väljer du i nästa steg.</p>
          </>
        )}

        {step === 2 && s.template !== "ai" && (
          <>
            <p className="wiz-lead">Hur stor varje affär är och var stop loss och take profit hamnar. Reglerna på servern gäller alltid ovanpå.</p>
            {atrNow && <div className="notice">{atrNow}</div>}
            <div className="ag-grid">
              {s.template !== "asia_sweep" && <div className="field">
                {lbl("Stop loss", HELP.slMode)}
                <Segmented label="SL-läge" value={s.risk.sl_mode ?? "atr"} onChange={(v: "atr" | "swing") => set("risk", { ...s.risk, sl_mode: v })}
                  options={[{ value: "atr", label: "ATR" }, { value: "swing", label: "Swing" }]} />
              </div>}
              {(s.risk.sl_mode ?? "atr") === "swing" && s.template !== "asia_sweep" ? (
                <NumField label="Swing: antal staplar" value={s.risk.swing_bars ?? 10} min={2} max={200} help={HELP.swingBars} onChange={(v) => set("risk", { ...s.risk, swing_bars: v })} />
              ) : s.template !== "asia_sweep" && (
                <NumField label="SL × ATR" value={s.risk.sl_atr} step={0.1} min={0.2} help={HELP.sl} onChange={(v) => set("risk", { ...s.risk, sl_atr: v })} />
              )}
              {((s.risk.sl_mode ?? "atr") === "swing" || s.template === "asia_sweep") && (
                <NumField label="SL-marginal × ATR" value={s.risk.sl_buffer_atr ?? 0.1} step={0.05} min={0} max={5} help={HELP.slBuffer} onChange={(v) => set("risk", { ...s.risk, sl_buffer_atr: v })} />
              )}
              <NumField label="TP i R" value={s.risk.tp_r ?? 0} step={0.1} min={0} max={20} hint="0 = använd TP × ATR" help={HELP.tpR} onChange={(v) => set("risk", { ...s.risk, tp_r: v })} />
              {!(s.risk.tp_r ?? 0) && (
                <NumField label="TP × ATR" value={s.risk.tp_atr} step={0.1} min={0} hint="0 = ingen TP" help={HELP.tp} onChange={(v) => set("risk", { ...s.risk, tp_atr: v })} />
              )}
              <div className="field">
                {lbl("Lotstorlek", HELP.sizing)}
                <Segmented label="Lotstorlek" value={s.risk.sizing} onChange={(v) => set("risk", { ...s.risk, sizing: v })}
                  options={[{ value: "fixed", label: "Fast" }, { value: "risk", label: "Risk i USD" }]} />
              </div>
              {s.risk.sizing === "fixed" ? (
                <NumField label="Lot" value={s.risk.lot} step={0.01} min={0.01} max={100} hint="Agentens max lot gäller ovanpå" help={HELP.lot}
                  onChange={(v) => set("risk", { ...s.risk, lot: v })} />
              ) : (
                <NumField label="Risk per affär (USD)" value={s.risk.risk_usd} step={1} min={1} hint="Lot räknas från SL" help={HELP.risk}
                  onChange={(v) => set("risk", { ...s.risk, risk_usd: v })} />
              )}
            </div>
            <details className="sheet-more">
              <summary>Avancerat</summary>
              <div className="ag-grid">
                <NumField label="ATR-period" value={s.risk.atr_period} min={2} max={100} help={HELP.atr} onChange={(v) => set("risk", { ...s.risk, atr_period: v })} />
              </div>
            </details>
            {!(s.risk.tp_r ?? 0) && (s.risk.sl_mode ?? "atr") === "atr" && s.risk.tp_atr > 0 && s.risk.sl_atr > 0 && (
              <p className="small muted">Mål per affär: {num(s.risk.tp_atr / s.risk.sl_atr)} gånger risken (R).</p>
            )}
          </>
        )}

        {step === 3 && (
          <>
            <p className="wiz-lead">När agenten får öppna nya affärer, och hur den ska bete sig med en öppen position.</p>
            <HoursField value={{ from: s.filters.hours_from, to: s.filters.hours_to, days: s.filters.weekdays }}
              onChange={(h) => set("filters", { ...s.filters, hours_from: h.from, hours_to: h.to, weekdays: h.days })} />
            <div className="ag-grid">
              <div className="field">
                {lbl("Stäng positioner kl", HELP.closeHour)}
                <Select className="input" value={String(s.filters.close_hour ?? 0)} onChange={(e) => set("filters", { ...s.filters, close_hour: Number(e.target.value) })}>
                  <option value="0">Aldrig</option>
                  {Array.from({ length: 24 }, (_, h) => h + 1).map((h) => <option key={h} value={String(h)}>{String(h).padStart(2, "0")}:00</option>)}
                </Select>
              </div>
              <NumField label="Max affärer samtidigt" value={s.filters.max_positions ?? 1} min={1} max={10} hint="1 = en i taget" help={HELP.maxPos}
                onChange={(v) => set("filters", { ...s.filters, max_positions: v })} />
              <NumField label="Väntetid mellan affärer" value={s.filters.cooldown_bars ?? 0} min={0} max={1000} hint="staplar, 0 = ingen" help={HELP.cooldown}
                onChange={(v) => set("filters", { ...s.filters, cooldown_bars: v })} />
            </div>
            <div className="set-row">
              <div>
                <div className="set-label lbl-help">Nyhetsfilter<Help>{HELP.news}</Help></div>
                <div className="small muted">Inga nya affärer runt viktiga nyheter för symbolens valutor (guld = USD), enligt den ekonomiska kalendern.</div>
              </div>
              <Toggle on={!!s.filters.news?.enabled} onChange={(v) => set("filters", { ...s.filters, news: { before: 30, after: 30, impact: "high", ...s.filters.news, enabled: v } })} label="Nyhetsfilter" />
            </div>
            {s.filters.news?.enabled && (
              <div className="ag-grid">
                <NumField label="Minuter före" value={s.filters.news.before} min={0} max={240} onChange={(v) => set("filters", { ...s.filters, news: { ...s.filters.news!, before: v } })} />
                <NumField label="Minuter efter" value={s.filters.news.after} min={0} max={240} onChange={(v) => set("filters", { ...s.filters, news: { ...s.filters.news!, after: v } })} />
                <div className="field ag-wide">
                  <label>Vilka nyheter</label>
                  <Segmented label="Påverkan" value={s.filters.news.impact} onChange={(v: "high" | "medium") => set("filters", { ...s.filters, news: { ...s.filters.news!, impact: v } })}
                    options={[{ value: "high", label: "Höga" }, { value: "medium", label: "Medel + höga" }]} />
                </div>
              </div>
            )}
            <div className="set-row">
              <div>
                <div className="set-label lbl-help">Stäng på motsignal<Help>{HELP.opposite}</Help></div>
                <div className="small muted">Stänger agentens position när strategin ger signal åt andra hållet.</div>
              </div>
              <Toggle on={s.filters.close_on_opposite} onChange={(v) => set("filters", { ...s.filters, close_on_opposite: v })} label="Stäng på motsignal" />
            </div>
            {s.template !== "ai" && <div className="set-row">
              <div>
                <div className="set-label lbl-help">AI-filter<Help>{HELP.aiFilter}</Help></div>
                <div className="small muted">AI:n får se signalen och de senaste staplarna och godkänner eller avslår affären. Svarar den inte – ingen affär.</div>
              </div>
              <Toggle on={s.ai_filter.enabled} onChange={(v) => set("ai_filter", { ...s.ai_filter, enabled: v })} label="AI-filter" />
            </div>}
            {s.ai_filter.enabled && s.template !== "ai" && (
              <div className="ag-ai">
                <Segmented label="AI-leverantör" value={s.ai_filter.provider} onChange={(v: AIProviderId) => set("ai_filter", { ...s.ai_filter, provider: v })}
                  options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />
                <textarea className="input" rows={3} maxLength={2000} placeholder="Egna instruktioner till AI:n, t.ex. ”Undvik affärer nära stora nyheter.”"
                  value={s.ai_filter.instructions} onChange={(e) => set("ai_filter", { ...s.ai_filter, instructions: e.target.value })} />
                <span className="small muted">Backtestet kör utan AI-filter (det skulle kräva ett AI-anrop per signal).</span>
              </div>
            )}
          </>
        )}

        {step === last && (
          <>
            <p className="wiz-lead">{s.template === "ai"
              ? "Spara strategin och testa den sedan med ett blindtest under Strategier → Blindtest & lärdomar: AI:n handlar historiken utan att veta instrument, datum eller utfall."
              : "Kontrollera strategin och testa den mot historiken innan du sparar."}</p>
            {s.template !== "ai" && (
              <div className="ag-grid ag-btopts">
                <div className="field">
                  <label className="lbl-help">Från datum<Help>{HELP.btRange}</Help></label>
                  <DateField value={range.from} min="2015-01-01" max={range.to || undefined} clearable placeholder="Senaste 3 000 staplarna" onChange={(v) => setRange({ ...range, from: v })} />
                  <span className="small muted">Tomt = senaste 3 000 staplarna</span>
                </div>
                <div className="field">
                  <label>Till datum</label>
                  <DateField value={range.to} min={range.from || undefined} clearable placeholder="Idag" onChange={(v) => setRange({ ...range, to: v })} disabled={!range.from} />
                </div>
                <div className="field">
                  <label className="lbl-help">Spread-stresstest<Help>{HELP.stress}</Help></label>
                  <Toggle on={range.stress} onChange={(v) => setRange({ ...range, stress: v })} label="Spread × 1,5" />
                </div>
              </div>
            )}
            <div className="wiz-summary">
              <div><span className="muted">Namn</span><strong>{s.name || "–"}</strong></div>
              <div><span className="muted">Strategi</span><strong>{summary(s, t)}</strong></div>
              <div><span className="muted">Handlar</span><strong>{s.filters.weekdays.map((d) => WEEKDAYS[d]).join(", ") || "inga dagar"} · kl {s.filters.hours_from}–{s.filters.hours_to}</strong></div>
            </div>
          </>
        )}
      </div>

      <div className="row ag-actions">
        {step > 0 && <button className="btn" onClick={() => setStep(step - 1)}>Tillbaka</button>}
        {step === last && s.template !== "ai" && <button className="btn" onClick={runBacktest} disabled={!!busy}>{busy === "bt" ? "Backtestar…" : "Backtesta"}</button>}
        <span className="spacer" />
        {step < last ? (
          <button className="btn btn-primary" onClick={() => setStep(step + 1)}>Nästa: {STEPS[step + 1]}</button>
        ) : (
          <button className="btn btn-primary" onClick={save} disabled={!!busy}>{busy === "save" ? "Sparar…" : "Spara strategi"}</button>
        )}
      </div>

      {bt && step === last && (
        <div className="ag-bt">
          <div className="small muted">
            {bt.from ? `${fmtTime(bt.from)} – ${fmtTime(bt.to!)}` : ""} · {bt.bars} staplar · spread {bt.spread?.from_bars ? "per stapel från MT5" : "nuvarande"}{bt.spread && bt.spread.mult !== 1 ? ` × ${num(bt.spread.mult)}` : ""} · samma regler som live (en position åt gången, max lot, daglig förlustgräns, filter) · utan avgifter och AI-filter
          </div>
          {bt.warnings && bt.warnings.length > 0 && (
            <ul className="ag-warn">{bt.warnings.map((w) => <li key={w}>{w}</li>)}</ul>
          )}
          <div className="kpis">
            <div className="kpi"><div className="kpi-label">Affärer</div><div className="kpi-value">{bt.stats.count}</div><div className="kpi-sub">{bt.stats.wins} vinster</div></div>
            <div className="kpi"><div className="kpi-label">Träffprocent</div><div className="kpi-value">{Math.round(bt.stats.win_rate * 100)} %</div></div>
            <div className="kpi"><div className="kpi-label">Netto</div><div className={`kpi-value ${tone(bt.stats.net)}`}>{usd(bt.stats.net, true)}</div></div>
            <div className="kpi"><div className="kpi-label">Profit factor</div><div className="kpi-value">{bt.stats.profit_factor ?? "–"}</div></div>
            <div className="kpi"><div className="kpi-label">Max drawdown</div><div className="kpi-value neg">{usd(-bt.stats.max_drawdown)}</div></div>
            <div className="kpi"><div className="kpi-label">Snitt vinst / förlust</div><div className="kpi-value">{usd(bt.stats.avg_win)} / {usd(bt.stats.avg_loss)}</div></div>
          </div>
          {bt.split && (
            <div className="kpis">
              <div className="kpi"><div className="kpi-label lbl-help">Förväntan per affär<Help>{HELP.expectancy}</Help></div><div className={`kpi-value ${tone(bt.stats.expectancy_r ?? 0)}`}>{bt.stats.expectancy_r == null ? "–" : `${num(bt.stats.expectancy_r)} R`}</div></div>
              <div className="kpi"><div className="kpi-label lbl-help">In-sample<Help>{HELP.split}</Help></div><div className="kpi-value">{bt.split.in_sample.expectancy_r == null ? "–" : `${num(bt.split.in_sample.expectancy_r)} R`}</div><div className="kpi-sub">{bt.split.in_sample.count} affärer · {usd(bt.split.in_sample.net, true)}</div></div>
              <div className="kpi"><div className="kpi-label">Out-of-sample (sista {Math.round(bt.split.oos_share * 100)} %)</div><div className={`kpi-value ${tone(bt.split.out_of_sample.expectancy_r ?? 0)}`}>{bt.split.out_of_sample.expectancy_r == null ? "–" : `${num(bt.split.out_of_sample.expectancy_r)} R`}</div><div className="kpi-sub">{bt.split.out_of_sample.count} affärer · {usd(bt.split.out_of_sample.net, true)}</div></div>
              <div className="kpi"><div className="kpi-label">Överhoppade</div><div className="kpi-value">{Object.values(bt.stats.skipped).reduce((a, b) => a + (b ?? 0), 0)}</div><div className="kpi-sub">{[["tid", bt.stats.skipped.session], ["nyheter", bt.stats.skipped.news], ["väntetid", bt.stats.skipped.cooldown], ["för liten risk", bt.stats.skipped.size], ["dagsgräns", bt.stats.skipped.daily_limit]].filter(([, n]) => n).map(([l, n]) => `${l} ${n}`).join(" · ") || "inga"}</div></div>
            </div>
          )}
          {eq.length > 0 ? <EquityChart data={eq} /> : <div className="empty">Inga affärer i perioden</div>}
          {bt.trades.length > 0 && (
            <div className="table-wrap">
              <table className="ptable">
                <thead><tr><th>In</th><th>Typ</th><th>Lot</th><th>Entry</th><th>Exit</th><th>Ut</th><th>P/L</th></tr></thead>
                <tbody>
                  {bt.trades.slice(0, 50).map((x, i) => (
                    <tr key={i} title={x.reason}>
                      <td>{fmtTime(x.time)}</td>
                      <td><span className={`badge ${x.side === "buy" ? "badge-buy" : "badge-sell"}`}>{x.side === "buy" ? "Köp" : "Sälj"}</span></td>
                      <td className="num">{num(x.volume)}</td>
                      <td className="num">{x.entry}</td>
                      <td className="num">{x.exit}</td>
                      <td>{x.exit_reason}</td>
                      <td className={`num strong ${tone(x.pnl)}`}>{usd(x.pnl, true)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </section>
    </Drawer>
  );
}

// ---- agent card -------------------------------------------------------------------
type AgentTone = "ok" | "warn" | "bad" | "off";

/** One clear status per agent: running, stopped by the owner, stopped by a loss limit, stalled, starting… */
function agentState(a: Agent, now = Date.now() / 1000): { label: string; detail: string; tone: AgentTone; dot: string } {
  const err = a.last_error ?? "";
  if (!a.enabled) {
    if (err.startsWith("Stoppad:")) return { label: "Stoppad av förlustgräns", detail: err.replace(/^Stoppad:\s*/, ""), tone: "bad", dot: "off" };
    return { label: "Avstängd", detail: "", tone: "off", dot: "ag-dot-off" };
  }
  if (!a.running) {
    if (a.host?.status === "error") return { label: "Fel", detail: a.host.message, tone: "bad", dot: "off" };
    return { label: "Startar…", detail: a.host?.message || "Väntar på en terminal inloggad på kontot", tone: "warn", dot: "wait" };
  }
  if (a.heartbeat && now - a.heartbeat > 90) return { label: "Svarar inte", detail: `Senaste livstecken ${ago(a.heartbeat, now)}`, tone: "bad", dot: "off" };
  const tf = a.timeframe_s ?? 0;
  // A market that has stopped quoting (weekend, holiday early close) is not a stalled agent: measure the gap up to the last price.
  const closed = a.last_tick ? now - a.last_tick > 600 : !marketOpen(now);
  const until = closed && a.last_tick ? a.last_tick : now;
  if (tf && a.last_bar && until - a.last_bar > Math.max(3 * tf, 300) + tf) {
    return { label: "Har fastnat", detail: `Inga nya staplar sedan ${clock(a.last_bar)}`, tone: "bad", dot: "off" };
  }
  if (a.session && !a.session.open && !(a.snapshot?.positions?.length)) {
    const nxt = a.session.next_open ? new Date(a.session.next_open * 1000) : null;
    const when = nxt ? nxt.toLocaleString("sv-SE", { weekday: nxt.getDate() === new Date().getDate() ? undefined : "short", hour: "2-digit", minute: "2-digit" }) : "";
    return { label: "Vilar", detail: `${a.session.hours ? `handlar ${a.session.hours}` : "utanför sina dagar"}${when ? ` · startar ${when}` : ""}`, tone: "off", dot: "ag-dot-off" };
  }
  if (closed) return { label: "Marknaden stängd", detail: a.last_tick ? `Inga nya kurser sedan ${clock(a.last_tick)} – agenten väntar` : "Agenten väntar på att marknaden öppnar", tone: "off", dot: "ag-dot-off" };
  if (err && a.last_event?.kind === "error") return { label: "Varning", detail: err, tone: "warn", dot: "wait" };
  if (a.snapshot?.positions?.length) return { label: "Har en affär öppen", detail: "", tone: "ok", dot: "on" };
  return { label: "Bevakar marknaden", detail: "", tone: "ok", dot: "on" };
}

const clock = (ts: number) => new Date(ts * 1000).toLocaleTimeString("sv-SE", { hour: "2-digit", minute: "2-digit" });
function ago(ts: number, now = Date.now() / 1000) {
  const m = Math.round((now - ts) / 60);
  return m < 1 ? "nyss" : m < 60 ? `${m} min sedan` : m < 1440 ? `${Math.round(m / 60)} h sedan` : new Date(ts * 1000).toLocaleDateString("sv-SE", { day: "numeric", month: "short" });
}
/** FX/gold trade Sun 22:00 – Fri 21:00 UTC; a quiet weekend is not a stalled agent */
function marketOpen(now: number) {
  const d = new Date(now * 1000);
  const wd = d.getUTCDay(), h = d.getUTCHours();
  return !(wd === 6 || (wd === 0 && h < 22) || (wd === 5 && h >= 21));
}

const EVENT_TONE: Record<AgentEvent["kind"], FeedItem["tone"]> = {
  signal: "info", skip: "muted", ai: "ai", order: "good", close: "info", error: "bad", info: "muted",
};
/** An agent's events, oldest first, as a chat-like feed. */
function agentFeed(events: AgentEvent[]): FeedItem[] {
  return [...events].reverse().map((e) => ({
    key: e.id, ts: e.ts, label: KIND_LABEL[e.kind],
    tone: e.kind === "order" ? (e.message.startsWith("Sålde") ? "sell" : "buy") : EVENT_TONE[e.kind],
    text: e.message, detail: e.payload?.analysis || undefined,
  }));
}

function AgentCard({ a, accountLabel, events, onOpen, onToggle }: {
  a: Agent; accountLabel: string; events: AgentEvent[]; onOpen: () => void; onToggle: (v: boolean) => void;
}) {
  const st = agentState(a);
  const trades = a.snapshot?.trades ?? [];
  const pos = a.snapshot?.positions ?? [];
  const start = new Date(); start.setHours(0, 0, 0, 0);
  const stats = a.snapshot?.stats;
  const today = stats ? stats.today : trades.filter((x) => x.close_time * 1000 >= start.getTime()).reduce((s, x) => s + x.net_profit, 0);
  const floating = pos.reduce((s, p) => s + p.profit, 0);
  const net = stats ? stats.net_30d : trades.reduce((s, x) => s + x.net_profit, 0);
  const lim = a.config?.limits;
  const dayUsed = lim?.max_daily_loss ? Math.min(1, Math.max(0, -(today + floating)) / lim.max_daily_loss) : null;
  const how = a.strategy?.template === "ai" ? "Tänker själv" : "Följer regler";
  return (
    <div className={`ag-card ag-card2 t-${st.tone}`} onClick={onOpen} role="button" tabIndex={0} onKeyDown={(e) => e.key === "Enter" && onOpen()}>
      <div className="ag-card-head">
        <AgentAvatar emoji={a.config?.look?.emoji} color={a.config?.look?.color} name={a.name} dim={!a.enabled} />
        <div className="ag-card-title">
          <strong>{a.name}</strong>
          <span className="small muted">{how}{a.strategy ? ` · ${a.strategy.symbol} ${a.strategy.timeframe}` : ""} · {accountLabel}</span>
        </div>
        <span className="spacer" />
        <span onClick={(e) => e.stopPropagation()}><Toggle on={a.enabled} label={a.enabled ? `Stäng av ${a.name}` : `Slå på ${a.name}`} onChange={onToggle} /></span>
      </div>
      <div className={`ag-state s-${st.tone}`}><span className={`dot ${st.dot}`} />{st.label}{st.detail && <span className="muted"> · {st.detail}</span>}</div>
      <div className="ag-stats ag-stats3">
        <div><span className="muted">Idag, USD</span><strong className={`num ${tone(today)}`}>{signed(today)}</strong></div>
        <div><span className="muted">30 dagar</span><strong className={`num ${tone(net)}`}>{trades.length ? signed(net) : "–"}</strong></div>
        <div><span className="muted">Öppet</span><strong className={`num ${pos.length ? tone(floating) : ""}`}>{pos.length ? signed(floating) : "–"}</strong></div>
      </div>
      {dayUsed != null && dayUsed > 0 && (
        <div className="ag-limit" title="Använd del av dagens förlustgräns">
          <div className="us-track"><span className={dayUsed >= 0.8 ? "hot" : ""} style={{ width: `${dayUsed * 100}%` }} /></div>
        </div>
      )}
      <div onClick={(e) => e.stopPropagation()}>
        <Feed items={agentFeed(events)} height={150} empty={a.enabled ? "Inget har hänt än" : "Avstängd"} />
      </div>
      {pos.length > 0 && (
        <div className="ag-pos">
          {pos.map((p) => (
            <div key={p.ticket} className="ag-pos-row" title={`In ${p.price_open} · SL ${p.sl}${p.tp ? ` · TP ${p.tp}` : ""}`}>
              <span className={`badge ${p.side === "buy" ? "badge-buy" : "badge-sell"}`}>{p.side === "buy" ? "Köp" : "Sälj"}</span>
              <span className="ag-pos-lot">{num(p.volume)}</span>
              <span className="ag-pos-lv">in {p.price_open} · SL {p.sl}{p.tp ? ` · TP ${p.tp}` : ""}</span>
              <strong className={`ag-pos-pl ${tone(p.profit)}`}>{signed(p.profit)}</strong>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

/** "+452,05" / "−19,68": the money on agent cards (USD is in the label), so three numbers fit side by side */
const signed = (v: number) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toLocaleString("sv-SE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

// ---- main view ------------------------------------------------------------------
export function AgentsView() {
  const toast = useToast();
  const [t, setT] = useState<Templates | null>(null);
  const [strategies, setStrategies] = useState<Strategy[]>([]);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [events, setEvents] = useState<AgentEvent[]>([]);
  const [accounts, setAccounts] = useState<Accounts | null>(null);
  const [editing, setEditing] = useState<{ id: number | null; config: StrategyConfig } | null>(null);
  const [sheet, setSheet] = useState<{ agent: Agent | null; strategyId?: number } | null>(null);
  const [overview, setOverview] = useState<number | null>(null);
  const [view, setView] = useState<"agents" | "lab">("agents");
  const [tests, setTests] = useState<AITestRun[]>([]);
  useEffect(() => {
    try {
      const v = localStorage.getItem("agents-view");
      if (v === "agents" || v === "lab") setView(v);
    } catch {}
  }, []);
  const pickView = (v: "agents" | "lab") => {
    setView(v);
    setSheet(null);
    setEditing(null);
    try {
      localStorage.setItem("agents-view", v);
    } catch {}
  };

  const refresh = useCallback(async () => {
    try {
      const [a, e, ts] = await Promise.all([bridge<Agent[]>("agents"), bridge<AgentEvent[]>("agents/events?limit=400"),
        bridge<AITestRun[]>("ai-tests?limit=10").catch(() => [] as AITestRun[])]);
      setAgents(a);
      setEvents(e);
      setTests(ts);
    } catch {}
  }, []);
  const loadStrategies = useCallback(() => bridge<Strategy[]>("strategies").then(setStrategies).catch(() => {}), []);

  useEffect(() => {
    bridge<Templates>("strategies/templates").then(setT).catch((e) => toast((e as Error).message, true));
    bridge<Accounts>("accounts").then(setAccounts).catch(() => {});
    loadStrategies();
    refresh();
    const iv = setInterval(() => {
      refresh();
      loadStrategies();
    }, 5000);
    return () => clearInterval(iv);
  }, [loadStrategies, refresh, toast]);

  const act = async (fn: () => Promise<unknown>, ok?: string) => {
    try {
      await fn();
      if (ok) toast(ok);
      await Promise.all([refresh(), loadStrategies()]);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  const runningTests = tests.filter((x) => x.status === "running").length;

  return (
    <>
      <div className="toolbar">
        <h1>Agenter</h1>
        <Segmented label="Visa" value={view} onChange={pickView}
          options={[{ value: "agents", label: `Agenter${agents.length ? ` (${agents.length})` : ""}` },
            { value: "lab", label: runningTests ? `Labb · ${runningTests} pågår` : "Labb" }]} />
        <div className="spacer" />
        {view === "agents" && accounts && (
          <button className="btn btn-sm btn-primary" onClick={() => setSheet({ agent: null })}><IconPlus size={14} /> Ny agent</button>
        )}
      </div>
      <div className="content ag-page ag-wide">
        {sheet && accounts && (
          <AgentSheet key={sheet.agent?.id ?? `new-${sheet.strategyId ?? ""}`} agent={sheet.agent} accounts={accounts} strategies={strategies}
            agents={agents} initialStrategyId={sheet.strategyId}
            onDone={(saved) => { setSheet(null); if (saved) { refresh(); loadStrategies(); } }} />
        )}
        {overview != null && agents.find((x) => x.id === overview) && (() => {
          const a = agents.find((x) => x.id === overview)!;
          return (
            <AgentOverview a={a} accountLabel={acctLabel(accounts, a.login)} state={agentState(a)}
              feed={agentFeed(events.filter((e) => e.agent_id === a.id).slice(0, 120))}
              onEdit={() => { setOverview(null); setSheet({ agent: a }); }}
              onToggle={(v) => act(() => bridge(`agents/${a.id}`, { method: "PATCH", body: JSON.stringify({ enabled: v }) }), v ? `${a.name} är på` : `${a.name} är avstängd`)}
              onClose={() => setOverview(null)} />
          );
        })()}
        {editing && t && (
          <Editor key={editing.id ?? "new"} t={t} id={editing.id} initial={editing.config}
            onDone={(saved) => { setEditing(null); if (saved) loadStrategies(); }} />
        )}

        {view === "agents" && (
          <>
            {agents.length === 0 && (
              <div className="empty ag-empty">
                <strong>Skapa din första agent</strong>
                <span>Ge den ett namn, välj om den ska tänka själv eller följa regler – och slå på den.</span>
                {accounts && <button className="btn btn-primary" onClick={() => setSheet({ agent: null })}><IconPlus size={14} /> Ny agent</button>}
              </div>
            )}
            <div className="ag-cards">
              {agents.map((a) => (
                <AgentCard key={a.id} a={a} accountLabel={acctLabel(accounts, a.login)} events={events.filter((e) => e.agent_id === a.id).slice(0, 80)}
                  onOpen={() => setOverview(a.id)}
                  onToggle={(v) => act(() => bridge(`agents/${a.id}`, { method: "PATCH", body: JSON.stringify({ enabled: v }) }), v ? `${a.name} är på` : `${a.name} är avstängd`)} />
              ))}
            </div>
          </>
        )}

        {view === "lab" && (
          <Lab strategies={strategies} agents={agents}
            onNewStrategy={() => t && setEditing({ id: null, config: blank(t, "ai") })}
            onEditStrategy={(s) => setEditing({ id: s.id, config: s.config })}
            onMakeAgent={(sid) => { pickView("agents"); setSheet({ agent: null, strategyId: sid }); }}
            onChanged={() => { refresh(); loadStrategies(); }} />
        )}
      </div>
    </>
  );
}
