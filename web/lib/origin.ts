// The app's public origin as the browser sees it. Behind Caddy, Next.js itself listens on
// 127.0.0.1:3000, so req.url says http://localhost:3000. Caddy sets X-Forwarded-Host/Proto,
// and since Next only listens on localhost, only Caddy can set them.
export function publicOrigin(req: Request): string {
  const url = new URL(req.url);
  const host = req.headers.get("x-forwarded-host") ?? req.headers.get("host") ?? url.host;
  const proto = (req.headers.get("x-forwarded-proto") ?? url.protocol.replace(":", "")).split(",")[0].trim();
  return `${proto}://${host.split(",")[0].trim()}`;
}
