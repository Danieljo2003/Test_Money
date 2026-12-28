"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { AuthActions } from "@/components/auth-actions";

const pages = [
  { href: "/", label: "Bot de 5 minutos" },
  { href: "/multiactivo", label: "Bot multiactivo" },
];

export function SiteHeader({ children }: { children?: React.ReactNode }) {
  const pathname = usePathname();
  return (
    <header className="topbar">
      <p className="brand">
        Test Money <span>Paper</span>
      </p>
      <nav className="site-nav" aria-label="Páginas">
        {pages.map(({ href, label }) => (
          <Link key={href} href={href} aria-current={pathname === href ? "page" : undefined}>
            {label}
          </Link>
        ))}
      </nav>
      {children}
      <AuthActions />
    </header>
  );
}
