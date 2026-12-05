import { NextResponse } from "next/server";
import { bridgeFetch } from "@/lib/bridge";

// Remote MCP endpoint for external assistants (e.g. Grok → Connectors → Custom). Public (no app session): the
// secret in the URL is the key. The bridge checks it against the connector list (Inställningar → AI) and runs the
// tools with a short-lived scoped AI token - same tools, scopes and trading rules as the built-in AI.
export const dynamic = "force-dynamic";

export async function POST(req: Request, { params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  if (!/^ext_[A-Za-z0-9_-]{20,100}$/.test(token)) return NextResponse.json({ error: "not found" }, { status: 404 });
  const body = await req.text();
  if (body.length > 1_000_000) return NextResponse.json({ error: "too large" }, { status: 413 });
  try {
    const r = await bridgeFetch("/mcp/remote", {
      method: "POST", body, headers: { "X-Connector-Token": token }, signal: AbortSignal.timeout(15 * 60_000),
    });
    if (r.status === 202) return new Response(null, { status: 202 });
    return new NextResponse(await r.text(), { status: r.status, headers: { "Content-Type": "application/json" } });
  } catch {
    return NextResponse.json({ jsonrpc: "2.0", id: null, error: { code: -32000, message: "Servern svarar inte." } }, { status: 503 });
  }
}

// Streamable HTTP clients may open a GET stream for server messages; this server has none.
export async function GET() {
  return new Response(null, { status: 405, headers: { Allow: "POST" } });
}

export async function DELETE() {
  return new Response(null, { status: 204 });
}
