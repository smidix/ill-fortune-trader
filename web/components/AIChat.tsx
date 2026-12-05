"use client";
import { DictateButton } from "./Dictate";
import { Select } from "./Select";
import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { ApiErr, bridge } from "@/lib/api";
import type {
  AIConversation,
  AIConversationMeta,
  AIEvent,
  AIMessage,
  AIPart,
  AIProviderId,
  AIProviderStatus,
  AISettings,
} from "@/lib/types";
import { IconMic, IconPlus, IconSend, IconTrash } from "./Icons";
import { streamChat, toolLabel, WRITE_TOOLS } from "@/lib/aiStream";
import { Markdown } from "./Markdown";
import { openVoice } from "./VoiceWidget";
import { Segmented } from "./Segmented";
import { useToast } from "./Toast";

type Status = { providers: AIProviderStatus[]; settings: AISettings };

const PROVIDER_LABEL: Record<AIProviderId, string> = { claude: "Claude", codex: "ChatGPT" };
const SUGGESTIONS = [
  "Hur ser mitt konto ut idag?",
  "Analysera XAUUSD på M15 och H1",
  "Jämför mina tester i Labb – vilken strategi är bäst?",
  "Hitta en strategi för guld och testa den i Labb",
];

function toolError(output: string | null): string | null {
  if (!output) return null;
  try {
    const o = JSON.parse(output);
    if (o && typeof o === "object" && typeof o.message === "string") return o.message;
  } catch {}
  return output.slice(0, 200);
}

function ToolChip({ p }: { p: Extract<AIPart, { type: "tool" }> }) {
  const write = WRITE_TOOLS.has(p.name);
  const state = p.ok === null ? "run" : p.ok ? "ok" : "fail";
  return (
    <details className={`ai-tool ${write ? "write" : ""} ${state}`}>
      <summary>
        <span className="ai-tool-dot" aria-hidden />
        <span className="ai-tool-label">{toolLabel(p.name, p.input)}</span>
        {state === "fail" && <span className="ai-tool-err">{toolError(p.output)}</span>}
      </summary>
      <pre>{JSON.stringify(p.input ?? {}, null, 2)}{p.output ? `\n\n→ ${p.output}` : ""}</pre>
    </details>
  );
}

function Bubble({ m, running }: { m: AIMessage; running?: boolean }) {
  if (m.role === "user") {
    const t = m.parts.map((p) => (p.type === "text" ? p.text : "")).join("");
    return <div className="ai-msg user"><div className="ai-bubble">{t}</div></div>;
  }
  const empty = m.parts.length === 0;
  return (
    <div className="ai-msg bot">
      {m.parts.map((p, i) =>
        p.type === "text" ? (
          <Markdown key={i} text={p.text} />
        ) : p.type === "thinking" ? (
          <details key={i} className="ai-think">
            <summary>Tankegång</summary>
            <div className="ai-think-body">{p.text}</div>
          </details>
        ) : (
          <ToolChip key={i} p={p} />
        ),
      )}
      {running && <div className="ai-typing" aria-label="Svarar"><span /><span /><span /></div>}
      {!running && empty && !m.error && <div className="muted small">(inget svar)</div>}
      {m.error && <div className="notice notice-err">{m.error}</div>}
    </div>
  );
}

// ---- main view ------------------------------------------------------------------
type Live = { user: string; parts: AIPart[]; error: string | null };

