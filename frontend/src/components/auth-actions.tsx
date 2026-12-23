"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { authClient } from "@/lib/auth/client";

export function AuthActions() {
  const router = useRouter();
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  async function signOut() {
    setError("");
    setPending(true);
    try {
      const result = await authClient.signOut();
      if (result.error) {
        setError(result.error.message || "No se pudo cerrar la sesión.");
        return;
      }
      router.push("/auth");
    } catch (failure) {
      setError(
        failure instanceof Error
          ? failure.message
          : "No se pudo cerrar la sesión.",
      );
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="auth-actions">
      {error && <span className="loss" role="alert">{error}</span>}
      <button type="button" onClick={signOut} disabled={pending}>
        {pending ? "Saliendo…" : "Cerrar sesión"}
      </button>
    </div>
  );
}
