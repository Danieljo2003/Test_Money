"use client";

import { Suspense, useState } from "react";
import type { FormEvent } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { authClient } from "@/lib/auth/client";

type AuthMode = "sign-in" | "sign-up" | "request-reset" | "reset-password";

export default function AuthPage() {
  return (
    <Suspense
      fallback={
        <main className="auth-page">
          <section className="auth-card">Cargando acceso…</section>
        </main>
      }
    >
      <AuthForm />
    </Suspense>
  );
}

function AuthForm() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const [mode, setMode] = useState<AuthMode>("sign-in");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [pending, setPending] = useState(false);
  const resetToken = searchParams.get("token") ?? "";
  const activeMode = resetToken ? "reset-password" : mode;

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setNotice("");
    setPending(true);

    const form = new FormData(event.currentTarget);
    const email = String(form.get("email") ?? "").trim();
    const password = String(form.get("password") ?? "");

    try {
      if (activeMode === "request-reset") {
        const result = await authClient.requestPasswordReset({
          email,
          redirectTo: `${window.location.origin}/auth`,
        });
        if (result.error) {
          setError(result.error.message || "No se pudo enviar el enlace.");
          return;
        }
        setNotice(
          "Si el correo está registrado, recibirás un enlace para cambiar la contraseña.",
        );
        return;
      }

      if (activeMode === "reset-password") {
        const result = await authClient.resetPassword({
          newPassword: password,
          token: resetToken,
        });
        if (result.error) {
          setError(result.error.message || "No se pudo cambiar la contraseña.");
          return;
        }
        setMode("sign-in");
        setNotice("Contraseña actualizada. Ya puedes iniciar sesión.");
        router.replace("/auth");
        return;
      }

      const result =
        activeMode === "sign-in"
          ? await authClient.signIn.email({ email, password })
          : await authClient.signUp.email({
              name: String(form.get("name") ?? "").trim(),
              email,
              password,
            });

      if (result.error) {
        setError(result.error.message || "No se pudo completar el acceso.");
        return;
      }

      router.push("/");
    } catch (failure) {
      setError(
        failure instanceof Error
          ? failure.message
          : "No se pudo conectar con el servicio de acceso.",
      );
    } finally {
      setPending(false);
    }
  }

  const isSignUp = activeMode === "sign-up";
  const isRequestReset = activeMode === "request-reset";
  const isResetPassword = activeMode === "reset-password";

  return (
    <main className="auth-page">
      <section className="auth-card" aria-labelledby="auth-title">
        <h1 id="auth-title">
          Test Money <span>Paper</span>
        </h1>
        <p className="muted">
          {isSignUp
            ? "Crea tu usuario para continuar."
            : isRequestReset
              ? "Te enviaremos instrucciones para cambiar tu contraseña."
              : isResetPassword
                ? "Elige una contraseña nueva para tu cuenta."
                : "Inicia sesión en tu cuenta."}
        </p>

        <form className="auth-form" onSubmit={submit}>
          {isSignUp && (
            <label>
              Nombre
              <input
                className="auth-input"
                name="name"
                type="text"
                autoComplete="name"
                minLength={2}
                maxLength={100}
                required
              />
            </label>
          )}
          {!isResetPassword && (
            <label>
              Correo
              <input
                className="auth-input"
                name="email"
                type="email"
                autoComplete="email"
                required
              />
            </label>
          )}
          {!isRequestReset && !isResetPassword && (
            <label>
              Contraseña
              <input
                className="auth-input"
                name="password"
                type="password"
                autoComplete={isSignUp ? "new-password" : "current-password"}
                minLength={8}
                required
              />
            </label>
          )}
          {isResetPassword && (
            <label>
              Nueva contraseña
              <input
                className="auth-input"
                name="password"
                type="password"
                autoComplete="new-password"
                minLength={8}
                required
              />
            </label>
          )}

          {error && (
            <p className="alert" role="alert">
              {error}
            </p>
          )}
          {notice && (
            <p className="success" role="status">
              {notice}
            </p>
          )}

          <button className="primary" type="submit" disabled={pending}>
            {pending
              ? "Procesando…"
              : isSignUp
                ? "Crear cuenta"
                : isRequestReset
                  ? "Enviar enlace"
                  : isResetPassword
                    ? "Guardar contraseña"
                    : "Iniciar sesión"}
          </button>
        </form>

        {activeMode === "sign-in" && (
          <p className="auth-forgot">
            <button
              className="link"
              type="button"
              onClick={() => {
                setError("");
                setNotice("");
                setMode("request-reset");
              }}
            >
              Olvidé mi contraseña
            </button>
          </p>
        )}
        <p className="auth-switch">
          {isSignUp || isResetPassword
            ? "¿Ya tienes cuenta?"
            : isRequestReset
              ? "¿Recordaste tu contraseña?"
              : "¿Primera vez aquí?"}{" "}
          <button
            className="link"
            type="button"
            onClick={() => {
              setError("");
              setNotice("");
              setMode(
                isSignUp || isRequestReset || isResetPassword
                  ? "sign-in"
                  : "sign-up",
              );
            }}
          >
            {isSignUp || isRequestReset || isResetPassword
              ? "Inicia sesión"
              : "Crear cuenta"}
          </button>
        </p>
      </section>
    </main>
  );
}
