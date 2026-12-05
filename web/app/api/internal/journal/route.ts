import { timingSafeEqual } from "crypto";
import { NextResponse } from "next/server";
import { bridgeJson } from "@/lib/bridge";
import { listEntries, saveEntry } from "@/lib/journal-store";
import type { Account, JournalEntry } from "@/lib/types";

// Server-to-server only: the bridge reads (and, for the AI assistant, appends to) journal notes here.
// Authenticated with the bridge API key, not the app session; the middleware lets /api/internal through.
function authorized(req: Request): boolean {
  const key = process.env.BRIDGE_API_KEY ?? "";
  const got = (req.headers.get("authorization") ?? "").replace(/^Bearer /i, "");
  if (key.length < 32 || got.length !== key.length) return false;
  return timingSafeEqual(Buffer.from(got), Buffer.from(key));
}

export const dynamic = "force-dynamic";

export async function GET(req: Request) {
  if (!authorized(req)) return NextResponse.json({ error: "UNAUTHORIZED" }, { status: 401 });
  const login = Number(new URL(req.url).searchParams.get("login"));
  if (!login) return NextResponse.json({ error: "BAD_REQUEST", message: "login saknas" }, { status: 400 });
  return NextResponse.json(await listEntries(login));
}

// Append a note (and optionally set the setup) on one trade of the bridge's current account.
export async function POST(req: Request) {
  if (!authorized(req)) return NextResponse.json({ error: "UNAUTHORIZED" }, { status: 401 });
  const b = (await req.json()) as { position_id?: number; note?: string; setup?: string };
  if (!b.position_id || !b.note?.trim()) {
    return NextResponse.json({ error: "BAD_REQUEST", message: "position_id och note krävs" }, { status: 400 });
  }
  const { account } = await bridgeJson<{ account: Account }>("/account");
  const cur = (await listEntries(account.login)).find((e) => Number(e.position_id) === Number(b.position_id));
  const stamp = new Date().toLocaleString("sv-SE", { timeZone: "Europe/Stockholm", dateStyle: "short", timeStyle: "short" });
  const notes = [cur?.notes?.trim(), `[${stamp} via AI] ${b.note.trim()}`].filter(Boolean).join("\n\n");
  const entry: JournalEntry = {
    position_id: Number(b.position_id),
    setup: b.setup?.trim() || cur?.setup || "",
    emotion: cur?.emotion ?? null,
    rule_breaks: cur?.rule_breaks ?? [],
    notes,
  };
  return NextResponse.json(await saveEntry(account, entry));
}
