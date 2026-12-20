import "./globals.css";
import type { Metadata, Viewport } from "next";

export const metadata: Metadata = { title: "Voice interviews", description: "Structured, evidence-backed voice interviews." };
export const viewport: Viewport = { width: "device-width", initialScale: 1 };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (<html lang="en"><body>{children}</body></html>);
}
