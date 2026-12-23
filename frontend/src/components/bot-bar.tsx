"use client";

import { useRef, useState } from "react";
import { post, useNow, type BotStatus, type Mode, type Scan } from "@/lib/api";
import { clockTime, moment, percent } from "@/lib/format";

type Question = {
  title: string;
  body: string;
  confirm: string;
  danger?: boolean;
  action: () => Promise<void>;
};

const MODES: { value: Mode; label: string }[] = [
  { value: "trend", label: "Tendencia" },
  { value: "long_short", label: "Sube o baja" },
  { value: "candles", label: "Velas" },
];

const RISK_LEVELS = ["0.05%", "0.10%", "0.15%", "0.20%", "0.25%", "1.00%"];

function countdown(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, "0")}`;
}

export function BotBar({
  status,
  error,
  scan,
  onChange,
}: {
  status: BotStatus | null;
  error: string;
  scan: Scan | null;
  onChange: () => void;
}) {
  const now = useNow();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const [question, setQuestion] = useState<Question | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");

  const state = !status
    ? { label: error ? "Sin conexión" : "Conectando…", tone: "off" }
    : status.emergency_stop
      ? { label: "Paro de emergencia", tone: "danger" }
      : status.armed
        ? { label: "Bot operando", tone: "on" }
        : { label: "Bot en pausa", tone: "off" };

  async function run(path: string, body?: object) {
    setBusy(true);
    setFailure("");
    try {
      await post(path, body);
    } catch (caught) {
      setFailure(caught instanceof Error ? caught.message : "No se pudo completar la acción.");
    } finally {
      setBusy(false);
      onChange();
    }
  }

  function ask(next: Question) {
    setQuestion(next);
    dialogRef.current?.showModal();
  }

  function askToStart() {
    ask({
      title: "Iniciar el bot en Paper",
      body: `Modo ${MODES.find((item) => item.value === status?.mode)?.label}. Enviará órdenes con dinero simulado: hasta ${percent(status?.max_asset_exposure ?? 0.2)} de la cuenta por acción y ${status?.max_open_positions ?? 5} posiciones a la vez. Antes de seguir, confirma que nadie más tenga el bot corriendo con esta misma cuenta.`,
      confirm: "Iniciar Paper",
      action: async () => {
        if ("Notification" in window && Notification.permission === "default") {
          await Notification.requestPermission();
        }
        await run("/api/bot/start", { confirmation: "START_PAPER" });
      },
    });
  }

  const market = scan?.market;
  const usesRiskLevel = status?.crypto_trading_enabled || status?.equity_entries_enabled;
  return (
    <section className={`bot-bar ${state.tone}`} aria-label="Control del bot">
      <div className="bot-state" role="status">
        <span className="bot-light" />
        <div>
          <strong>{state.label}</strong>
          <p>{failure || status?.last_error || status?.last_decision || error || "Consultando el estado…"}</p>
        </div>
      </div>
      <dl className="bot-facts">
        <div>
          <dt>Mercado</dt>
          <dd>{!market ? "—" : market.is_open ? "Abierto" : "Cerrado"}</dd>
          <dd className="muted">
            {!market
              ? ""
              : market.is_open
                ? `Cierra a las ${clockTime(market.next_close)}`
                : `Abre el ${moment(market.next_open)}`}
          </dd>
        </div>
        <div>
          <dt>Próxima vela</dt>
          <dd className="numeric">
            {now && market?.is_open ? countdown(300 - (now % 300)) : "—"}
          </dd>
          <dd className="muted">Velas de 5 minutos</dd>
        </div>
        <div>
          <dt>Última revisión</dt>
          <dd>{status?.last_cycle ? clockTime(status.last_cycle) : "—"}</dd>
          <dd className="muted">{status?.armed ? "Revisa en cada vela" : "En pausa no compra ni vende"}</dd>
        </div>
      </dl>
      <div className="mode">
        <span id="mode-label">Modo</span>
        <div className="segmented" role="group" aria-labelledby="mode-label">
          {MODES.map((item) => (
            <button
              key={item.value}
              type="button"
              aria-pressed={status?.mode === item.value}
              disabled={busy || !status || status.armed}
              onClick={() => void run("/api/bot/mode", { mode: item.value })}
            >
              {item.label}
            </button>
          ))}
        </div>
        <span>{status?.armed ? "Pausa el bot para cambiarlo" : "Se aplica al iniciar"}</span>
      </div>
      <div className="bot-actions">
        {usesRiskLevel && (
          <label className="risk-level">
            Riesgo de cripto y señal antigua
            <select
              value={status?.aggression_level}
              disabled={busy || status?.armed}
              onChange={(event) =>
                void run("/api/bot/aggression", {
                  aggression_level: Number(event.target.value),
                })
              }
            >
              {RISK_LEVELS.map((label, index) => (
                <option key={label} value={index + 1}>
                  Nivel {index + 1} · {label}
                </option>
              ))}
            </select>
          </label>
        )}
        {status?.armed ? (
          <button type="button" disabled={busy} onClick={() => void run("/api/bot/pause")}>
            Pausar
          </button>
        ) : status?.emergency_stop ? (
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              ask({
                title: "Quitar el paro de emergencia",
                body: "El bot queda en pausa. Después puedes iniciarlo de nuevo.",
                confirm: "Quitar el paro",
                action: () =>
                  run("/api/bot/reset-emergency-stop", {
                    confirmation: "RESET_EMERGENCY_STOP",
                  }),
              })
            }
          >
            Quitar el paro
          </button>
        ) : (
          <button type="button" className="primary" disabled={busy || !status} onClick={askToStart}>
            Iniciar Paper
          </button>
        )}
        {status && !status.emergency_stop && (
          <button
            type="button"
            className="danger"
            disabled={busy}
            onClick={() =>
              ask({
                title: "Activar el paro de emergencia",
                body: "El bot deja de comprar y de vigilar las ventas hasta que quites el paro. No cierra las posiciones abiertas ni cancela los stops que ya están en Alpaca.",
                confirm: "Activar el paro",
                danger: true,
                action: () => run("/api/bot/emergency-stop"),
              })
            }
          >
            Paro de emergencia
          </button>
        )}
      </div>
      <dialog ref={dialogRef} aria-labelledby="question-title">
        <h2 id="question-title">{question?.title}</h2>
        <p>{question?.body}</p>
        <div className="dialog-actions">
          <button type="button" onClick={() => dialogRef.current?.close()}>
            Cancelar
          </button>
          <button
            type="button"
            className={question?.danger ? "danger" : "primary"}
            onClick={() => {
              dialogRef.current?.close();
              void question?.action();
            }}
          >
            {question?.confirm}
          </button>
        </div>
      </dialog>
    </section>
  );
}
