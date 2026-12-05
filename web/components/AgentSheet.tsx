"use client";
// One place for an agent: its name, account, how it trades (thinks for itself = AI strategy, or follows rules = a
// rule strategy), when it trades, and its limits. Behind the scenes the trading part is a strategy; an AI agent gets
// its own (copied if another agent shares it), a rules agent picks one of the rule sets.
import { useEffect, useMemo, useState } from "react";
import { bridge } from "@/lib/api";
import type { Agent, AgentConfig, AIProviderId, AIProviderStatus, SavedAccount, Strategy, StrategyConfig } from "@/lib/types";
import { Help } from "./Help";
import { IconTrash } from "./Icons";
import { Segmented } from "./Segmented";
import { Select } from "./Select";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";
import { Drawer } from "./Drawer";
import { AgentAvatar } from "./AgentAvatar";
import { HoursField } from "./HoursField";

const EMOJIS = ["🦊", "🐺", "🦅", "🐂", "🐻", "🦈", "🐍", "🦁", "🐉", "🤖", "🧠", "⚡", "🔥", "💎", "🚀", "🎯", "🥷", "👑"];
const COLORS = ["blue", "green", "orange", "red", "purple", "pink", "teal", "gray"];

type Accounts = { current: number; accounts: SavedAccount[] };
type Mode = "ai" | "rules";
const WEEKDAYS = ["Mån", "Tis", "Ons", "Tor", "Fre", "Lör", "Sön"];

const HELP = {
  ai: "AI:n läser marknaden vid varje händelse (eller stapel) och bestämmer själv: köp, sälj, stäng eller avvakta – med SL och TP. Den följer dina instruktioner, sin kunskapsbank och lär sig av sina affärer.",
  rules: "Fasta signaler: köper och säljer exakt när reglerna är uppfyllda. Regeluppsättningar skapas och testas i Labb.",
  trigger: "Vid händelser: bara när något händer (strukturbrott, prislucka, EMA 50, öppen position) plus var 4:e timme – sparar mycket AI-förbrukning. Varje stapel: tittar på allt.",
  limits: "Kontrolleras på servern vid varje order. När en förlustgräns nås slutar agenten handla (per dag) eller stänger av sig själv (totalt).",
};

const n = (v: string) => (v.trim() === "" ? null : Number(v.replace(",", ".")));
const str = (v: number | null | undefined) => (v == null ? "" : String(v));

