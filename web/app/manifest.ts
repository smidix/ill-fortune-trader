import type { MetadataRoute } from "next";

// Installable on iPhone (Safari → Dela → Lägg till på hemskärmen), Android and desktop Chrome/Edge (install button).
export default function manifest(): MetadataRoute.Manifest {
  return {
    id: "/",
    name: "Ill Fortune Trader",
    short_name: "Ill Fortune",
    description: "Egen tradingplattform mot MT5",
    lang: "sv",
    start_url: "/",
    scope: "/",
    display: "standalone",
    orientation: "any",
    background_color: "#0f1012",
    theme_color: "#0f1012",
    categories: ["finance", "productivity"],
    icons: [
      { src: "/icons/192", sizes: "192x192", type: "image/png", purpose: "any" },
      { src: "/icons/512", sizes: "512x512", type: "image/png", purpose: "any" },
      { src: "/icons/512?maskable=1", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
    shortcuts: [
      { name: "AI-assistent", short_name: "AI", url: "/ai", icons: [{ src: "/icons/96", sizes: "96x96" }] },
      { name: "Agenter", url: "/agents", icons: [{ src: "/icons/96", sizes: "96x96" }] },
      { name: "Journal", url: "/journal", icons: [{ src: "/icons/96", sizes: "96x96" }] },
    ],
  };
}
