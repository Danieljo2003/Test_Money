import type { Metadata } from "next";
import { MultiAssetPanel } from "@/components/multiasset-panel";
import { SiteHeader } from "@/components/site-header";

export const metadata: Metadata = {
  title: "Bot multiactivo | Bot Paper",
  description: "Motor multiactivo con dinero simulado.",
};

export default function MultiAssetPage() {
  return (
    <main className="shell">
      <SiteHeader />
      <h1 className="sr-only">Bot multiactivo</h1>
      <div className="multiasset">
        <MultiAssetPanel />
      </div>
    </main>
  );
}
