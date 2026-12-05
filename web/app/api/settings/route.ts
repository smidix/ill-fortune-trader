import { NextResponse } from "next/server";
import { readJson, updateJson } from "@/lib/kv-store";

const KEY = /^[a-z0-9_-]{1,40}$/;

export async function GET(req: Request) {
  const key = new URL(req.url).searchParams.get("key") ?? "";
  if (!KEY.test(key)) return NextResponse.json({ error: "BAD_KEY", message: "Ogiltig nyckel" }, { status: 400 });
  const all = await readJson<Record<string, unknown>>("settings", {});
  return NextResponse.json({ value: all[key] ?? null });
}

export async function PUT(req: Request) {
  const { key, value } = (await req.json()) as { key: string; value: unknown };
  if (!KEY.test(key ?? "")) return NextResponse.json({ error: "BAD_KEY", message: "Ogiltig nyckel" }, { status: 400 });
  if (JSON.stringify(value).length > 200_000) return NextResponse.json({ error: "TOO_BIG", message: "För stort" }, { status: 413 });
  await updateJson<Record<string, unknown>>("settings", {}, (all) => ({ ...all, [key]: value }));
  return NextResponse.json({ ok: true });
}
