import type { Metadata } from "next";
import Link from "next/link";
import { AuthActions } from "@/components/auth-actions";
import { MultiAssetPanel } from "@/components/multiasset-panel";

export const metadata: Metadata = {
  title: "Casper | Bot Paper",
  description: "Motor multiactivo con dinero simulado.",
};

export default function CasperPage() {
  return (
    <main className="shell">
      <header className="topbar">
        <h1>
          Casper <span>Paper</span>
        </h1>
        <Link className="page-link" href="/">Bot de 5 minutos</Link>
        <AuthActions />
      </header>
      <div className="casper">
        <MultiAssetPanel />
      </div>
    </main>
  );
}
