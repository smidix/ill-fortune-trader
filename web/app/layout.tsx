import type { Metadata, Viewport } from "next";
import "react-grid-layout/css/styles.css";
import "./globals.css";
import { SwRegister } from "@/components/SwRegister";
import { ViewportFix } from "@/components/ViewportFix";
import { EARLY_SCRIPT } from "@/lib/appearance";

export const metadata: Metadata = {
  title: "Ill Fortune Trader",
  description: "Egen tradingplattform mot MT5",
  manifest: "/manifest.webmanifest",
  appleWebApp: { capable: true, title: "Ill Fortune Trader", statusBarStyle: "black-translucent" },
  icons: { icon: [{ url: "/icon.svg", type: "image/svg+xml" }, { url: "/icons/192", type: "image/png" }], apple: "/icons/180" },
  robots: { index: false, follow: false },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  // a trading app, not a page: no pinch or double-tap zoom, and iOS doesn't zoom in on a field when it's tapped
  maximumScale: 1,
  userScalable: false,
  viewportFit: "cover",
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#f6f6f8" },
    { media: "(prefers-color-scheme: dark)", color: "#0f1012" },
  ],
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="sv" data-accent="white" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: EARLY_SCRIPT }} />
      </head>
      <body>
        {children}
        <SwRegister />
        <ViewportFix />
      </body>
    </html>
  );
}
