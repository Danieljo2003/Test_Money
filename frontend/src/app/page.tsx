"use client";

import {
  useCallback,
  useEffect,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { MarketChart } from "@/components/market-chart";
import { MultiAssetPanel } from "@/components/multiasset-panel";

const apiBase =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

type Account = {
  status: string;
  currency: string;
  cash: number;
  equity: number;
  buying_power: number;
  trading_mode: string;
  trading_endpoint: string;
};

type Asset = { symbol: string; name: string; tradable: boolean };
type Position = {
  symbol: string;
  quantity: number;
  side: string;
  average_entry_price: number;
  market_value: number;
  unrealized_pl: number;
  unrealized_pl_percent: number;
};
type Signal = { direction: string; reason: string; feed: string };
type NewsArticle = {
  headline: string;
  source: string;
  published_at: string;
  analysis: { sentiment_label: string; impact: string; sentiment: number };
};
type Backtest = {
  out_of_sample: {
    total_return: number;
    trade_count: number;
    win_rate: number | null;
    max_drawdown: number;
    profit_factor: number | null;
  };
};
type CryptoScanEntry = {
  symbol: string;
  timeframe: string;
  feed?: string;
  direction: string;
  reason: string;
  bar_count?: number;
  last_bar_at?: string;
  last_close?: number;
  passed_conditions?: string[];
  failed_conditions: string[];
};
type CryptoScan = { symbols: CryptoScanEntry[] };
type CryptoBacktest = {
  symbol: string;
  timeframe: string;
  taker_fee_bps_per_fill?: number;
  slippage_bps_per_fill?: number;
  out_of_sample: {
    total_return: number;
    trade_count: number;
    win_rate: number | null;
    max_drawdown: number;
    profit_factor: number | null;
  };
  warning: string;
};
type ModelReport = {
  latest_calibrated_probability: number;
  out_of_sample_metrics: { roc_auc: number; brier_score: number; sample_count: number };
  warning: string;
};
type BotStatus = {
  armed: boolean;
  status: string;
  emergency_stop: boolean;
  aggression_level: number;
  risk_per_trade: number;
  poll_interval_seconds: number;
  symbols: string[];
  crypto_symbols: string[];
  crypto_trading_enabled: boolean;
  equity_entries_enabled: boolean;
  managed_positions: {
    symbol: string;
    direction: string;
    entry_price: number | null;
    stop_loss: number | null;
    take_profit: number | null;
    management: string;
  }[];
  last_cycle: string | null;
  last_decision: string;
  last_error: string | null;
  last_order: {
    client_order_id: string;
    broker_order_id: string | null;
    symbol: string;
    side: string;
    quantity: number;
    status: string;
    submitted_at: string | null;
  } | null;
};

const numberFormat = new Intl.NumberFormat("es-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 2,
});
const percentFormat = new Intl.NumberFormat("es-US", {
  style: "percent",
  maximumFractionDigits: 2,
});

async function getJson<T>(path: string): Promise<T> {
  const response = await fetch(`${apiBase}${path}`, { cache: "no-store" });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as
      | { detail?: string }
      | null;
    throw new Error(body?.detail ?? `Error HTTP ${response.status}`);
  }
  return (await response.json()) as T;
}

function money(value: number | undefined) {
  return numberFormat.format(value ?? 0);
}

function subscribeToHydration() {
  return () => {};
}

function getClientHydrationSnapshot() {
  return true;
}

function getServerHydrationSnapshot() {
  return false;
}

