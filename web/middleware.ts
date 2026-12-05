import { NextResponse, type NextRequest } from "next/server";
import { publicOrigin } from "@/lib/origin";
import { SESSION_COOKIE, verifySession } from "@/lib/session";

// Every page and API route requires a valid session, except the login page/endpoint, static PWA assets and the
// external-assistant MCP endpoint (/api/mcp/<secret>, checked by the bridge).
export async function middleware(req: NextRequest) {
  const ok = await verifySession(req.cookies.get(SESSION_COOKIE)?.value);
  if (ok) return NextResponse.next();
  if (req.nextUrl.pathname.startsWith("/api/")) {
    return NextResponse.json({ error: "UNAUTHORIZED", message: "Logga in igen." }, { status: 401 });
  }
  return NextResponse.redirect(new URL("/login", publicOrigin(req)));
}

export const config = {
  matcher: ["/((?!login|api/login|api/internal/|api/mcp/|_next/|icons/|icon.svg|manifest.webmanifest|sw.js|favicon.ico).*)"],
};
