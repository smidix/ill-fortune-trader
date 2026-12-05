import "server-only";

// Server-side calls to the bridge. The API key never leaves the Next.js server.
export async function bridgeFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const base = process.env.BRIDGE_URL;
  const key = process.env.BRIDGE_API_KEY;
  if (!base || !key) throw new Error("BRIDGE_URL / BRIDGE_API_KEY not configured");
  return fetch(`${base.replace(/\/$/, "")}${path}`, {
    ...init,
    headers: { ...(init.headers || {}), Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
    cache: "no-store",
    signal: init.signal ?? AbortSignal.timeout(15_000),
  });
}

export async function bridgeJson<T>(path: string, init: RequestInit = {}): Promise<T> {
  const r = await bridgeFetch(path, init);
  if (!r.ok) throw new Error(`bridge ${path}: ${r.status} ${await r.text()}`);
  return r.json() as Promise<T>;
}
