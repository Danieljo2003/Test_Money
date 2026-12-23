"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { BotBar } from "@/components/bot-bar";
import { EquityChart } from "@/components/equity-chart";
import { MarketChart } from "@/components/market-chart";
import { History, Positions } from "@/components/tables";
import { describe, Watchlist } from "@/components/watchlist";
import {
  usePolling,
  type Account,
  type BotStatus,
  type Position,
  type Scan,
  type Trade,
} from "@/lib/api";
import {
  clockTime,
  money,
  percent,
  signedMoney,
  signedPercent,
  tone,
  withResults,
} from "@/lib/format";

const NO_TRADES: Trade[] = [];

function useOrderNotifications(order: BotStatus["last_order"] | undefined) {
  const lastSeen = useRef<string | null>(null);
  useEffect(() => {
    if (order === undefined) return;
    const current = order?.broker_order_id ? `${order.client_order_id}:${order.status}` : "";
    const isFirst = lastSeen.current === null;
    if (lastSeen.current === current) return;
    lastSeen.current = current;
    if (isFirst || !order || !current) return;
    if (!("Notification" in window) || Notification.permission !== "granted") return;
    new Notification(order.side === "buy" ? "Compra Paper" : "Venta Paper", {
      body: `${order.symbol} × ${order.quantity} · ${order.status}`,
    });
  }, [order]);
}

export default function Home() {
  const [chosenSymbol, setChosenSymbol] = useState("");
  const account = usePolling<Account>("/api/account", 15_000);
  const positions = usePolling<{ positions: Position[] }>("/api/positions", 15_000);
  const bot = usePolling<BotStatus>("/api/bot/status", 5_000);
  const scan = usePolling<Scan>("/api/scan/5min", 60_000);
  const trades = usePolling<{ trades: Trade[] }>("/api/trades?days=90", 60_000);
  useOrderNotifications(bot.data?.last_order);

  const held = positions.data?.positions;
  const heldSymbols = useMemo(
    () => new Set(held?.map((position) => position.symbol)),
    [held],
  );
  const scanBySymbol = useMemo(
    () => new Map(scan.data?.symbols.map((entry) => [entry.symbol, entry])),
    [scan.data],
  );
  const stops = useMemo(
    () =>
      new Map(
        bot.data?.managed_positions.map((item) => [item.symbol, item.stop_loss]),
      ),
    [bot.data],
  );
  const results = useMemo(
    () => (trades.data ? withResults(trades.data.trades) : undefined),
    [trades.data],
  );

  const symbol =
    chosenSymbol || held?.find((item) => scanBySymbol.has(item.symbol))?.symbol || "SPY";
  const entry = scanBySymbol.get(symbol);
  const position = held?.find((item) => item.symbol === symbol);
  const equity = account.data?.equity;
  const dayChange = account.data ? account.data.equity - account.data.last_equity : null;
  const openResult = held?.reduce((sum, item) => sum + item.unrealized_pl, 0);
  const invested = held?.reduce((sum, item) => sum + Math.abs(item.market_value), 0);
  const maxPositions = bot.data?.max_open_positions ?? 5;
  const problems = [...new Set([account.error, positions.error, trades.error].filter(Boolean))];

  return (
    <main className="shell">
      <header className="topbar">
        <h1>
          Test Money <span>Paper</span>
        </h1>
        <p className="muted">
          {scan.data
            ? `Señales de las ${clockTime(scan.data.generated_at)}`
            : scan.error || "Conectando con Alpaca…"}
        </p>
      </header>

      {problems.map((problem) => (
        <p className="alert" role="alert" key={problem}>
          {problem}
        </p>
      ))}

      <BotBar status={bot.data} error={bot.error} scan={scan.data} onChange={bot.refresh} />

      <dl className="figures">
        <div className="hero-figure">
          <dt>Valor de la cuenta</dt>
          <dd>{equity === undefined ? "—" : money(equity)}</dd>
          <dd className={dayChange === null ? "muted" : tone(dayChange)}>
            {dayChange === null || !account.data
              ? "Hoy —"
              : `${signedMoney(dayChange)} (${signedPercent(dayChange / account.data.last_equity)}) hoy`}
          </dd>
        </div>
        <div>
          <dt>Ganancia abierta</dt>
          <dd className={openResult === undefined ? "" : tone(openResult)}>
            {openResult === undefined ? "—" : signedMoney(openResult)}
          </dd>
          <dd className="muted">Posiciones sin vender</dd>
        </div>
        <div>
          <dt>Invertido</dt>
          <dd>{invested === undefined ? "—" : money(invested)}</dd>
          <dd className="muted">
            {invested === undefined || !equity ? "—" : `${percent(invested / equity)} de la cuenta`}
          </dd>
        </div>
        <div>
          <dt>Posiciones</dt>
          <dd>{held ? `${held.length} de ${maxPositions}` : "—"}</dd>
          <dd className="slots" aria-hidden="true">
            {Array.from({ length: maxPositions }, (_, index) => (
              <span key={index} className={index < (held?.length ?? 0) ? "used" : ""} />
            ))}
          </dd>
        </div>
      </dl>

      <div className="grid market-grid">
        <section className="panel">
          <div className="panel-head">
            <div>
              <h2 className="symbol">
                {symbol} <span>{entry?.close === undefined ? "" : money(entry.close)}</span>
              </h2>
              <p className="muted">{entry ? describe(entry, heldSymbols.has(symbol)) : "Velas de 5 minutos"}</p>
            </div>
          </div>
          <MarketChart
            symbol={symbol}
            averageEntry={position?.average_entry_price}
            entryLevel={entry?.entry_level}
            exitLevel={entry?.exit_level}
            stop={position ? stops.get(symbol) : undefined}
            trades={trades.data?.trades ?? NO_TRADES}
          />
        </section>
        <Watchlist
          entries={scan.data?.symbols}
          heldSymbols={heldSymbols}
          selected={symbol}
          onSelect={setChosenSymbol}
          error={scan.error}
        />
      </div>

      <div className="grid">
        <EquityChart />
        <Positions
          positions={held ?? null}
          stops={stops}
          scan={scanBySymbol}
          onSelect={setChosenSymbol}
        />
      </div>

      <div className="grid">
        <History trades={results} />
        <section className="panel rules">
          <div className="panel-head">
            <h2>Cómo opera</h2>
          </div>
          <ul>
            <li>
              <strong>Compra</strong> cuando una vela de 5 minutos cierra sobre el máximo de 20
              sesiones y el precio está sobre su promedio de 50 días.
            </li>
            <li>
              <strong>Vende</strong> cuando una vela cierra bajo el mínimo de 10 sesiones o toca el
              stop, que queda guardado en Alpaca.
            </li>
            <li>
              <strong>Deja de comprar</strong> si pierde 3% en el día, 6% en la semana o 25% desde
              su punto más alto.
            </li>
          </ul>
          <h3>Simulación de 2024 a 2026</h3>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  <th />
                  <th className="right">Al año</th>
                  <th className="right">Peor caída</th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td>Esta estrategia</td>
                  <td className="right">14.4%</td>
                  <td className="right">22.3%</td>
                </tr>
                <tr>
                  <td>Comprar SPY y esperar</td>
                  <td className="right">16.9%</td>
                  <td className="right">18.7%</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p className="muted">
            Cerca de 37 compras al año, con costos incluidos. Son datos pasados y no aseguran
            ganancias.
          </p>
        </section>
      </div>
    </main>
  );
}
