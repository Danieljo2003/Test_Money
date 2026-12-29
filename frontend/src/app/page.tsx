"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { BotBar } from "@/components/bot-bar";
import { AuthActions } from "@/components/auth-actions";
import { EquityChart } from "@/components/equity-chart";
import { MarketChart } from "@/components/market-chart";
import { Rules } from "@/components/rules";
import { History, Positions } from "@/components/tables";
import { TradingAccountSetup } from "@/components/trading-account-setup";
import { describe, Watchlist } from "@/components/watchlist";
import {
  usePolling,
  type Account,
  type BotStatus,
  type Position,
  type Scan,
  type Trade,
  type TradingAccountConnection,
} from "@/lib/api";
import {
  clockTime,
  money,
  percent,
  signedMoney,
  signedPercent,
  tone,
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
  const tradingAccount = usePolling<TradingAccountConnection>(
    "/api/trading-account",
    30_000,
  );

  if (tradingAccount.error) {
    return (
      <main className="shell">
        <p className="alert" role="alert">{tradingAccount.error}</p>
        <button type="button" onClick={tradingAccount.refresh}>
          Reintentar
        </button>
      </main>
    );
  }
  if (!tradingAccount.data) {
    return (
      <main className="auth-page">
        <p className="muted">Comprobando tu cuenta…</p>
      </main>
    );
  }
  if (!tradingAccount.data.connected) {
    return <TradingAccountSetup onConnected={tradingAccount.refresh} />;
  }

  return (
    <Dashboard
      accountNumber={tradingAccount.data.account_number}
    />
  );
}

function Dashboard({ accountNumber }: { accountNumber?: string | null }) {
  const [chosenSymbol, setChosenSymbol] = useState("");
  const account = usePolling<Account>("/api/account", 15_000);
  const positions = usePolling<{ positions: Position[] }>("/api/positions", 15_000);
  const bot = usePolling<BotStatus>("/api/bot/status", 5_000);
  const mode = bot.data?.mode ?? "trend";
  const scan = usePolling<Scan>(`/api/scan/5min?mode=${mode}`, 60_000);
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
  const targets = useMemo(
    () =>
      new Map(
        bot.data?.managed_positions.map((item) => [
          item.symbol,
          item.take_profit,
        ]),
      ),
    [bot.data],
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
        <div className="topbar-meta">
          <p className="muted">
            {scan.data
              ? `Señales de las ${clockTime(scan.data.generated_at)}`
              : scan.error || "Conectando con Alpaca…"}
          </p>
          {accountNumber && <small>Cuenta Paper: {accountNumber}</small>}
        </div>
        <AuthActions />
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
          <dd className="muted">Posiciones sin cerrar</dd>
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
              <p className="muted">{entry ? describe(entry, heldSymbols.has(symbol), mode) : "Velas de 5 minutos"}</p>
            </div>
          </div>
          <MarketChart
            mode={mode}
            symbol={symbol}
            averageEntry={position?.average_entry_price}
            entryLevel={entry?.entry_level}
            exitLevel={entry?.exit_level}
            dayAverage={entry?.day_average}
            stop={position ? stops.get(symbol) : undefined}
            trades={trades.data?.trades ?? NO_TRADES}
          />
        </section>
        <Watchlist
          mode={mode}
          entries={scan.data?.symbols}
          screenedCount={scan.data?.screened_count}
          universeCount={scan.data?.universe_count}
          heldSymbols={heldSymbols}
          selected={symbol}
          onSelect={setChosenSymbol}
          error={scan.error}
        />
      </div>

      <div className="grid">
        <EquityChart />
        <Positions
          mode={mode}
          positions={held ?? null}
          stops={stops}
          targets={targets}
          scan={scanBySymbol}
          armed={bot.data?.armed ?? false}
          marketOpen={scan.data?.market.is_open ?? true}
          trades={trades.data?.trades}
          onSelect={setChosenSymbol}
          onChange={() => {
            positions.refresh();
            account.refresh();
            bot.refresh();
            trades.refresh();
          }}
        />
      </div>

      <div className="grid">
        <History trades={trades.data?.trades} />
        <Rules mode={mode} protection={bot.data?.protection} />
      </div>
    </main>
  );
}
