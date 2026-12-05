import { NextResponse } from "next/server";
import { bridgeFetch } from "@/lib/bridge";
import { publicOrigin } from "@/lib/origin";

// Authenticated proxy to the bridge. Only whitelisted routes are forwarded.
const ALLOW: Array<[string, RegExp]> = [
  ["GET", /^(account|accounts|positions|orders|orders\/margin|snapshot|deals|trades|candles|tick|rules\/status|rules\/events|rules\/days)$/],
  ["DELETE", /^orders\/\d+$/],
  ["POST", /^accounts$/],
  ["POST", /^accounts\/\d+\/switch$/],
  ["DELETE", /^accounts\/\d+$/],
  ["PATCH", /^accounts\/\d+$/],
  ["GET", /^symbols\/[A-Za-z0-9._]+$/],
  ["POST", /^orders(\/preview)?$/],
  ["PATCH", /^positions\/\d+$/],
  ["POST", /^positions\/\d+\/close$/],
  ["POST", /^rules\/lock-today$/], // lock own trading until midnight
  ["GET", /^ai\/(status|conversations|conversations\/[a-f0-9]{32})$/],
  ["PUT", /^ai\/settings$/],
  ["DELETE", /^ai\/conversations\/[a-f0-9]{32}$/],
  ["PATCH", /^ai\/conversations\/[a-f0-9]{32}$/],
  ["POST", /^ai\/(chat|warm|realtime\/session|realtime\/tool|realtime\/log)$/],
  ["GET", /^ai\/realtime$/],
  ["GET", /^usage$/],
  ["GET", /^screen-time$/],
  ["POST", /^screen-time$/],
  ["POST", /^presence$/],
  ["GET", /^trades\/scopes$/],
  ["POST", /^usage\/realtime$/],
  ["PUT", /^ai\/realtime$/],
  ["GET", /^(strategies|strategies\/templates|agents|agents\/events)$/],
  ["POST", /^(strategies|strategies\/backtest|strategies\/sweep|agents|news\/import)$/],
  ["GET", /^(news|ai\/external)$/],
  ["POST", /^ai\/external$/],
  ["PATCH", /^ai\/external\/[0-9a-f]+$/],
  ["DELETE", /^ai\/external\/[0-9a-f]+$/],
  ["PUT", /^strategies\/\d+$/],
  ["PATCH", /^agents\/\d+$/],
  ["DELETE", /^(strategies|agents)\/\d+$/],
  // AI strategies: blind tests and lessons
  ["GET", /^(ai-tests|ai-tests\/\d+|strategies\/\d+\/lessons|lab)$/],
  ["PUT", /^lab\/\d+$/],
  ["POST", /^(ai-tests|ai-tests\/estimate|ai-tests\/\d+\/(cancel|adopt|pause|summarize|variant))$/],
  // Nattforskning (research.py)
  ["GET", /^(research|research\/\d+)$/],
  ["POST", /^(research|research\/\d+\/stop|research\/items\/\d+\/save)$/],
  ["PATCH", /^lessons\/\d+$/],
  ["DELETE", /^lessons\/\d+$/],
  ["GET", /^tp-plans$/],
  ["PUT", /^positions\/\d+\/tp-plan$/],
  ["DELETE", /^positions\/\d+\/tp-plan$/],
  ["GET", /^tts\/(options|diagnose)$/],
  ["PUT", /^tts\/settings$/],
  ["POST", /^tts$/],
  ["GET", /^notify\/config$/],
  ["POST", /^notify\/(subscribe|unsubscribe|test)$/],
  ["PUT", /^notify\/settings$/],
  // price alerts (the chart's bell)
  ["GET", /^alerts$/],
  ["POST", /^alerts$/],
  ["PATCH", /^alerts\/\d+$/],
  ["DELETE", /^alerts\/\d+$/],
];
const STREAMING = new Set(["ai/chat"]);
const BINARY = new Set(["tts"]); // audio/mpeg straight through

async function handle(req: Request, ctx: { params: Promise<{ path: string[] }> }) {
  const { path } = await ctx.params;
  const p = path.join("/");
  if (!ALLOW.some(([m, re]) => m === req.method && re.test(p))) {
    return NextResponse.json({ error: "NOT_ALLOWED", message: "Okänd endpoint." }, { status: 404 });
  }
  if (req.method !== "GET" && req.headers.get("origin") && publicOrigin(req) !== req.headers.get("origin")) {
    return NextResponse.json({ error: "BAD_ORIGIN", message: "Fel origin." }, { status: 403 });
  }
  const qs = new URL(req.url).search;
  try {
    const stream = STREAMING.has(p);
    const r = await bridgeFetch(`/${p}${qs}`, {
      method: req.method,
      body: req.method === "GET" || req.method === "DELETE" ? undefined : await req.text(),
      // AI status runs the CLIs to check logins; chat turns can take minutes (the turn survives a dropped stream)
      signal: AbortSignal.timeout(stream ? 15 * 60_000 : p === "strategies/backtest" || p === "strategies/sweep" ? 10 * 60_000 : p === "ai/status" || p === "ai-tests" || p === "ai-tests/estimate" || /^ai-tests\/\d+\/variant$/.test(p) || p === "tts" || p === "tts/diagnose" || /^accounts(\/\d+\/switch)?$/.test(p) ? 120_000 : 15_000),
    });
    if (BINARY.has(p) && r.ok) {
      return new Response(r.body, { status: 200, headers: { "Content-Type": r.headers.get("content-type") ?? "application/octet-stream", "Cache-Control": "no-store" } });
    }
    if (stream && r.ok && r.body) {
      return new Response(r.body, {
        status: r.status,
        headers: { "Content-Type": "application/x-ndjson", "Cache-Control": "no-store", "X-Accel-Buffering": "no" },
      });
    }
    return new NextResponse(await r.text(), { status: r.status, headers: { "Content-Type": "application/json" } });
  } catch (e) {
    if (/^accounts(\/\d+\/switch)?$/.test(p) && e instanceof Error && e.name === "TimeoutError") {
      // the bridge is up but MT5 took too long to log in (wrong server, slow broker)
      return NextResponse.json({ error: "LOGIN_TIMEOUT", message: "MT5 svarade inte i tid på inloggningen. Kontrollera servern och lösenordet och försök igen om en stund." }, { status: 504 });
    }
    return NextResponse.json({ error: "BRIDGE_DOWN", message: "Servern svarar inte." }, { status: 503 });
  }
}

export { handle as GET, handle as POST, handle as PUT, handle as PATCH, handle as DELETE };
export const dynamic = "force-dynamic";
