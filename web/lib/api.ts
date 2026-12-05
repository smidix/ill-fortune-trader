// Browser-side helper. Talks only to our own Next.js server (which holds the bridge key).
export class ApiErr extends Error {
  constructor(public code: string, message: string, public status: number) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const r = await fetch(path, { ...init, headers: { "Content-Type": "application/json", ...(init.headers || {}) } });
  if (r.status === 401 && !path.startsWith("/api/login")) {
    window.location.href = "/login";
  }
  const body = await r.json().catch(() => ({}));
  if (!r.ok) {
    const msg = typeof body.message === "string" ? body.message : typeof body.detail === "string" ? body.detail : `Fel ${r.status}`;
    throw new ApiErr(body.error ?? "ERROR", msg, r.status);
  }
  return body as T;
}

export const bridge = <T,>(path: string, init?: RequestInit) => api<T>(`/api/bridge/${path}`, init);