export default function Home() {
  const [account, setAccount] = useState<Account | null>(null);
  const [assets, setAssets] = useState<Asset[]>([]);
  const [positions, setPositions] = useState<Position[]>([]);
  const [signal, setSignal] = useState<Signal | null>(null);
  const [symbol, setSymbol] = useState("SPY");
  const [updatedAt, setUpdatedAt] = useState<Date | null>(null);
  const [error, setError] = useState("");
  const [news, setNews] = useState<NewsArticle[]>([]);
  const [backtest, setBacktest] = useState<Backtest | null>(null);
  const [cryptoScan, setCryptoScan] = useState<CryptoScanEntry[]>([]);
  const [cryptoScanError, setCryptoScanError] = useState("");
  const [cryptoBacktest, setCryptoBacktest] = useState<CryptoBacktest | null>(null);
  const [cryptoBacktestError, setCryptoBacktestError] = useState("");
  const [model, setModel] = useState<ModelReport | null>(null);
  const [busy, setBusy] = useState("");
  const [botStatus, setBotStatus] = useState<BotStatus | null>(null);
  const [botError, setBotError] = useState("");
  const [notificationHint, setNotificationHint] = useState("");
  const hasInitialBotStatus = useRef(false);
  const notifiedOrderState = useRef("");
  const isHydrated = useSyncExternalStore(
    subscribeToHydration,
    getClientHydrationSnapshot,
    getServerHydrationSnapshot,
  );
  const displayedBotStatus = isHydrated ? botStatus : null;

  const refresh = useCallback(async () => {
    try {
      const [accountData, assetData, positionData, signalData] = await Promise.all([
        getJson<Account>("/api/account"),
        getJson<{ assets: Asset[] }>("/api/assets"),
        getJson<{ positions: Position[] }>("/api/positions"),
        getJson<Signal>(`/api/strategies/trend-momentum/${symbol}?days=365`),
      ]);
      setAccount(accountData);
      setAssets(assetData.assets);
      setPositions(positionData.positions);
      setSignal(signalData);
      setUpdatedAt(new Date());
      setError("");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudo actualizar");
    }
  }, [symbol]);

  const refreshCryptoScan = useCallback(async () => {
    try {
      const payload = await getJson<CryptoScan>("/api/crypto/scan");
      setCryptoScan(payload.symbols);
      setCryptoScanError("");
    } catch (caught) {
      setCryptoScanError(
        caught instanceof Error ? caught.message : "Escáner cripto no disponible",
      );
    }
  }, []);

  useEffect(() => {
    const initialTimeout = window.setTimeout(() => void refresh(), 0);
    const intervalId = window.setInterval(() => void refresh(), 30_000);
    return () => {
      window.clearTimeout(initialTimeout);
      window.clearInterval(intervalId);
    };
  }, [refresh]);

  const refreshBotStatus = useCallback(async () => {
    try {
      const nextStatus = await getJson<BotStatus>("/api/bot/status");
      const order = nextStatus.last_order;
      const orderState =
        order?.broker_order_id
          ? `${order.client_order_id}:${order.status}`
          : "";
      if (!hasInitialBotStatus.current) {
        notifiedOrderState.current = orderState;
        hasInitialBotStatus.current = true;
      } else if (
        order?.broker_order_id &&
        orderState &&
        orderState !== notifiedOrderState.current
      ) {
        notifiedOrderState.current = orderState;
        if ("Notification" in window && Notification.permission === "granted") {
          const label =
            order.status === "filled"
              ? "Operación Paper ejecutada"
              : order.status === "rejected"
                ? "Alpaca rechazó la orden Paper"
                : "Estado de orden Paper actualizado";
          new Notification(label, {
            body: `${order.symbol} · ${order.side.toUpperCase()} · ${order.quantity} · ${order.status}`,
          });
        }
      }
      setBotStatus(nextStatus);
      setBotError("");
    } catch (caught) {
      setBotError(caught instanceof Error ? caught.message : "Bot no disponible");
    }
  }, []);

  useEffect(() => {
    const initialTimeout = window.setTimeout(() => void refreshBotStatus(), 0);
    const intervalId = window.setInterval(() => void refreshBotStatus(), 5000);
    return () => {
      window.clearTimeout(initialTimeout);
      window.clearInterval(intervalId);
    };
  }, [refreshBotStatus]);

  useEffect(() => {
    const initialTimeout = window.setTimeout(() => void refreshCryptoScan(), 0);
    const intervalId = window.setInterval(() => void refreshCryptoScan(), 300_000);
    return () => {
      window.clearTimeout(initialTimeout);
      window.clearInterval(intervalId);
    };
  }, [refreshCryptoScan]);

  async function runBotAction(
    action: "start" | "pause" | "emergency-stop" | "reset-emergency-stop",
    body?: Record<string, string | number>,
  ) {
    setBusy("bot");
    try {
      const response = await fetch(`${apiBase}/api/bot/${action}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as
          | { detail?: string }
          | null;
        throw new Error(body?.detail ?? `Error HTTP ${response.status}`);
      }
      setBotStatus((await response.json()) as BotStatus);
      setBotError("");
    } catch (caught) {
      setBotError(caught instanceof Error ? caught.message : "Acción no disponible");
      void refreshBotStatus();
    } finally {
      setBusy("");
    }
  }

  async function changeAggressionLevel(aggressionLevel: number) {
    setBusy("bot");
    try {
      const response = await fetch(`${apiBase}/api/bot/aggression`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ aggression_level: aggressionLevel }),
      });
      if (!response.ok) {
        const body = (await response.json().catch(() => null)) as
          | { detail?: string }
          | null;
        throw new Error(body?.detail ?? `Error HTTP ${response.status}`);
      }
      setBotStatus((await response.json()) as BotStatus);
      setBotError("");
    } catch (caught) {
      setBotError(caught instanceof Error ? caught.message : "No se pudo guardar el nivel");
      void refreshBotStatus();
    } finally {
      setBusy("");
    }
  }

  async function startPaperBot() {
    if (
      window.confirm(
        "¿Armar el bot de operaciones? Solo enviará órdenes Paper en los símbolos permitidos, con controles de riesgo y stop/objetivo. No hay garantía de ganancias.",
      )
    ) {
      if (!("Notification" in window)) {
        setNotificationHint("Este navegador no admite notificaciones; revisa el estado en el panel.");
      } else if (Notification.permission === "default") {
        const permission = await Notification.requestPermission();
        setNotificationHint(
          permission === "granted"
            ? "Notificaciones del navegador activadas."
            : "Sin permiso: las órdenes seguirán visibles en el panel.",
        );
      } else {
        setNotificationHint(
          Notification.permission === "granted"
            ? "Notificaciones del navegador activadas."
            : "Sin permiso: las órdenes seguirán visibles en el panel.",
        );
      }
      void runBotAction("start", { confirmation: "START_PAPER" });
    }
  }

  function stopPaperBot() {
    if (
      window.confirm(
        "¿Activar el PARO DE EMERGENCIA? Bloqueará nuevas órdenes y requerirá restablecimiento manual. Las órdenes/protecciones ya enviadas no se cancelarán.",
      )
    ) {
      void runBotAction("emergency-stop");
    }
  }

  async function loadNews() {
    setBusy("news");
    try {
      const payload = await getJson<{ articles: NewsArticle[] }>(
        `/api/news/${symbol}?days=7`,
      );
      setNews(payload.articles);
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "No se pudieron cargar noticias");
    } finally {
      setBusy("");
    }
  }

  async function runBacktest() {
    setBusy("backtest");
    try {
      setBacktest(
        await getJson<Backtest>(
          `/api/backtests/trend-momentum/${symbol}?days=1200`,
        ),
      );
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Backtest no disponible");
    } finally {
      setBusy("");
    }
  }

  async function runCryptoBacktest(selectedSymbol: string) {
    setBusy("crypto-backtest");
    setCryptoBacktestError("");
    try {
      const query = new URLSearchParams({
        symbol: selectedSymbol,
        risk_per_trade: String(botStatus?.risk_per_trade ?? 0.0025),
      });
      setCryptoBacktest(
        await getJson<CryptoBacktest>(`/api/crypto/backtest?${query.toString()}`),
      );
    } catch (caught) {
      setCryptoBacktestError(
        caught instanceof Error ? caught.message : "Backtest cripto no disponible",
      );
    } finally {
      setBusy("");
    }
  }

  async function evaluateModel() {
    setBusy("model");
    try {
      setModel(
        await getJson<ModelReport>(`/api/ml/train/${symbol}?days=1200`),
      );
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "ML no disponible");
    } finally {
      setBusy("");
    }
  }

  return (
    <main className="dashboard-shell">
      <aside className="sidebar">
        <div className="brand">
          <strong>Alpha Desk</strong>
          <span>Operaciones simuladas</span>
        </div>
        <nav className="side-nav" aria-label="Secciones">
          <a className="nav-item" href="#dinero">Mi dinero</a>
          <a className="nav-item" href="#multiactivo">Motor multiactivo</a>
          <a className="nav-item" href="#decisiones">Decisiones</a>
          <a className="nav-item" href="#cartera">Cartera</a>
          <a className="nav-item" href="#overview">Cuenta Alpaca</a>
          <a className="nav-item" href="#market">Mercado</a>
          <a className="nav-item" href="#crypto">Cripto</a>
          <a className="nav-item" href="#positions">Posiciones</a>
          <a className="nav-item" href="#research">Investigación</a>
        </nav>
        <div className="sidebar-bottom">
          Alpaca Paper
          <strong>{account ? `Conectada (${account.status})` : "Sin conexión"}</strong>
        </div>
      </aside>

      <section className="workspace">
        <header className="topbar">
          <div>
            <h1>Panel de control</h1>
            <p>Todo se ejecuta en simulación, sin dinero real.</p>
          </div>
          <button className="secondary-button" onClick={() => void refresh()}>Actualizar</button>
        </header>

        {error && <div className="error-banner" role="alert">{error}</div>}

        <div className="content">
          <MultiAssetPanel />

          <div className="section-title">
            <h2>Cuenta y bot de Alpaca</h2>
            <p>El bot anterior sigue disponible. No puede operar al mismo tiempo que el motor multiactivo.</p>
          </div>
          <section className="summary-grid" id="overview">
            <article className="metric-card">
              <div className="metric-label">Patrimonio</div>
              <strong>{account ? money(account.equity) : "Cargando…"}</strong>
              <small>Capital total · {account?.currency ?? "USD"}</small>
            </article>
            <article className="metric-card">
              <div className="metric-label">Efectivo disponible</div>
              <strong>{account ? money(account.cash) : "Cargando…"}</strong>
              <small>En la cuenta Paper</small>
            </article>
            <article className="metric-card">
              <div className="metric-label">Poder de compra</div>
              <strong>{account ? money(account.buying_power) : "Cargando…"}</strong>
              <small>Informado por Alpaca</small>
            </article>
            <article className="metric-card status-card">
              <div className="metric-label">Conexión</div>
              <strong>{account ? "Conectado" : "Verificando"}</strong>
              <small>{updatedAt ? `Actualizado ${updatedAt.toLocaleTimeString("es")}` : "Estado Paper"}</small>
            </article>
          </section>

          <section className="panel bot-control-panel" aria-labelledby="bot-control-title">
            <div className="panel-heading">
              <div>
                <div className="eyebrow">Solo opera en Alpaca Paper</div>
                <h2 id="bot-control-title">Control del bot</h2>
              </div>
              <span className={`bot-state ${displayedBotStatus?.armed ? "bot-running" : ""}`}>
                {displayedBotStatus?.armed ? "En marcha" : displayedBotStatus?.emergency_stop ? "Bloqueado" : "En pausa"}
              </span>
            </div>
            <p className="bot-decision">
              {displayedBotStatus?.last_decision ?? botError ?? "Verificando base de datos y cuenta Paper…"}
            </p>
            {displayedBotStatus?.last_error && (
              <p className="bot-error" role="alert">{displayedBotStatus.last_error}</p>
            )}
            <div className="bot-meta">
              <span>
                Acciones: {displayedBotStatus
                  ? displayedBotStatus.equity_entries_enabled
                    ? displayedBotStatus.symbols.join(", ")
                    : "entradas desactivadas"
                  : "—"}
              </span>
              <span>
                Cripto Paper: {displayedBotStatus?.crypto_symbols.join(", ") || "no disponible"}
              </span>
              <span>
                Tope por operación: {percentFormat.format(displayedBotStatus?.risk_per_trade ?? 0.0025)}
              </span>
              <span>
                Último ciclo: {displayedBotStatus?.last_cycle
                  ? new Date(displayedBotStatus.last_cycle).toLocaleTimeString("es")
                  : "—"}
              </span>
              <span>Revisión cada 5 min · al iniciar siempre queda pausado</span>
            </div>
            <label className="aggression-control">
              <span>Nivel de riesgo máximo (no cambia señales ni obliga a operar)</span>
              <select
                aria-label="Nivel de agresividad"
                value={displayedBotStatus?.aggression_level ?? 5}
                disabled={busy !== "" || displayedBotStatus?.armed || !displayedBotStatus}
                onChange={(event) =>
                  void changeAggressionLevel(Number(event.target.value))
                }
              >
                <option value={1}>1 · Muy conservador — 0.05%</option>
                <option value={2}>2 · Conservador — 0.10%</option>
                <option value={3}>3 · Moderado — 0.15%</option>
                <option value={4}>4 · Activo — 0.20%</option>
                <option value={5}>5 · Agresivo — 0.25%</option>
                <option value={6}>6 · Máximo Paper — 1.00% (límite diario)</option>
              </select>
            </label>
            <small className="disclaimer">
              El nivel 6 permite planificar hasta $1.000 de riesgo por operación sobre $100.000;
              equivale al límite diario total. Gaps o deslizamiento pueden causar pérdidas mayores.
              No fuerza compras: espera una señal válida.
            </small>
            <div className="bot-actions">
              <button
                className="secondary-button"
                disabled={busy !== "" || displayedBotStatus?.armed || displayedBotStatus?.emergency_stop || !displayedBotStatus}
                onClick={startPaperBot}
              >
                {busy === "bot" ? "Procesando…" : "Iniciar Paper"}
              </button>
              <button
                className="secondary-button"
                disabled={busy !== "" || !displayedBotStatus?.armed}
                onClick={() => void runBotAction("pause")}
              >
                Pausar
              </button>
              <button
                className="secondary-button emergency-button"
                disabled={busy !== "" || Boolean(displayedBotStatus?.emergency_stop)}
                onClick={stopPaperBot}
              >
                Paro de emergencia
              </button>
              {displayedBotStatus?.emergency_stop && (
                <button
                  className="secondary-button"
                  disabled={busy !== ""}
                  onClick={() => {
                    if (
                      window.confirm(
                        "¿Restablecer el paro de emergencia? El bot continuará pausado.",
                      )
                    ) {
                      void runBotAction(
                        "reset-emergency-stop",
                        { confirmation: "RESET_EMERGENCY_STOP" },
                      );
                    }
                  }}
                >
                  Restablecer paro (sigue pausado)
                </button>
              )}
            </div>
            {displayedBotStatus?.last_order && (
              <div className="bot-order" role="status">
                <strong>Última orden Paper:</strong>{" "}
                {displayedBotStatus.last_order.side === "buy" ? "COMPRA" : "VENTA"}{" "}
                {displayedBotStatus.last_order.symbol} × {displayedBotStatus.last_order.quantity} ·{" "}
                {displayedBotStatus.last_order.status === "filled"
                  ? "EJECUTADA"
                  : displayedBotStatus.last_order.status === "new"
                    ? "ACEPTADA, pendiente de ejecución"
                    : displayedBotStatus.last_order.status.toUpperCase()}
              </div>
            )}
            {(displayedBotStatus?.managed_positions ?? []).length > 0 && (
              <div className="bot-order" role="status">
                <strong>Posiciones con salidas gestionadas por el bot:</strong>{" "}
                {displayedBotStatus?.managed_positions.map((position) => (
                  <span key={position.symbol}>
                    {position.symbol} · entrada {position.entry_price ? money(position.entry_price) : "—"} ·
                    stop {position.stop_loss ? money(position.stop_loss) : "—"} ·
                    objetivo {position.take_profit ? money(position.take_profit) : "—"}
                  </span>
                ))}
                <small>El stop cripto queda en Alpaca; las demás salidas necesitan el backend encendido.</small>
              </div>
            )}
            {notificationHint && (
              <small className="disclaimer">{notificationHint}</small>
            )}
            <details className="disclaimer">
              <summary>Alcance y límites del bot</summary>
              <p>
              El bot solo usa señales técnicas y noticias recientes de Alpaca News como filtro.
              No consulta todas las fuentes ni predice rentabilidad. Riesgo máximo, pérdidas
              diarias/semanales y límites de posiciones no cambian con el nivel. Los avisos del
              navegador requieren permiso y que esta página permanezca abierta. La aplicación
              ejecuta órdenes Paper en acciones/ETF de EE. UU. y BTC/USD, ETH/USD, SOL/USD.
              Cripto solo usa análisis técnico, sin noticias ni cortos. Su stop queda como orden
              stop-limit en Alpaca, que puede no ejecutarse en una caída brusca. Si el backend se
              detiene, no se revisa la salida por cambio de tendencia.
              No integra opciones ni futuros.
              </p>
            </details>
          </section>

          <section className="main-grid">
            <article className="panel chart-panel" id="market">
              <div className="panel-heading">
                <div>
                  <div className="eyebrow">Velas diarias</div>
                  <h2>{symbol} <span className="feed-badge">IEX</span></h2>
                </div>
                <select
                  aria-label="Activo"
                  value={symbol}
                  onChange={(event) => setSymbol(event.target.value)}
                >
                  {(assets.length ? assets : [{ symbol: "SPY", name: "SPDR S&P 500", tradable: true }]).map(
                    (asset) => <option key={asset.symbol} value={asset.symbol}>{asset.symbol}</option>,
                  )}
                </select>
              </div>
              <MarketChart symbol={symbol} />
            </article>

            <article className="panel signal-panel">
              <div className="eyebrow">Tendencia y momento</div>
              <h2>Señal técnica</h2>
              <div className={`signal-state ${signal?.direction === "none" ? "neutral" : ""}`}>
                <span>{signal?.direction === "none" ? "—" : signal?.direction.toUpperCase() ?? "…"}</span>
                <small>Señal indicativa; la ejecución solo ocurre con el bot armado</small>
              </div>
              <p>{signal?.reason ?? "Consultando precio e indicadores…"}</p>
              <div className="signal-foot">
                <span>Feed de mercado</span><strong>{signal?.feed?.toUpperCase() ?? "IEX"}</strong>
              </div>
              <div className="signal-warning">Las señales son experimentales y no constituyen asesoría financiera.</div>
            </article>
          </section>

          <section className="panel crypto-panel" id="crypto">
            <div className="panel-heading">
              <div>
                <div className="eyebrow">Tendencia en velas de 4 horas</div>
                <h2>Mercado cripto Paper</h2>
              </div>
              <button
                className="secondary-button"
                disabled={busy !== ""}
                onClick={() => void refreshCryptoScan()}
              >
                Actualizar escáner
              </button>
            </div>
            <p className="crypto-disclaimer">
              BTC/USD, ETH/USD y SOL/USD · tendencia en velas de 4 horas cerradas · solo largos.
              Con el bot armado puede enviar órdenes Paper; el stop queda en Alpaca y
              la salida por cambio de tendencia requiere que el backend siga activo. Sin filtro de noticias. El backtest es histórico,
              no una recomendación.
            </p>
            {cryptoScanError && <p className="bot-error" role="alert">{cryptoScanError}</p>}
            {cryptoScan.length === 0 ? (
              <div className="empty-state compact">Consultando datos cripto de Alpaca…</div>
            ) : (
              <div className="crypto-grid">
                {cryptoScan.map((entry) => (
                  <article className="crypto-card" key={entry.symbol}>
                    <div className="crypto-card-heading">
                      <div>
                        <strong>{entry.symbol}</strong>
                        <small>{entry.bar_count ?? 0} velas · {entry.timeframe}</small>
                      </div>
                      <span className={`crypto-direction ${entry.direction}`}>
                        {entry.direction === "none"
                          ? "Sin señal"
                          : entry.direction === "exit"
                            ? "Bajista"
                            : entry.direction.toUpperCase()}
                      </span>
                    </div>
                    <div className="crypto-price">
                      {entry.last_close ? money(entry.last_close) : "Precio no disponible"}
                    </div>
                    <p>{entry.reason}</p>
                    <small className="crypto-timestamp">
                      Vela: {entry.last_bar_at
                        ? new Date(entry.last_bar_at).toLocaleString("es")
                        : "—"}
                    </small>
                    <button
                      className="secondary-button"
                      disabled={busy !== ""}
                      onClick={() => void runCryptoBacktest(entry.symbol)}
                    >
                      {busy === "crypto-backtest" ? "Calculando…" : `Backtest ${entry.symbol}`}
                    </button>
                    {cryptoBacktest?.symbol === entry.symbol && (
                      <div className="crypto-backtest-result">
                        <strong>Fuera de muestra</strong>
                        <span>Retorno: {percentFormat.format(cryptoBacktest.out_of_sample.total_return)}</span>
                        <span>Operaciones simuladas: {cryptoBacktest.out_of_sample.trade_count}</span>
                        <span>Drawdown máx.: {percentFormat.format(cryptoBacktest.out_of_sample.max_drawdown)}</span>
                        <small>
                          Fee taker {cryptoBacktest.taker_fee_bps_per_fill ?? 25} bps/fill ·
                          slippage {cryptoBacktest.slippage_bps_per_fill ?? 10} bps/fill
                        </small>
                      </div>
                    )}
                  </article>
                ))}
              </div>
            )}
            {cryptoBacktestError && <p className="bot-error" role="alert">{cryptoBacktestError}</p>}
            <small className="disclaimer">
              La simulación solo contempla posiciones long; ignora señales short y modela comisiones
              taker y deslizamiento estimados. El historial no predice resultados futuros.
            </small>
          </section>

          <section className="panel positions-panel" id="positions">
            <div className="panel-heading">
              <div><div className="eyebrow">Cuenta Alpaca Paper</div><h2>Posiciones abiertas</h2></div>
              <span className="count-badge">{positions.length} posiciones</span>
            </div>
            {positions.length === 0 ? (
              <div className="empty-state">No hay posiciones abiertas en la cuenta demo.</div>
            ) : (
              <div className="table-scroll">
                <table>
                  <thead><tr><th>Activo</th><th>Dirección</th><th>Cantidad</th><th>Entrada promedio</th><th>Valor</th><th>Resultado no realizado</th></tr></thead>
                  <tbody>{positions.map((position) => (
                    <tr key={position.symbol}>
                      <td><strong>{position.symbol}</strong></td>
                      <td>{position.side}</td>
                      <td>{position.quantity}</td>
                      <td>{money(position.average_entry_price)}</td>
                      <td>{money(position.market_value)}</td>
                      <td className={position.unrealized_pl >= 0 ? "positive" : "negative"}>
                        {money(position.unrealized_pl)} ({percentFormat.format(position.unrealized_pl_percent / 100)})
                      </td>
                    </tr>
                  ))}</tbody>
                </table>
              </div>
            )}
          </section>

          <section className="research-grid" id="research">
            <article className="panel research-panel">
              <div className="panel-heading">
                <div><div className="eyebrow">Alpaca News</div><h2>Noticias y sentimiento</h2></div>
                <button className="secondary-button" disabled={busy !== ""} onClick={() => void loadNews()}>
                  {busy === "news" ? "Cargando…" : "Consultar"}
                </button>
              </div>
              {news.length === 0 ? <div className="empty-state compact">Pulsa consultar para cargar noticias recientes.</div> :
                <div className="news-list">{news.slice(0, 4).map((article, index) => (
                  <div className="news-item" key={`${article.headline}-${index}`}>
                    <div className="news-meta">{article.source} · {article.analysis.sentiment_label} · Impacto {article.analysis.impact}</div>
                    <strong>{article.headline}</strong>
                    <small>{new Date(article.published_at).toLocaleString("es")}</small>
                  </div>
                ))}</div>}
              <small className="disclaimer">Sentimiento de referencia por palabras clave, no un modelo de lenguaje.</small>
            </article>

            <article className="panel research-panel">
              <div className="panel-heading">
                <div><div className="eyebrow">Evaluación histórica</div><h2>Backtest fuera de muestra</h2></div>
                <button className="secondary-button" disabled={busy !== ""} onClick={() => void runBacktest()}>
                  {busy === "backtest" ? "Ejecutando…" : "Ejecutar"}
                </button>
              </div>
              {backtest ? (
                <div className="research-result">
                  <div><span>Retorno OOS</span><strong className={backtest.out_of_sample.total_return >= 0 ? "positive" : "negative"}>{percentFormat.format(backtest.out_of_sample.total_return)}</strong></div>
                  <div><span>Operaciones</span><strong>{backtest.out_of_sample.trade_count}</strong></div>
                  <div><span>Máx. drawdown</span><strong className="negative">{percentFormat.format(backtest.out_of_sample.max_drawdown)}</strong></div>
                  <small>Historial no predice resultados futuros.</small>
                </div>
              ) : <div className="empty-state compact">El informe se calcula con datos IEX y costos configurables.</div>}
            </article>

            <article className="panel research-panel model-panel">
              <div className="panel-heading">
                <div><div className="eyebrow">Experimental</div><h2>Modelo calibrado</h2></div>
                <button className="secondary-button" disabled={busy !== ""} onClick={() => void evaluateModel()}>
                  {busy === "model" ? "Evaluando…" : "Evaluar"}
                </button>
              </div>
              {model ? (
                <div className="research-result">
                  <div><span>Probabilidad experimental</span><strong>{percentFormat.format(model.latest_calibrated_probability)}</strong></div>
                  <div><span>AUC fuera de muestra</span><strong>{model.out_of_sample_metrics.roc_auc.toFixed(3)}</strong></div>
                  <div><span>Brier score</span><strong>{model.out_of_sample_metrics.brier_score.toFixed(3)}</strong></div>
                  <small>{model.warning}</small>
                </div>
              ) : <div className="empty-state compact">Entrenamiento temporal bajo demanda; no opera automáticamente.</div>}
            </article>
          </section>

          <footer className="footer-note">
            <span>Conectado a {account?.trading_endpoint ?? "Alpaca Paper"}</span>
            <strong>{displayedBotStatus?.armed ? "Bot de Alpaca en marcha" : "Bot de Alpaca en pausa"}</strong>
          </footer>
        </div>
      </section>
    </main>
  );
}
