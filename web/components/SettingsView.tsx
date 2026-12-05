"use client";
import { Select } from "./Select";
import { useEffect, useState } from "react";
import { bridge } from "@/lib/api";
import { usd } from "@/lib/format";
import type { AIProviderId, AIProviderStatus, AISettings } from "@/lib/types";
import { AppearanceSettings } from "./AppearanceSettings";
import { VoiceSettings } from "./VoiceSettings";
import { InstallApp } from "./InstallApp";
import { LockToday } from "./LockToday";
import { ScreenTime } from "./ScreenTime";
import { SoundSettings } from "./SoundSettings";
import { NotificationSettings } from "./NotificationSettings";
import { useSnap } from "./LiveProvider";
import { Segmented } from "./Segmented";
import { useToast } from "./Toast";
import { Toggle } from "./Toggle";
import { Help } from "./Help";
import { UsageSettings } from "./UsageSettings";
import { ConnectorSettings } from "./ConnectorSettings";

type Status = { providers: AIProviderStatus[]; settings: AISettings };

function ProviderCard({ p }: { p: AIProviderStatus }) {
  const ok = p.installed && p.logged_in;
  return (
    <div className="set-provider">
      <div className="row">
        <span className={`dot ${ok ? "on" : "off"}`} />
        <strong>{p.id === "codex" ? "ChatGPT (Codex)" : "Claude (Claude Code)"}</strong>
        <span className="spacer" />
        <span className="small muted">{p.version ?? ""}</span>
      </div>
      <div className="small muted">
        {!p.installed ? "Inte installerat på servern." : p.logged_in ? p.detail ?? "Inloggad" : p.detail ?? "Inte inloggad."}
      </div>
      {!ok && <div className="small set-help">{p.login_help}</div>}
    </div>
  );
}

function ModelSelect({ value, options, onChange }: { value: string; options: { id: string; label: string }[]; onChange: (v: string) => void }) {
  const list = options.length ? options : [{ id: "", label: "Standard" }];
  const known = list.some((o) => o.id === value);
  return (
    <Select className="input set-input" value={value} onChange={(e) => onChange(e.target.value)}>
      {!known && value && <option value={value}>{value}</option>}
      {list.map((o) => <option key={o.id} value={o.id}>{o.label}</option>)}
    </Select>
  );
}

const TABS = [
  { id: "allmant", label: "Allmänt" },
  { id: "notiser", label: "Notiser" },
  { id: "rost", label: "Röst" },
  { id: "ai", label: "AI" },
  { id: "forbrukning", label: "Förbrukning" },
  { id: "regler", label: "Regler" },
] as const;
type Tab = (typeof TABS)[number]["id"];

