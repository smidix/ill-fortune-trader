import { NextResponse } from "next/server";
import { readJson, updateJson } from "@/lib/kv-store";
import type { Drawing } from "@/lib/types";

type Store = Record<string, Drawing>; // id -> drawing
const SYM = /^[A-Za-z0-9._#-]{1,20}$/;

export async function GET(req: Request) {
  const symbol = new URL(req.url).searchParams.get("symbol") ?? "";
  if (!SYM.test(symbol)) return NextResponse.json({ error: "BAD_SYMBOL", message: "Ogiltig symbol" }, { status: 400 });
  const all = await readJson<Store>("drawings", {});
  return NextResponse.json(Object.values(all).filter((d) => d.symbol === symbol));
}

// Upsert one drawing
export async function PUT(req: Request) {
  const d = (await req.json()) as Drawing;
  if (!d?.id || !SYM.test(d.symbol ?? "") || !Array.isArray(d.points) || typeof d.name !== "string") {
    return NextResponse.json({ error: "BAD_REQUEST", message: "Ogiltig ritning" }, { status: 400 });
  }
  const clean: Drawing = {
    id: String(d.id).slice(0, 64),
    symbol: d.symbol,
    name: d.name.slice(0, 40),
    points: d.points.slice(0, 20).map((p) => ({ timestamp: Number(p.timestamp), value: Number(p.value) })),
    styles: d.styles ?? null,
    extendData: d.extendData ?? null,
    updatedAt: Date.now(),
  };
  await updateJson<Store>("drawings", {}, (all) => ({ ...all, [clean.id]: clean }));
  return NextResponse.json(clean);
}

export async function DELETE(req: Request) {
  const url = new URL(req.url);
  const id = url.searchParams.get("id");
  const symbol = url.searchParams.get("symbol");
  await updateJson<Store>("drawings", {}, (all) => {
    const next = { ...all };
    for (const [k, v] of Object.entries(next)) if ((id && k === id) || (!id && symbol && v.symbol === symbol)) delete next[k];
    return next;
  });
  return NextResponse.json({ ok: true });
}
