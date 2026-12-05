// Shared AI-chat plumbing: event folding, tool labels and the NDJSON stream from /api/bridge/ai/chat.
import type { AIEvent, AIPart, AIProviderId } from "./types";

export const WRITE_TOOLS = new Set(["place_order", "modify_position", "close_position", "cancel_order", "close_partial",
  "set_partial_take_profits", "create_strategy", "update_strategy", "create_agent", "set_agent_enabled"]);

const side = (v: unknown) => (v === "buy" ? "Köp" : v === "sell" ? "Sälj" : String(v ?? ""));

export function toolLabel(name: string, a: Record<string, unknown> | null): string {
  const i = a ?? {};
  const order = `${side(i.side)}${i.kind && i.kind !== "market" ? ` ${i.kind}` : ""} ${i.volume ?? ""} ${i.symbol ?? ""}${
    i.price ? ` @ ${i.price}` : ""
  } · SL ${i.sl ?? "–"}${i.tp ? ` · TP ${i.tp}` : ""}`;
  switch (name) {
    case "get_overview": return "Hämtade konto och positioner";
    case "get_price": return `Pris ${i.symbol ?? ""}`;
    case "get_candles": return `Candles ${i.symbol ?? ""} ${i.timeframe ?? "M15"}`;
    case "get_symbol_spec": return `Symbolinfo ${i.symbol ?? ""}`;
    case "get_journal": return "Läste journalen";
    case "add_journal_note": return `Anteckning på affär #${i.position_id}`;
    case "get_rule_events": return "Läste regelhändelser";
    case "preview_order": return `Provkörde ${order}`;
    case "place_order": return `Order: ${order}`;
    case "modify_position": return `Ändrade #${i.ticket} · SL ${i.sl ?? "–"}${i.tp ? ` · TP ${i.tp}` : ""}`;
    case "close_position": return `Stängde position #${i.ticket}`;
    case "cancel_order": return `Tog bort order #${i.ticket}`;
    case "close_partial": return `Stängde ${i.volume} lot av #${i.ticket}`;
    case "set_partial_take_profits": return `Delmål på #${i.ticket}`;
    case "get_strategy_options": return "Läste strategimallar";
    case "list_strategies": return "Läste strategier";
    case "backtest_strategy": return `Backtestade ${(i.config as { name?: string } | undefined)?.name ?? "strategi"}`;
    case "save_strategy": return `Sparade strategi ${(i.config as { name?: string } | undefined)?.name ?? ""}`;
    case "list_agents": return "Läste agenter";
    case "create_agent": return `Skapade agent på konto ${i.login}`;
    case "set_agent_enabled": return `${i.enabled ? "Startade" : "Stoppade"} agent #${i.agent_id}`;
    default: return name;
  }
}


export function applyEvent(parts: AIPart[], ev: AIEvent): AIPart[] {
  const next = parts.slice();
  if (ev.type === "text" || ev.type === "thinking") {
    const last = next[next.length - 1];
    if (last && last.type === ev.type) next[next.length - 1] = { ...last, text: last.text + ev.delta };
    else next.push({ type: ev.type, text: ev.delta });
  } else if (ev.type === "tool") {
    next.push({ type: "tool", id: ev.id, name: ev.name, input: ev.input, ok: null, output: null });
  } else if (ev.type === "tool_result") {
    for (let i = next.length - 1; i >= 0; i--) {
      const p = next[i];
      if (p.type === "tool" && p.id === ev.id) {
        next[i] = { ...p, ok: ev.ok, output: ev.output };
        break;
      }
    }
  }
  return next;
}


export interface ChatResult {
  conversationId: string | null;
  text: string;
  error: string | null;
}

// How many answers are being streamed right now (any page): the sidebar shows a spinner next to "AI".
let running = 0;
const listeners = new Set<(n: number) => void>();
function setRunning(d: number) {
  running = Math.max(0, running + d);
  listeners.forEach((f) => f(running));
}
export function subscribeRunning(f: (n: number) => void): () => void {
  listeners.add(f);
  f(running);
  return () => listeners.delete(f);
}

/** Send one message and follow the answer. `onEvent` sees every event (for live UI). */
export async function streamChat(
  body: { message: string; conversation_id?: string | null; provider?: AIProviderId; model?: string; voice?: boolean },
  onEvent: (ev: AIEvent, parts: AIPart[]) => void = () => {},
): Promise<ChatResult> {
  let parts: AIPart[] = [];
  let id: string | null = body.conversation_id ?? null;
  let error: string | null = null;
  setRunning(1);
  try {
    const r = await fetch("/api/bridge/ai/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(id ? { message: body.message, conversation_id: id, voice: !!body.voice } : { message: body.message, provider: body.provider, model: body.model || undefined, voice: !!body.voice }),
    });
    if (r.status === 401) window.location.href = "/login";
    if (!r.ok || !r.body) {
      const b = await r.json().catch(() => ({}));
      throw new Error(b.message ?? b.detail ?? `Fel ${r.status}`);
    }
    const reader = r.body.getReader();
    const dec = new TextDecoder();
    let buf = "";
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += dec.decode(value, { stream: true });
      let nl: number;
      while ((nl = buf.indexOf("\n")) >= 0) {
        const line = buf.slice(0, nl).trim();
        buf = buf.slice(nl + 1);
        if (!line) continue;
        const ev = JSON.parse(line) as AIEvent;
        if (ev.type === "conversation") {
          id = ev.id;
          // other views (the AI tab while a voice call answers) pick up the running turn
          window.dispatchEvent(new CustomEvent("ai-conversation-updated", { detail: { id, started: true } }));
        }
        else if (ev.type === "error") error = ev.message;
        else if (ev.type !== "ping" && ev.type !== "done") parts = applyEvent(parts, ev);
        onEvent(ev, parts);
      }
    }
  } catch (e) {
    error = (e as Error).message;
  } finally {
    setRunning(-1);
  }
  window.dispatchEvent(new CustomEvent("ai-conversation-updated", { detail: { id } }));
  return { conversationId: id, text: parts.map((p) => (p.type === "text" ? p.text : "")).join("\n").trim(), error };
}
