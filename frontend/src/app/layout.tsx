import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Test Money | Bot Paper",
  description: "Panel del bot de trading en velas de 5 minutos con dinero simulado.",
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="es" className="h-full antialiased">
      <body className="min-h-full">{children}</body>
    </html>
  );
}
