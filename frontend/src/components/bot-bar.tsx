"use client";

import { useState } from "react";
import { ProtectionForm } from "@/components/protection-form";
import { useQuestion } from "@/components/question";
import {
  post,
  useNow,
  type BotStatus,
  type Mode,
  type PositionControlMode,
  type Scan,
} from "@/lib/api";
import { clockTime, moment, percent, signedMoney, tone } from "@/lib/format";

const MODES: { value: Mode; label: string }[] = [
  { value: "trend", label: "Tendencia" },
  { value: "test1", label: "Test 1" },
  { value: "test2", label: "Test 2" },
  { value: "long_short", label: "Sube o baja" },
  { value: "candles", label: "Velas" },
  { value: "protected", label: "Protegido" },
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
  const { ask, dialog } = useQuestion();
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

  function askToStart() {
    ask({
      title: "Iniciar el bot en Paper",
      body: `${status?.strategy_comparison_enabled ? "Ejecutará en paralelo las estrategias disponibles" : `Modo ${MODES.find((item) => item.value === status?.mode)?.label}`}. Enviará órdenes con dinero simulado: hasta ${percent(status?.max_asset_exposure ?? 0.2)} de la cuenta por acción y ${status?.max_open_positions ?? 5} posiciones a la vez. Antes de seguir, confirma que nadie más tenga el bot corriendo con esta misma cuenta.`,
      confirm: "Iniciar Paper",
      action: async () => {
        if ("Notification" in window && Notification.permission === "default") {
          await Notification.requestPermission();
        }
        await run("/api/bot/start", { confirmation: "START_PAPER" });
      },
    });
  }

  function togglePositionControl(mode: Exclude<PositionControlMode, "normal">) {
    const nextMode = status?.position_control_mode === mode ? "normal" : mode;
    void run("/api/bot/position-control", { mode: nextMode });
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
          <dt>Agente local</dt>
          <dd>
            {status
              ? status.paper_ai_agent_enabled
                ? `Activado · ${status.ai_agent_model}`
                : "Desactivado"
              : "—"}
          </dd>
          <dd className="muted">
            {status?.paper_ai_agent_enabled
              ? "Si Ollama no responde, bloquea compras nuevas; stops siguen activos"
              : "Actívalo solo tras instalar Ollama y un modelo local"}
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
          <dd className="muted">
            {!status?.armed
              ? "En pausa no compra ni vende"
              : status.mode === "protected"
                ? "Vigila lo abierto cada 15 segundos"
                : "Revisa en cada vela"}
          </dd>
        </div>
        <div>
          <dt>Universo Alpaca</dt>
          <dd>
            {status?.equity_universe_count || status?.crypto_universe_count
              ? `${status.equity_universe_count} acciones/ETF · ${status.crypto_universe_count} cripto`
              : status
                ? "Pendiente de carga"
                : "—"}
          </dd>
          <dd className="muted">
            {status?.equity_universe_count || status?.crypto_universe_count
              ? `${status.symbols.length} acciones/ETF y ${status.crypto_symbols.length} cripto seleccionados por liquidez`
              : status
                ? "Se carga al iniciar Paper"
                : ""}
          </dd>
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
      <div className="mode">
        <span id="position-control-label">Límite de posiciones</span>
        <div
          className="segmented"
          role="group"
          aria-labelledby="position-control-label"
        >
          <button
            type="button"
            aria-pressed={status?.position_control_mode === "thirty"}
            disabled={busy || !status || status.armed}
            onClick={() => togglePositionControl("thirty")}
          >
            Hasta 30
          </button>
          <button
            type="button"
            aria-pressed={status?.position_control_mode === "autonomous"}
            disabled={busy || !status || status.armed}
            onClick={() => togglePositionControl("autonomous")}
          >
            Autónomo
          </button>
        </div>
        <span>
          {status?.armed
            ? "Pausa el bot para cambiarlo"
            : status?.position_control_mode === "thirty"
              ? "Tope 30; el riesgo y la exposición siguen limitados"
              : status?.position_control_mode === "autonomous"
                ? `Ajusta el tope según señales y capacidad (5–${status.max_open_positions})`
                : "Normal: conserva el comportamiento actual"}
        </span>
      </div>
      <div className="mode">
        <span id="strategy-comparison-label">Comparación de estrategias</span>
        <div className="segmented" role="group" aria-labelledby="strategy-comparison-label">
          <button
            type="button"
            aria-pressed={status?.strategy_comparison_enabled}
            disabled={busy || !status || status.armed}
            onClick={() =>
              void run("/api/bot/strategy-comparison", {
                enabled: !status?.strategy_comparison_enabled,
              })
            }
          >
            {status?.strategy_comparison_enabled
              ? "Comparación activa"
              : "Activar todos los modos"}
          </button>
        </div>
        <span>
          {status?.armed
            ? "Pausa el bot para cambiarlo"
            : status?.strategy_comparison_enabled
              ? "Al iniciar, prueba cada estrategia en Paper; máximo 30 posiciones compartidas"
              : "Al activarlo, las estrategias operan en paralelo solo en Paper"}
        </span>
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
      {status?.strategy_comparison_enabled && (
        <div className="strategy-performance">
          <h3>Resultados por estrategia · Paper</h3>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Estrategia</th>
                  <th>Abiertas</th>
                  <th>Cerradas</th>
                  <th>Ganadas</th>
                  <th>Realizado</th>
                  <th>No realizado</th>
                  <th>Retorno</th>
                </tr>
              </thead>
              <tbody>
                {status.strategy_performance.map((item) => (
                  <tr key={item.strategy_key}>
                    <th scope="row">{item.label}</th>
                    <td>{item.open_positions}</td>
                    <td>{item.closed_trades}</td>
                    <td>{item.winning_trades}</td>
                    <td className={tone(item.realized_pl)}>{signedMoney(item.realized_pl)}</td>
                    <td className={tone(item.unrealized_pl)}>
                      {signedMoney(item.unrealized_pl)}
                    </td>
                    <td>{percent(item.return_percent / 100)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p>
            La comparación no separa el saldo de Alpaca por estrategia. Si hay
            operaciones opuestas en un mismo símbolo, sus salidas se administran localmente.
          </p>
        </div>
      )}
      {status?.mode === "protected" && (
        <ProtectionForm
          // Al guardar llegan los números nuevos y el formulario empieza de cero.
          key={JSON.stringify(status.protection)}
          protection={status.protection}
          disabled={busy || status.armed}
          onSave={(protection) => void run("/api/bot/protection", protection)}
        />
      )}
      {dialog}
    </section>
  );
}
