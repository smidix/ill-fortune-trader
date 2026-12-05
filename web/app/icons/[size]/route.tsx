import { ImageResponse } from "next/og";

// App / PWA icon: rising candles on a dark tile – the same artwork as app/icon.svg (the favicon), drawn with
// plain boxes because the image renderer doesn't do SVG gradients. Coordinates are on the SVG's 64-unit grid.
const CANDLES = [
  { x: 13, wick: [26, 50], body: [31, 44], color: "#7c7c84" },
  { x: 27, wick: [18, 44], body: [23, 38], color: "#ffffff" },
  { x: 41, wick: [10, 36], body: [14, 31], color: "#ffffff" },
];

export async function GET(req: Request, ctx: { params: Promise<{ size: string }> }) {
  const n = Math.min(1024, Math.max(16, Number((await ctx.params).size) || 192));
  // ?maskable=1: smaller mark so Android's round/squircle masks never clip it (safe zone = inner 80 %)
  const k = (new URL(req.url).searchParams.get("maskable") ? 0.66 : 1) * (n / 64);
  const off = (n - 64 * k) / 2;
  const u = (v: number) => off + v * k;
  return new ImageResponse(
    (
      <div style={{ width: "100%", height: "100%", display: "flex", position: "relative", background: "linear-gradient(180deg, #26262b, #08080a)" }}>
        {CANDLES.map((c, i) => (
          <div key={i} style={{ display: "flex" }}>
            <div style={{ position: "absolute", left: u(c.x + 5) - 1.25 * k, top: u(c.wick[0]), width: 2.5 * k, height: (c.wick[1] - c.wick[0]) * k, background: c.color, borderRadius: 2 * k }} />
            <div style={{ position: "absolute", left: u(c.x), top: u(c.body[0]), width: 10 * k, height: (c.body[1] - c.body[0]) * k, background: c.color, borderRadius: 2 * k }} />
          </div>
        ))}
      </div>
    ),
    { width: n, height: n, headers: { "Cache-Control": "public, max-age=604800" } },
  );
}