export function AIChat() {
  const toast = useToast();
  const [status, setStatus] = useState<Status | null>(null);
  const [convs, setConvs] = useState<AIConversationMeta[]>([]);
  const [cid, setCid] = useState<string | null>(null);
  const [conv, setConv] = useState<AIConversation | null>(null);
  const [provider, setProvider] = useState<AIProviderId>("claude");
  const [newModel, setNewModel] = useState<string | null>(null); // model picked for the next new chat
  // answers streaming right now, per conversation ("new:…" until the server has given the new chat its id):
  // you can switch conversations, or leave the page, while one or more are still answering
  const [lives, setLives] = useState<Record<string, Live>>({});
  const [draftKey, setDraftKey] = useState(() => `new:${Date.now()}`);
  const [input, setInput] = useState("");
  // /ai?q=… (e.g. "Be AI:n föreslå" in the Labb): start a new chat with the question filled in
  useEffect(() => {
    try {
      const q = new URLSearchParams(window.location.search).get("q");
      if (q) {
        setInput(q);
        window.history.replaceState(null, "", window.location.pathname);
      }
    } catch {}
  }, []);
  const cidRef = useRef<string | null>(null);
  cidRef.current = cid;
  const viewKey = cid ?? draftKey;
  const live = lives[viewKey] ?? null;
  const livesRef = useRef(lives);
  livesRef.current = lives;
  const draftKeyRef = useRef(draftKey);
  draftKeyRef.current = draftKey;
  const scroller = useRef<HTMLDivElement>(null);
  const stick = useRef(true);

  const loadList = useCallback(() => bridge<AIConversationMeta[]>("ai/conversations").then(setConvs).catch(() => {}), []);
  const loadConv = useCallback(async (id: string) => {
    try {
      setConv(await bridge<AIConversation>(`ai/conversations/${id}`));
    } catch (e) {
      if (e instanceof ApiErr && e.status === 404) {
        setCid(null);
        setConv(null);
      }
    }
  }, []);

  useEffect(() => {
    bridge<Status>("ai/status")
      .then((s) => {
        setStatus(s);
        setProvider(s.settings.default_provider);
      })
      .catch((e) => toast((e as Error).message, true));
    loadList();
    try {
      const open = localStorage.getItem("ai-open"); // "Visa i AI" from the voice widget
      if (open) {
        localStorage.removeItem("ai-open");
        setCid(open);
      }
    } catch {}
  }, [loadList, toast]);

  useEffect(() => {
    if (!cid) {
      setConv(null);
      return;
    }
    setConv((c) => (c?.id === cid ? c : null));
    loadConv(cid);
  }, [cid, loadConv]);

  // a turn started elsewhere (or before a reload) is still running: follow it by polling
  useEffect(() => {
    if (!conv?.running || livesRef.current[conv.id]) return;
    const t = setTimeout(() => loadConv(conv.id), 1500);
    return () => clearTimeout(t);
  }, [conv, loadConv, lives]);

  // the list shows which conversations are answering: refresh it while any is
  useEffect(() => {
    if (!convs.some((c) => c.running) && !Object.keys(lives).length) return;
    const t = setTimeout(loadList, 2500);
    return () => clearTimeout(t);
  }, [convs, lives, loadList]);

  useEffect(() => {
    const el = scroller.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [conv, live]);

  /** Sends one message and follows the answer live (in the background if you switch conversation). */
  const send = async (text: string) => {
    const message = text.trim();
    if (!message || livesRef.current[viewKey]) return;
    let key = viewKey;
    const startedIn = cid;
    stick.current = true;
    setInput("");
    const put = (k: string, f: (l: Live) => Live) => setLives((all) => (all[k] ? { ...all, [k]: f(all[k]) } : all));
    setLives((all) => ({ ...all, [key]: { user: message, parts: [], error: null } }));
    const res = await streamChat({ message, conversation_id: startedIn, provider, model: startedIn ? undefined : newModel ?? undefined }, (ev, parts) => {
      if (ev.type === "conversation" && ev.id !== key) {
        const from = key;
        key = ev.id;
        setLives((all) => {
          const { [from]: l, ...rest } = all;
          return l ? { ...rest, [ev.id]: l } : all;
        });
        if (!cidRef.current && from === draftKeyRef.current) setCid(ev.id); // still looking at the new chat
        loadList();
      } else if (ev.type === "error") {
        put(key, (l) => ({ ...l, error: ev.message }));
      } else {
        put(key, (l) => ({ ...l, parts }));
      }
    });
    if (!res.conversationId) {
      put(key, (l) => ({ ...l, error: res.error })); // never reached the server
      return;
    }
    if (cidRef.current === res.conversationId) await loadConv(res.conversationId); // the turn keeps running on the server if only the stream broke
    setLives((all) => {
      const { [key]: _done, ...rest } = all;
      return rest;
    });
    loadList();
  };

  // "Visa i AI" in the voice widget while this page is already open
  useEffect(() => {
    const on = (e: Event) => {
      const id = (e as CustomEvent<{ id?: string }>).detail?.id;
      if (!id) return;
      try {
        localStorage.removeItem("ai-open");
      } catch {}
      loadList();
      setCid(id);
    };
    window.addEventListener("ai-open", on);
    return () => window.removeEventListener("ai-open", on);
  }, [loadList]);

  // a voice call (the floating widget) answered in this conversation
  useEffect(() => {
    const on = (e: Event) => {
      const id = (e as CustomEvent<{ id: string | null }>).detail?.id;
      loadList();
      if (id && id === cidRef.current && !livesRef.current[id]) loadConv(id);
    };
    window.addEventListener("ai-conversation-updated", on);
    return () => window.removeEventListener("ai-conversation-updated", on);
  }, [loadConv, loadList]);

  const [editing, setEditing] = useState<string | null>(null);
  const rename = async (id: string, title: string) => {
    setEditing(null);
    const t = title.trim();
    if (!t || convs.find((c) => c.id === id)?.title === t) return;
    setConvs((all) => all.map((c) => (c.id === id ? { ...c, title: t } : c)));
    try {
      await bridge(`ai/conversations/${id}`, { method: "PATCH", body: JSON.stringify({ title: t }) });
    } catch (e) {
      toast((e as Error).message, true);
      loadList();
    }
  };

  const remove = async (id: string) => {
    if (!confirm("Ta bort samtalet?")) return;
    try {
      await bridge(`ai/conversations/${id}`, { method: "DELETE" });
      if (id === cid) setCid(null);
      loadList();
    } catch (e) {
      toast((e as Error).message, true);
    }
  };

  const activeProvider: AIProviderId = conv?.provider ?? provider;
  const modelOptions = status?.providers.find((p) => p.id === activeProvider)?.models ?? [];
  const model = cid ? conv?.model ?? "" : newModel ?? status?.settings.models[activeProvider] ?? "";
  const pickModel = async (m: string) => {
    if (!cid) return setNewModel(m);
    try {
      await bridge(`ai/conversations/${cid}`, { method: "PATCH", body: JSON.stringify({ model: m }) });
      setConv((c) => (c ? { ...c, model: m || null } : c));
      toast("Modell bytt – gäller från nästa meddelande");
    } catch (e) {
      toast((e as Error).message, true);
    }
  };
  const pst = status?.providers.find((p) => p.id === activeProvider);
  const ready = !!pst?.installed && !!pst?.logged_in;
  const busy = !!live || !!conv?.running;
  const messages = (() => {
    const m = conv?.messages ?? [];
    const last = m[m.length - 1];
    // the server already stores the question of a running turn; the live bubbles show it
    const lastText = last?.parts.map((p) => (p.type === "text" ? p.text : "")).join("").trim();
    return live && last?.role === "user" && lastText === live.user ? m.slice(0, -1) : m;
  })();
  const newChat = () => {
    setCid(null);
    setDraftKey(`new:${Date.now()}`);
  };

  return (
    <>
      <div className="toolbar">
        <h1>AI</h1>
        {cid ? (
          <span className="badge badge-demo">{PROVIDER_LABEL[activeProvider]}</span>
        ) : (
          <Segmented
            label="AI-leverantör"
            value={provider}
            onChange={(v) => { setProvider(v); setNewModel(null); }}
            options={[{ value: "claude", label: "Claude" }, { value: "codex", label: "ChatGPT" }]}
          />
        )}
        {status && (
          <span className="row small muted" title={pst?.detail ?? undefined}>
            <span className={`dot ${ready ? "on" : "off"}`} />
            {ready ? "Ansluten" : "Inte ansluten"}
          </span>
        )}
        {status && (
          <span className={`badge ${status.settings.allow_trading ? "badge-real" : "badge-demo"}`}>
            {status.settings.allow_trading ? "Får handla" : "Endast analys"}
          </span>
        )}
        <div className="spacer" />
        <Select
          className="select ai-conv-select"
          value={cid ?? ""}
          onChange={(e) => (e.target.value ? setCid(e.target.value) : newChat())}
          aria-label="Samtal"
        >
          <option value="">Nytt samtal</option>
          {convs.map((c) => <option key={c.id} value={c.id}>{c.title}</option>)}
        </Select>
        <button className="btn btn-sm btn-primary" onClick={() => openVoice(cid, activeProvider)} disabled={!ready || busy} title="Röstsamtal">
          <IconMic size={14} /> Prata
        </button>
        <button className="btn btn-sm" onClick={newChat}>
          <IconPlus size={14} /> Nytt
        </button>
      </div>

      <div className="ai">
        <aside className="ai-side">
          {convs.length === 0 && <div className="empty">Inga samtal än</div>}
          {convs.map((c) => (
            <div key={c.id} className={`ai-conv ${c.id === cid ? "active" : ""}`}>
              {editing === c.id ? (
                <input
                  className="input ai-conv-edit"
                  autoFocus
                  defaultValue={c.title}
                  maxLength={80}
                  aria-label="Chattens namn"
                  onFocus={(e) => e.currentTarget.select()}
                  onKeyDown={(e) => {
                    if (e.key === "Enter") rename(c.id, e.currentTarget.value);
                    else if (e.key === "Escape") setEditing(null);
                  }}
                  onBlur={(e) => rename(c.id, e.currentTarget.value)}
                />
              ) : (
              <button className="ai-conv-btn" onClick={() => setCid(c.id)}>
                <span
                  className="ai-conv-title"
                  title={c.id === cid ? "Klicka för att byta namn" : undefined}
                  onClick={(e) => {
                    if (c.id !== cid) return; // first click opens the chat, a click on its name renames it
                    e.stopPropagation();
                    setEditing(c.id);
                  }}
                >
                  {(c.running || lives[c.id]) && <span className="spin-sm" aria-label="Svarar" />}
                  {c.title}
                </span>
                <span className="small muted">
                  {PROVIDER_LABEL[c.provider]} · {new Date(c.updated_at * 1000).toLocaleString("sv-SE", { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" })}
                  {c.running || lives[c.id] ? " · svarar…" : ""}
                </span>
              </button>
              )}
              <button className="icon-btn ai-conv-del" onClick={() => remove(c.id)} aria-label="Ta bort samtal" title="Ta bort">
                <IconTrash />
              </button>
            </div>
          ))}
        </aside>

        <section className="ai-main">
          <div
            className="ai-scroll"
            ref={scroller}
            onScroll={(e) => {
              const el = e.currentTarget;
              stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
            }}
          >
            <div className="ai-thread">
              {status && !ready && (
                <div className="notice notice-err">
                  {PROVIDER_LABEL[activeProvider]} är inte ansluten på servern. {pst?.detail}{" "}
                  <Link href="/settings" className="link-btn">Öppna inställningar</Link>
                </div>
              )}
              {!cid && !live && (
                <div className="ai-empty">
                  <p className="muted">
                    Fråga om ditt konto, marknaden eller din journal.
                    {status?.settings.allow_trading
                      ? " AI:n kan också lägga och stänga ordrar när du ber om det – alla regler gäller som vanligt."
                      : " AI:n kan inte handla, skapa agenter eller ändra strategier just nu."}
                  </p>
                  {!status?.settings.allow_trading && <Link href="/settings" className="link-btn small">Slå på i Inställningar → AI</Link>}
                  <div className="ai-suggest">
                    {SUGGESTIONS.map((s) => (
                      <button key={s} className="chip" onClick={() => send(s)} disabled={!ready}>{s}</button>
                    ))}
                  </div>
                </div>
              )}
              {messages.map((m, i) => <Bubble key={i} m={m} />)}
              {conv?.running && !live && (
                <Bubble m={{ role: "assistant", parts: conv.pending ?? [], error: null, ts: 0 }} running />
              )}
              {live && (
                <>
                  <Bubble m={{ role: "user", parts: [{ type: "text", text: live.user }], error: null, ts: 0 }} />
                  <Bubble m={{ role: "assistant", parts: live.parts, error: live.error, ts: 0 }} running={!live.error} />
                </>
              )}
            </div>
          </div>
          <form
            className="ai-composer"
            onSubmit={(e) => {
              e.preventDefault();
              send(input);
            }}
          >
            <div className="ai-box">
              <textarea
                className="ai-input"
                rows={1}
                value={input}
                placeholder={busy ? "Väntar på svar…" : "Skriv ett meddelande…"}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
                    if (!ready) return;
                    e.preventDefault();
                    send(input);
                  }
                }}
              />
              <div className="ai-box-row">
                {status && (
                  <Select className="select select-ghost ai-model" value={model} onChange={(e) => pickModel(e.target.value)} aria-label="AI-modell" title="Modell för den här chatten" disabled={busy}>
                    <option value="">{PROVIDER_LABEL[activeProvider]} – standardmodell</option>
                    {modelOptions.filter((m) => m.id).map((m) => <option key={m.id} value={m.id}>{m.label}</option>)}
                    {model && !modelOptions.some((m) => m.id === model) && <option value={model}>{model}</option>}
                  </Select>
                )}
                <span className="spacer" />
                <DictateButton value={input} onText={setInput} disabled={!ready} />
                <button className="btn btn-primary ai-send" type="submit" disabled={busy || !input.trim() || !ready} aria-label="Skicka">
                  <IconSend />
                </button>
              </div>
            </div>
          </form>
        </section>
      </div>
    </>
  );
}
