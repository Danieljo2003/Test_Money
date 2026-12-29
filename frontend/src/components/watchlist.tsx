"use client";

import type { Mode, ScanEntry } from "@/lib/api";
import { money, percent, signedPercent, tone } from "@/lib/format";

const HINTS: Record<Mode, string> = {
  trend: "Compra al pasar el borde derecho, vende al pasar el izquierdo.",
  test1: "Mismas compras de Tendencia; objetivo +1% y stop -1%.",
  test2: "Mismas compras de Tendencia; stop -1% y trailing tras +1%.",
  long_short:
    "Apuesta a que sube al pasar el borde derecho y a que baja al pasar el izquierdo.",
  candles: "Qué patrón formó la última vela de 5 minutos de cada acción.",
  protected: "Qué patrón formó la última vela de 5 minutos de cada acción.",
};

function describeImpulse(entry: ScanEntry, held: boolean) {
  const { close = 0, entry_level: up = 0, exit_level: down = 0 } = entry;
  if (held) return "Operación abierta";
  if (entry.direction === "long") return "Señal: apuesta a que sube";
  if (entry.direction === "short") return "Señal: apuesta a que baja";
  if (close > up || close < down) return entry.reason;
  return up - close < close - down
    ? `Falta subir ${percent(up / close - 1)}`
    : `Falta bajar ${percent(1 - down / close)}`;
}

export function describe(entry: ScanEntry, held: boolean, mode: Mode) {
  if (held && mode === "test1") return "Test 1 · salida en +1% / -1%";
  if (held && mode === "test2") return "Test 2 · stop dinámico tras +1%";
  if (mode === "candles" || mode === "protected") {
    if (held) return "Operación abierta";
    if (entry.direction === "long") return `Señal al alza: ${entry.reason}`;
    if (entry.direction === "short") return `Señal a la baja: ${entry.reason}`;
    return entry.reason;
  }
  if (entry.close === undefined || !entry.entry_level || !entry.exit_level) {
    return entry.reason;
  }
  if (mode === "long_short") return describeImpulse(entry, held);
  if (held) {
    return entry.direction === "exit"
      ? "Señal de venta"
      : `En cartera · vende ${percent(1 - entry.exit_level / entry.close)} más abajo`;
  }
  if (entry.direction === "long") return "Señal de compra";
  if (entry.direction === "exit") return "Rompió hacia abajo · no compra";
  if (!entry.uptrend) return "Sin tendencia alcista · no compra";
  return `Falta ${percent(entry.entry_level / entry.close - 1)} para comprar`;
}

/** Posición del precio entre la línea de venta y la de compra. */
function RangeTrack({
  entry,
  mode,
  showEnds,
}: {
  entry: ScanEntry;
  mode: Mode;
  showEnds: boolean;
}) {
  if (entry.close === undefined || !entry.entry_level || !entry.exit_level) return null;
  const range = entry.entry_level - entry.exit_level;
  const position = range > 0 ? (entry.close - entry.exit_level) / range : 0;
  return (
    <span className="range">
      <span className="range-track">
        <span
          className="range-dot"
          style={{ left: `${Math.min(Math.max(position, 0), 1) * 100}%` }}
        />
      </span>
      {showEnds && (
        <span className="range-ends">
          <span>
            {mode === "trend" || mode === "test1" || mode === "test2"
              ? "Venta"
              : "Baja"} {money(entry.exit_level)}
          </span>
          <span>
            {mode === "trend" || mode === "test1" || mode === "test2"
              ? "Compra"
              : "Sube"} {money(entry.entry_level)}
          </span>
        </span>
      )}
    </span>
  );
}

export function Watchlist({
  mode,
  entries,
  screenedCount,
  universeCount,
  heldSymbols,
  selected,
  onSelect,
  error,
}: {
  mode: Mode;
  entries: ScanEntry[] | undefined;
  screenedCount: number | undefined;
  universeCount: number | undefined;
  heldSymbols: Set<string>;
  selected: string;
  onSelect: (symbol: string) => void;
  error: string;
}) {
  return (
    <section className="panel watchlist">
      <div className="panel-head">
        <div>
          <h2>Qué vigila el bot</h2>
          <p className="muted">{HINTS[mode]}</p>
          {screenedCount !== undefined && universeCount !== undefined && (
            <p className="muted">
              Analiza {screenedCount} candidatos por liquidez de {universeCount} activos negociables en Alpaca.
            </p>
          )}
        </div>
      </div>
      {!entries && <p className="empty">{error || "Analizando activos negociables de Alpaca…"}</p>}
      <ul>
        {entries?.map((entry) => {
          const change =
            entry.close !== undefined && entry.previous_close
              ? entry.close / entry.previous_close - 1
              : null;
          const held = heldSymbols.has(entry.symbol);
          const signal =
            (held &&
              (mode === "trend" || mode === "test1" || mode === "test2") &&
              entry.direction === "exit") ||
            (!held &&
              (entry.direction === "long" || entry.direction === "short"));
          return (
            <li key={entry.symbol}>
              <button
                type="button"
                aria-pressed={entry.symbol === selected}
                onClick={() => onSelect(entry.symbol)}
              >
                <span className="watch-row">
                  <strong>{entry.symbol}</strong>
                  <span className="watch-price">
                    {entry.close === undefined ? "—" : money(entry.close)}
                    {change !== null && (
                      <span className={tone(change)}>{signedPercent(change)}</span>
                    )}
                  </span>
                </span>
                <RangeTrack entry={entry} mode={mode} showEnds={entry.symbol === selected} />
                <span className={signal ? "watch-note signal" : "watch-note"}>
                  {describe(entry, held, mode)}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
