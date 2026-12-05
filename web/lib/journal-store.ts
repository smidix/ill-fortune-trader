import "server-only";
import { promises as fs } from "fs";
import path from "path";
import { createClient, type SupabaseClient } from "@supabase/supabase-js";
import { bridgeJson } from "./bridge";
import type { Account, JournalEntry, RuleEvent, Trade } from "./types";

// Journal storage. Uses Supabase when SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY are set
// (server-side only, the service key never reaches the browser), otherwise a local JSON file for dev.

let sb: SupabaseClient | null | undefined;
function supabase(): SupabaseClient | null {
  if (sb !== undefined) return sb;
  const url = process.env.SUPABASE_URL;
  const key = process.env.SUPABASE_SERVICE_ROLE_KEY;
  sb = url && key ? createClient(url, key, { auth: { persistSession: false } }) : null;
  return sb;
}

export const storageMode = () => (supabase() ? "supabase" : "local");

const FILE = path.join(process.cwd(), ".data", "journal.json");

async function readLocal(): Promise<Record<string, JournalEntry>> {
  try {
    return JSON.parse(await fs.readFile(FILE, "utf8"));
  } catch {
    return {};
  }
}

export async function listEntries(login: number): Promise<JournalEntry[]> {
  const db = supabase();
  if (!db) return Object.values(await readLocal());
  const { data, error } = await db
    .from("journal_entries")
    .select("position_id, setup, emotion, rule_breaks, notes, updated_at")
    .eq("account_login", login);
  if (error) throw error;
  return data as JournalEntry[];
}

async function upsertAccount(db: SupabaseClient, a: Account): Promise<void> {
  const { error } = await db.from("accounts").upsert(
    { login: a.login, server: a.server, currency: a.currency, is_demo: a.is_demo, updated_at: new Date().toISOString() },
    { onConflict: "login" },
  );
  if (error) throw error;
}

export async function saveEntry(account: Account, e: JournalEntry): Promise<JournalEntry> {
  const clean: JournalEntry = {
    position_id: Number(e.position_id),
    setup: String(e.setup ?? "").slice(0, 200),
    emotion: e.emotion == null ? null : Math.min(5, Math.max(1, Math.round(Number(e.emotion)))),
    rule_breaks: (Array.isArray(e.rule_breaks) ? e.rule_breaks : []).map((x) => String(x).slice(0, 60)).slice(0, 20),
    notes: String(e.notes ?? "").slice(0, 5000),
    updated_at: new Date().toISOString(),
  };
  const db = supabase();
  if (!db) {
    const all = await readLocal();
    all[clean.position_id] = clean;
    await fs.mkdir(path.dirname(FILE), { recursive: true });
    await fs.writeFile(FILE, JSON.stringify(all, null, 2));
    return clean;
  }
  await upsertAccount(db, account);
  const { error } = await db
    .from("journal_entries")
    .upsert({ ...clean, account_login: account.login }, { onConflict: "account_login,position_id" });
  if (error) throw error;
  return clean;
}

/** Mirror MT5 history, daily rule state and rule events into Supabase. No-op without Supabase. */
export async function syncToSupabase(account: Account, trades: Trade[]): Promise<void> {
  const db = supabase();
  if (!db) return;
  const login = account.login;
  const [days, events] = await Promise.all([
    bridgeJson<Array<Record<string, number | string | null>>>("/rules/days?limit=120"),
    bridgeJson<RuleEvent[]>("/rules/events?limit=500"),
  ]);
  await upsertAccount(db, account); // must exist before rows that reference it
  const results = await Promise.all([
    trades.length &&
      db.from("trades").upsert(
        trades.map((t) => ({
          account_login: login,
          position_id: t.position_id,
          symbol: t.symbol,
          side: t.side,
          volume: t.volume,
          open_time: new Date(t.open_time * 1000).toISOString(),
          close_time: new Date(t.close_time * 1000).toISOString(),
          open_price: t.open_price,
          close_price: t.close_price,
          gross_profit: t.gross_profit,
          costs: t.costs,
          net_profit: t.net_profit,
        })),
        { onConflict: "account_login,position_id" },
      ),
    days.length &&
      db.from("daily_stats").upsert(
        days.map((d) => ({
          account_login: login,
          day: d.day,
          start_equity: d.start_equity,
          min_pnl: d.min_pnl,
          max_pnl: d.max_pnl,
          locked: Boolean(d.locked),
          lock_reason: d.lock_reason,
          target_reached: Boolean(d.target_reached_at),
        })),
        { onConflict: "account_login,day" },
      ),
    events.length &&
      db.from("rule_events").upsert(
        events.map((e) => ({
          account_login: login,
          bridge_id: e.id,
          ts: new Date(e.ts * 1000).toISOString(),
          day: e.day,
          kind: e.kind,
          code: e.code,
          message: e.message,
          payload: e.payload,
        })),
        { onConflict: "account_login,bridge_id" },
      ),
  ]);
  for (const r of results) if (r && r.error) throw r.error;
}