export function AgentSheet({ agent, accounts, strategies, agents, onDone, initialStrategyId }: {
  agent: Agent | null;
  accounts: Accounts;
  strategies: Strategy[];
  agents: Agent[];
  onDone: (saved: boolean) => void;
  /** "Gör till agent" from the Labb: start from this strategy */
  initialStrategyId?: number;
}) {
  const toast = useToast();
  const base = strategies.find((s) => s.id === (agent?.strategy_id ?? initialStrategyId));
  const rulesets = strategies.filter((s) => s.config.template !== "ai");
  const c = agent?.config ?? {};
  const [mode, setMode] = useState<Mode>(base ? (base.config.template === "ai" ? "ai" : "rules") : "ai");
  const [name, setName] = useState(agent?.name ?? (base ? base.name : ""));
  const [login, setLogin] = useState(agent?.login ?? accounts.current);
  const [ruleId, setRuleId] = useState(base && base.config.template !== "ai" ? base.id : rulesets[0]?.id ?? 0);
  const aiBase: StrategyConfig | null = base && base.config.template === "ai" ? base.config : null;
  const [ai, setAI] = useState({
    symbol: aiBase?.symbol ?? "BTCUSD",
    timeframe: aiBase?.timeframe ?? "M15",
    instructions: aiBase?.ai_strategy?.instructions ?? "",
    trigger: aiBase?.ai_strategy?.trigger ?? "events",
    learn: aiBase?.ai_strategy?.learn !== false,
  });
  const ruleCfg = strategies.find((s) => s.id === ruleId)?.config;
  const hoursOf = mode === "ai" ? aiBase : ruleCfg;
  const [hours, setHours] = useState({ from: hoursOf?.filters.hours_from ?? 0, to: hoursOf?.filters.hours_to ?? 24, days: hoursOf?.filters.weekdays ?? [0, 1, 2, 3, 4] });
  useEffect(() => { // switching rule set: show its hours
    if (mode === "rules" && ruleCfg) setHours({ from: ruleCfg.filters.hours_from, to: ruleCfg.filters.hours_to, days: ruleCfg.filters.weekdays });
  }, [ruleId, mode]); // eslint-disable-line react-hooks/exhaustive-deps
  const [lim, setLim] = useState({
    max_lot: str(c.limits?.max_lot), max_positions: str(c.limits?.max_positions),
    max_daily_loss: str(c.limits?.max_daily_loss), max_total_loss: str(c.limits?.max_total_loss), capital: str(c.limits?.capital),
  });
  const [provider, setProvider] = useState<AIProviderId>(c.ai?.provider ?? "claude");
  const [look, setLook] = useState<{ emoji: string | null; color: string | null }>({ emoji: c.look?.emoji ?? null, color: c.look?.color ?? "blue" });
  const [model, setModel] = useState(c.ai?.model ?? "");
  const [models, setModels] = useState<AIProviderStatus[]>([]);
  const [templates, setTemplates] = useState<{ symbols: string[]; timeframes: string[] } | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    bridge<{ providers: AIProviderStatus[] }>("ai/status").then((s) => setModels(s.providers)).catch(() => {});
    bridge<{ symbols: string[]; timeframes: string[] }>("strategies/templates").then(setTemplates).catch(() => {});
  }, []);
  const modelList = (models.find((p) => p.id === provider)?.models ?? []).filter((m) => m.id);
  const shared = (sid: number) => agents.some((a) => a.strategy_id === sid && a.id !== agent?.id);

  const canSave = name.trim() && (mode === "rules" ? !!ruleId : ai.instructions.trim().length >= 20);
  const save = async () => {
    if (!canSave) return toast(mode === "ai" ? "Skriv några meningar om hur agenten ska handla." : "Välj en regeluppsättning.", true);
    setBusy(true);
    try {
      const filters = { hours_from: hours.from, hours_to: hours.to, weekdays: hours.days };
      let sid: number;
      if (mode === "ai") {
        const cfg: StrategyConfig = {
          ...(aiBase ?? {
            template: "ai", params: {}, ai_filter: { enabled: false, provider: "claude", instructions: "" },
            risk: { atr_period: 14, sl_atr: 1.5, tp_atr: 3, sizing: "fixed", lot: 0.01, risk_usd: 20 },
            filters: { hours_from: 0, hours_to: 24, weekdays: [0, 1, 2, 3, 4], close_on_opposite: false, max_positions: 1 },
          }),
          name: name.trim(), template: "ai", symbol: ai.symbol, timeframe: ai.timeframe,
          filters: { ...(aiBase?.filters ?? { close_on_opposite: false, max_positions: 1 }), ...filters },
          ai_strategy: { ...(aiBase?.ai_strategy ?? {}), provider, instructions: ai.instructions.trim(), trigger: ai.trigger, learn: ai.learn },
        } as StrategyConfig;
        const reuse = base && base.config.template === "ai" && !shared(base.id);
        const st = await bridge<Strategy>(reuse ? `strategies/${base!.id}` : "strategies", { method: reuse ? "PUT" : "POST", body: JSON.stringify(cfg) });
        sid = st.id;
      } else {
        sid = ruleId;
        const rc = strategies.find((s) => s.id === ruleId)!.config;
        const changed = rc.filters.hours_from !== hours.from || rc.filters.hours_to !== hours.to || rc.filters.weekdays.join() !== hours.days.join();
        if (changed) { // the hours belong to the rule set: copy it if another agent uses it
          const cfg = { ...rc, filters: { ...rc.filters, ...filters }, ...(shared(ruleId) ? { name: `${rc.name} (${name.trim()})`.slice(0, 60) } : {}) };
          const st = await bridge<Strategy>(shared(ruleId) ? "strategies" : `strategies/${ruleId}`, { method: shared(ruleId) ? "POST" : "PUT", body: JSON.stringify(cfg) });
          sid = st.id;
        }
      }
      const config: AgentConfig = {
        limits: { max_lot: n(lim.max_lot), max_positions: n(lim.max_positions), max_daily_loss: n(lim.max_daily_loss), max_total_loss: n(lim.max_total_loss), capital: n(lim.capital) },
        ai: { provider, model },
        look,
      };
      const body = { name: name.trim(), strategy_id: sid, config, ...(agent && agent.login === login ? {} : { login }) };
      if (agent) await bridge(`agents/${agent.id}`, { method: "PATCH", body: JSON.stringify(body) });
      else await bridge("agents", { method: "POST", body: JSON.stringify({ ...body, login }) });
      toast(agent ? `${name.trim()} sparad` : `${name.trim()} skapad – slå på den när du är redo`);
      onDone(true);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setBusy(false);
    }
  };
  const remove = async () => {
    if (!agent || !confirm(`Ta bort ${agent.name}? Öppna positioner ligger kvar med sin SL/TP.`)) return;
    try {
      if (agent.enabled) await bridge(`agents/${agent.id}`, { method: "PATCH", body: JSON.stringify({ enabled: false }) });
      await bridge(`agents/${agent.id}`, { method: "DELETE" });
      toast(`${agent.name} borttagen`);
      onDone(true);
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const acct = useMemo(() => accounts.accounts, [accounts]);
  return (
    <Drawer title={agent ? agent.name : "Ny agent"} subtitle={agent ? "Ändra hur agenten handlar" : "Ge den ett namn och välj hur den ska handla"}
      onClose={() => onDone(false)}
      footer={<>
        {agent && <button className="btn btn-sm sheet-del" onClick={remove}><IconTrash size={14} /> Ta bort</button>}
        <span className="spacer" />
        <button className="btn btn-primary" onClick={save} disabled={busy}>{busy ? "Sparar…" : agent ? "Spara" : "Skapa agent"}</button>
      </>}>
      <div className="ag-sheet">
      <div className="look-row">
        <AgentAvatar emoji={look.emoji} color={look.color} name={name} size={52} />
        <div className="field" style={{ flex: 1 }}>
          <label>Namn</label>
          <input className="input" value={name} maxLength={60} placeholder="Erik" onChange={(e) => setName(e.target.value)} />
        </div>
      </div>
      <div className="look-pick">
        <div className="look-emojis">
          <button type="button" className={`look-e ${!look.emoji ? "on" : ""}`} onClick={() => setLook({ ...look, emoji: null })} title="Första bokstaven">Aa</button>
          {EMOJIS.map((e) => <button key={e} type="button" className={`look-e ${look.emoji === e ? "on" : ""}`} onClick={() => setLook({ ...look, emoji: e })}>{e}</button>)}
        </div>
        <div className="look-colors">
          {COLORS.map((c) => <button key={c} type="button" aria-label={c} className={`look-c av-${c} ${look.color === c ? "on" : ""}`} onClick={() => setLook({ ...look, color: c })} />)}
        </div>
      </div>

      <div className="sheet-row">
        <div className="field">
          <label>Konto</label>
          <Select className="input" value={String(login)} onChange={(e) => setLogin(Number(e.target.value))} disabled={!!agent?.enabled}>
            {acct.map((a) => <option key={a.login} value={a.login}>{a.label || a.server} · #{a.login}{a.demo === false ? " · riktigt" : ""}</option>)}
          </Select>
          {agent?.enabled && <span className="small muted">Stäng av agenten för att byta konto</span>}
        </div>
      </div>

      <div className="field">
        <label>Hur ska {name.trim() || "agenten"} handla?</label>
        <div className="mode-pick" role="radiogroup">
          <button type="button" role="radio" aria-checked={mode === "ai"} className={`mode ${mode === "ai" ? "on" : ""}`} onClick={() => setMode("ai")}>
            <strong>Tänker själv</strong><span className="small muted">AI läser marknaden och bestämmer själv</span>
          </button>
          <button type="button" role="radio" aria-checked={mode === "rules"} className={`mode ${mode === "rules" ? "on" : ""}`} onClick={() => setMode("rules")}>
            <strong>Följer regler</strong><span className="small muted">Köper och säljer på fasta signaler</span>
          </button>
        </div>
      </div>

      {mode === "ai" ? (
        <>
          <div className="field">
            <label>Instruktioner</label>
            <textarea className="input" rows={5} maxLength={4000} value={ai.instructions} onChange={(e) => setAI({ ...ai, instructions: e.target.value })}
              placeholder="Handla med H1-trenden. Gå in på rekyler till EMA 50 eller en prislucka, SL bakom senaste swing, TP minst 1,5R. Avstå när marknaden hackar." />
          </div>
          <div className="sheet-row">
            <div className="field">
              <label>Symbol</label>
              <Select className="input" value={ai.symbol} onChange={(e) => setAI({ ...ai, symbol: e.target.value })}>
                {(templates?.symbols ?? [ai.symbol]).map((x) => <option key={x}>{x}</option>)}
              </Select>
            </div>
            <div className="field">
              <label>Tidsram</label>
              <Select className="input" value={ai.timeframe} onChange={(e) => setAI({ ...ai, timeframe: e.target.value })}>
                {(templates?.timeframes ?? [ai.timeframe]).filter((x) => x !== "M1").map((x) => <option key={x}>{x}</option>)}
              </Select>
            </div>
            <div className="field">
              <label className="lbl-help">Tittar<Help>{HELP.trigger}</Help></label>
              <Segmented label="Tittar" value={ai.trigger} onChange={(v: "events" | "every_bar") => setAI({ ...ai, trigger: v })}
                options={[{ value: "events", label: "Vid händelser" }, { value: "every_bar", label: "Varje stapel" }]} />
            </div>
          </div>
          <div className="set-row">
            <div><div className="set-label">Lär sig av sina affärer</div></div>
            <Toggle on={ai.learn} onChange={(v) => setAI({ ...ai, learn: v })} label="Lär sig" />
          </div>
        </>
      ) : (
        <div className="field">
          <label>Regler</label>
          {rulesets.length ? (
            <Select className="input" value={String(ruleId)} onChange={(e) => setRuleId(Number(e.target.value))}>
              {rulesets.map((s) => <option key={s.id} value={s.id}>{s.name} · {s.config.symbol} {s.config.timeframe}</option>)}
            </Select>
          ) : <span className="small muted">Inga regeluppsättningar än – skapa en i Labb.</span>}
        </div>
      )}

      <div className="field">
        <label>Handlar</label>
        <HoursField value={hours} onChange={setHours} />
      </div>

      <div className="field">
        <label>Gränser</label>
        <p className="small muted" style={{ margin: 0 }}>{HELP.limits} Tomt = ingen gräns.</p>
        <div className="ag-grid ag-grid-4">
          <div className="field"><label>Max förlust per dag (USD)</label><input className="input" inputMode="decimal" value={lim.max_daily_loss} placeholder="Ingen" onChange={(e) => setLim({ ...lim, max_daily_loss: e.target.value })} /></div>
          <div className="field"><label>Max förlust totalt (USD)</label><input className="input" inputMode="decimal" value={lim.max_total_loss} placeholder="Ingen" onChange={(e) => setLim({ ...lim, max_total_loss: e.target.value })} /></div>
          <div className="field"><label>Max affärer samtidigt</label><input className="input" type="number" min={1} max={20} value={lim.max_positions} placeholder={`Strategins (${hoursOf?.filters.max_positions ?? 1})`} onChange={(e) => setLim({ ...lim, max_positions: e.target.value })} /></div>
          <div className="field"><label>Budget (USD)</label><input className="input" inputMode="decimal" value={lim.capital} placeholder="Ingen" onChange={(e) => setLim({ ...lim, capital: e.target.value })} /></div>
          <div className="field"><label>Max lot</label><input className="input" inputMode="decimal" value={lim.max_lot} placeholder="0,10" onChange={(e) => setLim({ ...lim, max_lot: e.target.value })} /></div>
        </div>
      </div>

      <details className="sheet-more" open={mode === "ai"}>
        <summary>{mode === "ai" ? "AI som tänker" : "AI-modell (för AI-filter)"}</summary>
        <div className="sheet-row sheet-ai">
          <div className="field">
            <label>AI</label>
            <Segmented label="AI" value={provider} onChange={(v: AIProviderId) => { setProvider(v); setModel(""); }}
              options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />
          </div>
          <div className="field">
            <label>Modell</label>
            <Select className="input" value={model} onChange={(e) => setModel(e.target.value)}>
              <option value="">Standard</option>
              {modelList.map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
            </Select>
          </div>
        </div>
      </details>

      </div>
    </Drawer>
  );
}
