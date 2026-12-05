import { NextResponse } from "next/server";
import { bridgeFetch } from "@/lib/bridge";

export async function POST() {
  try {
    const r = await bridgeFetch("/ws-ticket", { method: "POST" });
    const body = await r.json();
    return NextResponse.json({ ...body, url: process.env.NEXT_PUBLIC_BRIDGE_WS_URL }, { status: r.status });
  } catch {
    return NextResponse.json({ error: "BRIDGE_DOWN", message: "Servern svarar inte." }, { status: 503 });
  }
}
