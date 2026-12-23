"use client";

import type { ScanEntry } from "@/lib/api";
import { money, percent, signedPercent, tone } from "@/lib/format";

export function describe(entry: ScanEntry, held: boolean) {
  if (entry.close === undefined || !entry.entry_level || !entry.exit_level) {
    return entry.reason;
  }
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
function RangeTrack({ entry, showEnds }: { entry: ScanEntry; showEnds: boolean }) {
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
          <span>Venta {money(entry.exit_level)}</span>
          <span>Compra {money(entry.entry_level)}</span>
        </span>
      )}
    </span>
  );
}

export function Watchlist({
  entries,
  heldSymbols,
  selected,
  onSelect,
  error,
}: {
  entries: ScanEntry[] | undefined;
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
          <p className="muted">Compra al pasar el borde derecho, vende al pasar el izquierdo.</p>
        </div>
      </div>
      {!entries && <p className="empty">{error || "Analizando las 9 acciones…"}</p>}
      <ul>
        {entries?.map((entry) => {
          const change =
            entry.close !== undefined && entry.previous_close
              ? entry.close / entry.previous_close - 1
              : null;
          const held = heldSymbols.has(entry.symbol);
          const signal =
            (held && entry.direction === "exit") || (!held && entry.direction === "long");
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
                <RangeTrack entry={entry} showEnds={entry.symbol === selected} />
                <span className={signal ? "watch-note signal" : "watch-note"}>
                  {describe(entry, held)}
                </span>
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}