export function SettingsView() {
  const toast = useToast();
  const [tab, setTab] = useState<Tab>("allmant");
  useEffect(() => {
    const read = () => {
      const h = window.location.hash.slice(1);
      if (TABS.some((t) => t.id === h)) setTab(h as Tab);
    };
    read();
    window.addEventListener("hashchange", read);
    return () => window.removeEventListener("hashchange", read);
  }, []);
  const go = (t: Tab) => {
    setTab(t);
    history.replaceState(null, "", `#${t}`);
  };
  const { snap } = useSnap();
  const [st, setSt] = useState<Status | null>(null);
  const [checking, setChecking] = useState(false);
  const [models, setModels] = useState<Record<AIProviderId, string>>({ claude: "", codex: "" });

  const load = async (refresh = false) => {
    setChecking(true);
    try {
      const s = await bridge<Status>(`ai/status${refresh ? "?refresh=true" : ""}`);
      setSt(s);
      setModels(s.settings.models);
    } catch (e) {
      toast((e as Error).message, true);
    } finally {
      setChecking(false);
    }
  };
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const save = async (patch: Partial<AISettings>) => {
    try {
      const settings = await bridge<AISettings>("ai/settings", { method: "PUT", body: JSON.stringify(patch) });
      setSt((s) => (s ? { ...s, settings } : s));
      toast("Sparat");
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const rules = snap?.status.rules;
  const modelsOf = (id: AIProviderId) => st?.providers.find((p) => p.id === id)?.models ?? [];
  const name = (id: AIProviderId) => (id === "claude" ? "Claude" : "ChatGPT");
  const voiceProvider: AIProviderId = st?.settings.voice_provider ?? "claude";

  // the voice tab's classic (non-realtime) part: which AI answers and with which model
  const classicAI = st && (
    <>
      <div className="set-row">
        <div>
          <div className="set-label lbl-help">
            AI i röstsamtal
            <Help>Claude svarar snabbast i klassisk röst: dess process hålls igång under samtalet. ChatGPT startar om för varje svar (några sekunder extra).</Help>
          </div>
          <div className="small muted">Den som svarar när du pratar.</div>
        </div>
        <Segmented label="AI i röstsamtal" value={voiceProvider} onChange={(v) => save({ voice_provider: v })}
          options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />
      </div>
      <div className="set-row">
        <div>
          <div className="set-label">Modell i röstsamtal</div>
          <div className="small muted">En snabb modell ger kortare väntan{voiceProvider === "claude" ? " – Haiku rekommenderas" : ""}.</div>
        </div>
        <ModelSelect value={st.settings.voice_models?.[voiceProvider] ?? ""} options={modelsOf(voiceProvider)}
          onChange={(v) => save({ voice_models: { ...st.settings.voice_models, [voiceProvider]: v } })} />
      </div>
    </>
  );

  return (
    <>
      <div className="toolbar">
        <h1>Inställningar</h1>
      </div>
      <div className="content settings">
        <nav className="set-tabs" role="tablist" aria-label="Inställningar">
          {TABS.map((t) => (
            <button key={t.id} role="tab" aria-selected={tab === t.id} className={`set-tab ${tab === t.id ? "on" : ""}`} onClick={() => go(t.id)}>
              {t.label}
            </button>
          ))}
        </nav>

        {tab === "allmant" && (
          <>
            <section className="jcard">
              <h2>Utseende</h2>
              <AppearanceSettings />
            </section>
            <section className="jcard">
              <h2>App</h2>
              <LockToday variant="row" />
              <SoundSettings />
              <InstallApp />
              <div className="set-row">
                <div>
                  <div className="set-label">Version</div>
                  <div className="small muted num">{process.env.NEXT_PUBLIC_BUILD_ID || "lokal utvecklingsversion"}</div>
                </div>
              </div>
            </section>
          </>
        )}

        {tab === "notiser" && (
          <section className="jcard" id="notiser">
            <h2>Notiser</h2>
            <NotificationSettings />
          </section>
        )}

        {tab === "rost" && <VoiceSettings classicAI={classicAI} />}

        {tab === "ai" && (
          <>
            <section className="jcard">
              <h2>Chattar</h2>
              {st ? (
                <>
                  <div className="set-row">
                    <div>
                      <div className="set-label">AI för nya chattar</div>
                      <div className="small muted">Gäller textchattar under AI-fliken. En chatt behåller sin AI; modellen kan bytas nere i chatten.</div>
                    </div>
                    <Segmented label="AI för nya chattar" value={st.settings.default_provider} onChange={(v) => save({ default_provider: v })}
                      options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]} />
                  </div>
                  {(["claude", "codex"] as AIProviderId[]).map((id) => (
                    <div className="set-row" key={id}>
                      <div>
                        <div className="set-label">Modell för nya chattar – {name(id)}</div>
                        <div className="small muted">{modelsOf(id).find((m) => m.id === models[id])?.description || "Kan bytas i varje chatt."}</div>
                      </div>
                      <ModelSelect value={models[id]} options={modelsOf(id)} onChange={(v) => {
                        setModels((m) => ({ ...m, [id]: v }));
                        save({ models: { ...st.settings.models, [id]: v } });
                      }} />
                    </div>
                  ))}
                </>
              ) : <div className="empty">Laddar…</div>}
            </section>

            <section className="jcard">
              <h2>Behörighet</h2>
              {st && (
                <div className="set-row">
                  <div>
                    <div className="set-label">AI får lägga, ändra och stänga ordrar</div>
                    <div className="small muted">
                      På: AI:n kan handla när du ber om det. Av: bara analys och förslag. Reglerna gäller alltid, oavsett.
                    </div>
                  </div>
                  <Toggle on={st.settings.allow_trading} onChange={(v) => save({ allow_trading: v })} label="AI får handla" />
                </div>
              )}
            </section>

            <ConnectorSettings />

            <section className="jcard">
              <div className="row set-head">
                <h2>Anslutning</h2>
                <span className="spacer" />
                <button className="btn btn-sm" onClick={() => load(true)} disabled={checking}>
                  {checking ? "Kontrollerar…" : "Kontrollera igen"}
                </button>
              </div>
              <p className="small muted set-lead">
                AI:n körs via dina egna prenumerationer (Claude Code och Codex på servern). De får inga andra verktyg än appens – inget skal, inga filer, ingen webb.
              </p>
              <div className="set-providers">
                {st ? st.providers.map((p) => <ProviderCard key={p.id} p={p} />) : <div className="empty">Laddar…</div>}
              </div>
            </section>
          </>
        )}

        {tab === "forbrukning" && (
          <>
            <section className="jcard">
              <h2>Skärmtid</h2>
              <ScreenTime />
            </section>
            <UsageSettings />
          </>
        )}

        {tab === "regler" && (
          <section className="jcard">
            <h2>Regler för manuell handel</h2>
            <p className="small muted set-lead">
              Gäller din egen handel: dina klick i appen och ordrar som AI-chatten lägger åt dig. Låsta på servern och ändras bara i
              serverns <code>.env</code>. Dagens resultat och antal positioner räknas bara på manuella affärer – agenterna har sina
              egna gränser under Agenter. SL krävs alltid, för alla.
            </p>
            {rules ? (
              <div className="set-rules">
                <div><span className="muted">Stop loss</span><strong>Krävs alltid</strong></div>
                <div><span className="muted">Flytta SL längre bort</span><strong>{rules.allow_sl_widening ? "Tillåtet" : "Nej"}</strong></div>
                <div><span className="muted">Max lot</span><strong>{rules.max_lot_by_symbol && Object.keys(rules.max_lot_by_symbol).length
                  ? Object.entries(rules.max_lot_by_symbol).map(([s, v]) => `${s} ${v.toFixed(2)}`).join(" · ")
                  : rules.max_lot.toFixed(2)}</strong></div>
                <div><span className="muted">Max positioner + ordrar</span><strong>{rules.max_open_positions}</strong></div>
                <div><span className="muted">Daglig förlustgräns</span><strong>{usd(-rules.daily_loss_limit)}</strong></div>
                <div><span className="muted">Dagsmål</span><strong>{usd(rules.profit_target_min)}–{usd(rules.profit_target_max)}</strong></div>
                <div><span className="muted">Lås vid dagsmål</span><strong>{rules.lock_on_profit_target ? "Ja" : "Nej"}</strong></div>
              </div>
            ) : (
              <div className="empty">Laddar…</div>
            )}
          </section>
        )}
      </div>
    </>
  );
}
