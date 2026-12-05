import { NextResponse } from "next/server";
import { bridgeJson } from "@/lib/bridge";
import { listEntries, saveEntry, storageMode, syncToSupabase } from "@/lib/journal-store";
import type { Account, JournalEntry, Trade } from "@/lib/types";

export async function GET(req: Request) {
  const q = new URL(req.url).searchParams;
  const days = Math.min(Math.max(Number(q.get("days") || 90), 1), 3650);
  // scope: "current" (the account the app is on, live from MT5) or, from the bridge's archive of all accounts:
  // "all" | "demo" | "real" | "login:<n>" | "agent:<id>"
  const scope = q.get("scope") || "current";
  try {
    const { account } = await bridgeJson<{ account: Account }>("/account");
    const trades =
      scope === "current"
        ? await bridgeJson<Trade[]>(`/trades?days=${days}`)
        : await bridgeJson<Trade[]>(`/trades/archive?days=${days}&scope=${encodeURIComponent(scope)}`);
    const logins = new Set<number>([account.login, ...trades.map((t) => t.login ?? account.login)]);
    const entries = (await Promise.all([...logins].map((l) => listEntries(l)))).flat();
    let syncError: string | null = null;
    if (scope === "current") await syncToSupabase(account, trades).catch((e) => (syncError = String(e?.message ?? e)));
    return NextResponse.json({ trades, entries, storage: storageMode(), syncError, current: account.login });
  } catch (e) {
    return NextResponse.json({ error: "JOURNAL", message: String((e as Error).message) }, { status: 503 });
  }
}

export async function PUT(req: Request) {
  const body = (await req.json()) as JournalEntry;
  if (!body?.position_id) return NextResponse.json({ error: "BAD_REQUEST", message: "position_id saknas" }, { status: 400 });
  const { account } = await bridgeJson<{ account: Account }>("/account");
  // a note on a trade of another account (journal filtered across accounts) is stored under that account
  const login = Number((body as JournalEntry & { login?: number }).login) || account.login;
  return NextResponse.json(await saveEntry(login === account.login ? account : { ...account, login }, body));
}
