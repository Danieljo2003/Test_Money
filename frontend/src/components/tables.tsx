"use client";

import { useState } from "react";
import {
  usePolling,
  type ActivityEvent,
  type Mode,
  type Position, type ScanEntry,
} from "@/lib/api";
import {
  moment,
  money,
  signedMoney,
  signedPercent,
  tone,
  type TradeWithResult,
} from "@/lib/format";

export function Positions({
  mode,
  positions,
  stops,
  scan,
  onSelect,
}: {
  mode: Mode;
  positions: Position[] | null;
  stops: Map<string, number | null>;
  scan: Map<string, ScanEntry>;
  onSelect: (symbol: string) => void;
}) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Posiciones abiertas</h2>
      </div>
      {!positions?.length ? (
        <p className="empty">
          {positions ? "No tienes posiciones. Aparecerán aquí cuando el bot compre." : "Cargando posiciones…"}
        </p>
      ) : (
        <div className="table-scroll">
          <table>
            <thead>
              <tr>
                <th>Acción</th>
                <th className="right">Valor</th>
                <th className="right">Ganancia</th>
                <th className="right">Entrada</th>
                {mode === "trend" && <th className="right">Vende bajo</th>}
                <th className="right">Stop</th>
              </tr>
            </thead>
            <tbody>
              {positions.map((position) => {
                const exitLevel = scan.get(position.symbol)?.exit_level;
                const stop = stops.get(position.symbol);
                return (
                  <tr key={position.symbol}>
                    <td>
                      {scan.has(position.symbol) ? (
                        <button
                          type="button"
                          className="link"
                          onClick={() => onSelect(position.symbol)}
                        >
                          {position.symbol}
                        </button>
                      ) : (
                        <strong>{position.symbol}</strong>
                      )}
                      <small>
                        {position.side === "short" ? "A la baja" : "Al alza"} ·{" "}
                        {Math.abs(position.quantity)} unidades
                      </small>
                    </td>
                    <td className="right">{money(Math.abs(position.market_value))}</td>
                    <td className={`right ${tone(position.unrealized_pl)}`}>
                      {signedMoney(position.unrealized_pl)}
                      <small>{signedPercent(position.unrealized_pl_percent / 100)}</small>
                    </td>
                    <td className="right">{money(position.average_entry_price)}</td>
                    {mode === "trend" && (
                      <td className="right">{exitLevel ? money(exitLevel) : "—"}</td>
                    )}
                    <td className="right">{stop ? money(stop) : "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

const EVENT_LABELS: Record<ActivityEvent["kind"], string> = {
  buy: "Compra",
  sell: "Venta",
  stop: "Stop",
  blocked: "No operó",
  exit_submitted: "Decidió vender",
};
const ORDER_STATUS: Record<string, string> = {
  filled: "ejecutada",
  partially_filled: "ejecutada en parte",
  new: "activa",
  accepted: "aceptada",
  pending_new: "enviada",
  pending_submission: "por enviar",
  submission_unknown: "sin confirmar",
  not_submitted: "no enviada",
  cancelled_before_submit: "cancelada antes de enviar",
  canceled: "cancelada",
  rejected: "rechazada por Alpaca",
  expired: "vencida",
};
const EXIT_REASONS: Record<string, string> = {
  stop_loss: "Tocó el stop.",
  take_profit: "Llegó al objetivo.",
  session_end: "Cerró antes del fin de la sesión.",
  day_average_crossed: "Cruzó el promedio del día.",
  strategy_exit: "Rompió el mínimo de 10 sesiones.",
};

export function History({ trades }: { trades: TradeWithResult[] | undefined }) {
  const [view, setView] = useState<"activity" | "trades">("activity");
  const { data, error } = usePolling<{ events: ActivityEvent[] }>(
    "/api/bot/activity?limit=40",
    15_000,
  );
  const events = data?.events;
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Historial</h2>
        <div className="segmented" role="group" aria-label="Qué mostrar">
          <button
            type="button"
            aria-pressed={view === "activity"}
            onClick={() => setView("activity")}
          >
            Decisiones
          </button>
          <button
            type="button"
            aria-pressed={view === "trades"}
            onClick={() => setView("trades")}
          >
            Compras y ventas
          </button>
        </div>
      </div>
      <div className="history">
        {view === "activity" ? (
          !events?.length ? (
            <p className="empty">
              {events ? "El bot aún no ha tomado decisiones." : error || "Cargando historial…"}
            </p>
          ) : (
            <ol className="feed">
              {events.map((event) => (
                <li key={event.id}>
                  <time dateTime={event.at}>{moment(event.at)}</time>
                  <span className={`tag ${event.kind}`}>{EVENT_LABELS[event.kind]}</span>
                  <p>
                    {event.symbol && <strong>{event.symbol} </strong>}
                    {EXIT_REASONS[event.text] ?? event.text}
                    {event.status && `, ${ORDER_STATUS[event.status] ?? event.status}`}
                  </p>
                </li>
              ))}
            </ol>
          )
        ) : !trades?.length ? (
          <p className="empty">
            {trades ? "No hay operaciones en los últimos 90 días." : "Cargando operaciones…"}
          </p>
        ) : (
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th>Fecha</th>
                  <th>Operación</th>
                  <th className="right">Cantidad</th>
                  <th className="right">Precio</th>
                  <th className="right">Resultado</th>
                </tr>
              </thead>
              <tbody>
                {trades.map((trade) => (
                  <tr key={trade.id}>
                    <td>{moment(trade.filled_at)}</td>
                    <td>
                      <span className={`tag ${trade.side}`}>
                        {trade.label}
                      </span>{" "}
                      <strong>{trade.symbol}</strong>
                    </td>
                    <td className="right">{trade.quantity}</td>
                    <td className="right">{money(trade.price)}</td>
                    <td className={`right ${trade.result === null ? "" : tone(trade.result)}`}>
                      {trade.result === null ? "—" : signedMoney(trade.result)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </section>
  );
}
