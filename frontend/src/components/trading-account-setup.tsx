"use client";

import { useState } from "react";
import type { FormEvent } from "react";
import {
  post,
  type TradingAccountConnection,
} from "@/lib/api";

type TradingAccountSetupProps = {
  onConnected: () => void;
};

export function TradingAccountSetup({
  onConnected,
}: TradingAccountSetupProps) {
  const [apiKey, setApiKey] = useState("");
  const [secretKey, setSecretKey] = useState("");
  const [error, setError] = useState("");
  const [pending, setPending] = useState(false);

  async function connect(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    setPending(true);
    try {
      await post<TradingAccountConnection>("/api/trading-account", {
        api_key: apiKey,
        secret_key: secretKey,
      });
      setApiKey("");
      setSecretKey("");
      onConnected();
    } catch (failure) {
      setError(
        failure instanceof Error
          ? failure.message
          : "No se pudo conectar la cuenta Alpaca Paper.",
      );
    } finally {
      setPending(false);
    }
  }

  return (
    <main className="auth-page">
      <section className="auth-card" aria-labelledby="trading-account-title">
        <h1 id="trading-account-title">Conecta tu cuenta Alpaca Paper</h1>
        <p className="muted">
          Cada usuario necesita sus propias credenciales Paper. Tu cuenta,
          posiciones y controles del bot quedan separados de los demás.
        </p>
        <form className="auth-form" onSubmit={connect}>
          <label>
            API Key Paper
            <input
              className="auth-input"
              type="password"
              autoComplete="off"
              value={apiKey}
              onChange={(event) => setApiKey(event.target.value)}
              required
            />
          </label>
          <label>
            Secret Key Paper
            <input
              className="auth-input"
              type="password"
              autoComplete="new-password"
              value={secretKey}
              onChange={(event) => setSecretKey(event.target.value)}
              required
            />
          </label>
          {error && (
            <p className="alert" role="alert">
              {error}
            </p>
          )}
          <button className="primary" type="submit" disabled={pending}>
            {pending ? "Validando cuenta…" : "Conectar cuenta Paper"}
          </button>
        </form>
        <small className="auth-note">
          Solo se aceptan cuentas Paper. Las claves se cifran en el backend y
          nunca vuelven a mostrarse.
        </small>
      </section>
    </main>
  );
}
