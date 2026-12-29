"use client";

import { useState } from "react";
import { useQuestion } from "@/components/question";
import {
  post,
  useNow,
  usePolling,
  type ActivityEvent,
  type Mode,
  type Position,
  type ScanEntry,
  type Trade,
} from "@/lib/api";
import {
  duration,
  moment,
  money,
  signedMoney,
  signedPercent,
  tone,
  tradeLabel,
} from "@/lib/format";

export function Positions({
  mode,
  positions,
  stops,
  targets,
  scan,
  armed,
  marketOpen,
  trades,
  onSelect,
  onChange,
}: {
  mode: Mode;
  positions: Position[] | null;
  stops: Map<string, number | null>;
  targets: Map<string, number | null>;
  scan: Map<string, ScanEntry>;
  armed: boolean;
  marketOpen: boolean;
  trades: Trade[] | undefined;
  onSelect: (symbol: string) => void;
  onChange: () => void;
}) {
  const now = useNow();
  const { ask, dialog } = useQuestion();
  const [closing, setClosing] = useState<string[]>([]);
  const [failure, setFailure] = useState("");
  // Las criptomonedas se negocian a toda hora.
  const closable = positions?.filter((item) => marketOpen || item.symbol.includes("/")) ?? [];

  async function close(symbols: string[]) {
    setClosing(symbols);
    setFailure("");
    try {
      const { results } = await post<{
        results: { symbol: string; ok: boolean; message: string }[];
      }>("/api/positions/close", { confirmation: "CLOSE_POSITIONS", symbols });
      setFailure(
        results
          .filter((item) => !item.ok)
          .map((item) => item.message)
          .join(" "),
      );
    } catch (caught) {
      setFailure(caught instanceof Error ? caught.message : "No se pudo completar el cierre.");
    } finally {
      setClosing([]);
      onChange();
    }
  }

  function askToClose(items: Position[]) {
    const result = items.reduce((sum, item) => sum + item.unrealized_pl, 0);
    const [first] = items;
    ask({
      title: items.length > 1 ? `Cerrar las ${items.length} operaciones` : `Cerrar ${first.symbol}`,
      body: `${items.length > 1 ? "Se cierran" : "Se cierra"} al precio de mercado y se cancelan su stop y su objetivo. Ahora ${items.length > 1 ? "suman" : "va en"} ${signedMoney(result)}; el resultado final puede variar un poco.${armed ? " El bot sigue encendido y puede abrir otras en la próxima vela. Si no quieres que lo haga, páusalo primero." : ""}`,
      confirm: items.length > 1 ? "Cerrar todas" : "Cerrar operación",
      danger: true,
      action: () => close(items.map((item) => item.symbol)),
    });
  }

  return (
    <section className="panel">
      <div className="panel-head">
        <div>
          <h2>Posiciones abiertas</h2>
          {!!positions?.length && !marketOpen && (
            <p className="muted">Las acciones se pueden cerrar con el mercado abierto.</p>
          )}
        </div>
        {closable.length > 1 && (
          <button
            type="button"
            className="danger small"
            disabled={closing.length > 0}
            onClick={() => askToClose(closable)}
          >
            {closing.length > 1 ? "Cerrando…" : "Cerrar todas"}
          </button>
        )}
      </div>
      {failure && (
        <p className="alert" role="alert">
          {failure}
        </p>
      )}
      {dialog}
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
                <th className="right">Abierta</th>
                <th className="right">Entrada</th>
                {mode === "trend" && <th className="right">Vende bajo</th>}
                {mode === "test1" && <th className="right">Objetivo +1%</th>}
                <th className="right">Stop</th>
                <th aria-label="Cerrar" />
              </tr>
            </thead>
            <tbody>
              {positions.map((position) => {
                const exitLevel = scan.get(position.symbol)?.exit_level;
                const stop = stops.get(position.symbol);
                // Las operaciones llegan de la más nueva a la más antigua.
                const openedAt = trades?.find(
                  (trade) => trade.symbol === position.symbol,
                )?.opened_at;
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
                    <td className="right">
                      {openedAt && now ? duration(Date.parse(openedAt) / 1000, now) : "—"}
                    </td>
                    <td className="right">{money(position.average_entry_price)}</td>
                    {mode === "trend" && (
                      <td className="right">{exitLevel ? money(exitLevel) : "—"}</td>
                    )}
                    {mode === "test1" && (
                      <td className="right">
                        {money(
                          targets.get(position.symbol) ??
                            position.average_entry_price * 1.01,
                        )}
                      </td>
                    )}
                    <td className="right">{stop ? money(stop) : "—"}</td>
                    <td className="right">
                      <button
                        type="button"
                        className="small"
                        aria-label={`Cerrar ${position.symbol}`}
                        disabled={closing.length > 0 || !closable.includes(position)}
                        onClick={() => askToClose([position])}
                      >
                        {closing.includes(position.symbol) ? "Cerrando…" : "Cerrar"}
                      </button>
                    </td>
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
  exit_submitted: "Cierre",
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
  stop_missing: "Se quedó sin stop.",
  profit_protected: "Empezó a devolver la ganancia.",
  losing_too_long: "Llevaba mucho tiempo perdiendo.",
  day_average_crossed: "Cruzó el promedio del día.",
  manual_close: "La cerraste desde el panel.",
  strategy_exit: "Rompió el mínimo de 10 sesiones.",
};

export function History({ trades }: { trades: Trade[] | undefined }) {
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
                        {tradeLabel(trade)}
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
