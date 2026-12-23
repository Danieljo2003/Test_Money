# AI Trading Bot

Sistema modular de trading algorítmico en construcción. La ejecución opera únicamente contra Alpaca Paper y permanece pausada hasta que se arme manualmente desde el dashboard; el backtester trabaja exclusivamente sobre datos históricos.

## Requisitos

- Windows 11
- Python 3.11 o superior
- Git
- Cuenta Alpaca Paper Only

## Inicio rápido

```powershell
cd "C:\Users\analista.app6\Desktop\TEST MONEY"
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r backend\requirements.txt
Copy-Item backend\.env.example backend\.env
```

Edita `backend\.env` y coloca únicamente credenciales de Alpaca Paper Trading.

```powershell
cd backend
python -m pytest -q
python scripts\check_paper_connection.py
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Abre `http://127.0.0.1:8000/health` y `http://127.0.0.1:8000/docs`.

## Dashboard local

En otra terminal de PowerShell:

```powershell
cd "C:\Users\analista.app6\Desktop\TEST MONEY\frontend"
npm install
npm run dev
```

Abre `http://localhost:3000`. El dashboard muestra cuenta Paper, posiciones, velas IEX, señal, noticias, backtest, evaluación ML y controles de operación Paper. `frontend\.env.example` define la URL local del backend si necesitas cambiarla.

Endpoints de solo lectura:

- `GET /api/account`: saldo, equity y buying power de Paper.
- `GET /api/assets`: activos iniciales habilitados en la cuenta.
- `GET /api/positions`: posiciones abiertas.
- `GET /api/market-data/SPY/bars?timeframe=1Day&days=30`: barras históricas; la fuente inicial está fijada a IEX.
- `GET /api/market-data/SPY/analysis?timeframe=1Day&days=365`: indicadores técnicos y suficiencia de datos; los valores no disponibles por poco historial se devuelven como `null`.
- `GET /api/strategies/trend-momentum/SPY?timeframe=1Day&days=365`: señal explicable de tendencia/momentum; no envía órdenes.
- `GET /api/backtests/trend-momentum/SPY?days=3650&train_fraction=0.7`: backtest cronológico con periodo fuera de muestra, comisión y slippage configurables. Requiere suficientes barras; no envía órdenes.
- `GET /api/crypto/assets`: pares cripto seleccionados y negociables en la cuenta Paper; solo catálogo.
- `GET /api/crypto/scan`: señales técnicas de BTC/USD, ETH/USD y SOL/USD con velas de 4 horas completas; este endpoint no envía órdenes.
- `GET /api/crypto/backtest?symbol=BTC%2FUSD&days=730`: walk-forward long-only en velas de 4 horas, tamaños fraccionarios, fees taker y slippage estimados; no envía órdenes ni persiste operaciones.
- `GET /api/news/SPY?days=7`: noticias de Alpaca con análisis de sentimiento de referencia por palabras clave; no es una predicción ni un modelo de lenguaje.
- `GET /api/ml/train/SPY?days=3650&horizon=10`: entrena bajo demanda una regresión logística con calibración Platt cronológica y purga de horizonte; devuelve métricas OOS y probabilidad experimental, nunca opera.
- `GET /api/bot/status`: estado del motor de ejecución Paper.
- `POST /api/bot/start`: arma manualmente el bot tras confirmar en el dashboard; no se reactiva automáticamente al reiniciar.
- `POST /api/bot/pause`: pausa nuevas entradas.
- `POST /api/bot/emergency-stop`: persiste un bloqueo de nuevas entradas hasta su restablecimiento manual.
- `POST /api/bot/reset-emergency-stop`: restablece el bloqueo, pero deja el bot pausado.
- `POST /api/bot/aggression`: cambia el nivel de riesgo 1–6 solo mientras el bot está pausado.

Símbolos iniciales permitidos: `SPY`, `QQQ`, `NVDA`, `AMD`, `MSFT`, `AAPL`, `AMZN`, `META`, `GOOGL`.
Temporalidades: `5Min`, `15Min`, `1Hour`, `4Hour` y `1Day`. Barras/análisis admiten 1 a 3650 días; noticias, 1 a 30 días.

Las entradas de acciones están desactivadas por defecto porque la señal de 5 minutos no mostró ventaja después de costos. Se activan con `EQUITY_ENTRIES_ENABLED=true` en `backend\.env`. Al activarlas, la ejecución Paper usa señales `trend_momentum` sobre barras IEX cerradas de 5 minutos, valida horario y frescura de datos, filtra noticias recientes de Alpaca News y crea órdenes de mercado bracket GTC, para que el stop y el objetivo sigan activos después del cierre. Cuando está armado, también revisa BTC/USD, ETH/USD y SOL/USD cada cinco minutos, incluidos fines de semana, con la estrategia `crypto_trend_4h`: tendencia en velas de 4 horas completas, stop de 3 ATR, sin objetivo de ganancia y salida cuando la tendencia se vuelve bajista. Cripto es long-only; el tamaño fraccionario respeta el incremento mínimo del par, el riesgo configurado, el efectivo disponible y los límites comunes. No usa noticias para cripto.

Como Alpaca no expone órdenes bracket/OCO para estos pares, el bot deja el stop cripto en Alpaca como orden stop-limit GTC en el ciclo siguiente a la compra, con el límite 2% por debajo del stop. Esa orden sigue activa si el backend se apaga, pero puede no ejecutarse en una caída brusca, así que el bot también vigila el stop cada cinco minutos. La salida por cambio de tendencia solo funciona con el backend encendido. La compra de prueba SPY de $1 también se adopta para gestión local con esos niveles ATR sobre velas de 5 minutos y señal bajista. La salida de esa compra de prueba no queda alojada en el broker: el backend debe permanecer encendido y conectado. Los stops no garantizan el precio de ejecución ni el límite de pérdida. Las comisiones cripto taker se estiman al 25 bps por lado para calcular tamaño, pero las comisiones reales pueden variar.

Un corte breve de conexión se reintenta en el ciclo siguiente; tres seguidos, una orden sin confirmar o un error de otro tipo pausan el motor. Si Telegram está configurado, el bot avisa de compras, ventas y pausas por error. Los IDs idempotentes reducen duplicados y las decisiones/órdenes se registran en Neon. El paro de emergencia bloquea nuevas entradas; las órdenes bracket de acciones ya enviadas continúan vigentes en Alpaca. El paro no cancela órdenes ni cierra posiciones.

El bot permanece pausado tras iniciar el backend y solo opera después de pulsar **Iniciar Paper** en el dashboard y confirmar. Los niveles cambian únicamente el riesgo máximo por operación: 1=0.05%, 2=0.10%, 3=0.15%, 4=0.20%, 5=0.25% y 6=1.00%. El nivel 5 sigue siendo el valor inicial. El nivel 6 puede planificar hasta $1,000 de riesgo por operación sobre $100,000, equivalente al límite diario del 1%; el stop no garantiza ese límite ante gaps o deslizamiento. Los niveles no aumentan la frecuencia de señales ni fuerzan operaciones. Los topes comunes se mantienen: capital autorizado $100,000, pérdida diaria 1%, semanal 2%, drawdown 5%, máximo 3 entradas diarias y 3 posiciones. La primera ejecución inicializa la referencia semanal desde el equity actual. El dashboard muestra la última orden; las notificaciones del navegador requieren permiso y que la página permanezca abierta. No es asesoría financiera ni se garantiza que gane dinero. Alpaca News y un clasificador léxico sencillo no cubren todas las noticias ni sustituyen la revisión humana; noticias negativas o eventos detectados bloquean nuevas entradas.

El backtest calcula señales usando solo barras disponibles hasta el cierre actual, entra en la apertura siguiente, modela comisión/slippage y elige el stop si stop y objetivo se tocan en la misma barra. Walk-forward divide cronológicamente los datos y conserva barras previas únicamente como calentamiento del periodo de prueba. Resultados pasados no predicen rentabilidad futura.

El nivel seleccionado ajusta el riesgo máximo planificado por operación hasta un techo de 1.00%; los límites diarios/semanales, drawdown, cantidad de órdenes y posiciones permanecen fijos. La ejecución automática Paper cubre nueve símbolos de acciones/ETF de EE. UU. y los tres pares cripto indicados. El backtest cripto usa velas de 4 horas de al menos 730 días, solo posiciones long, incremento/tamaño mínimo del activo, fee taker predeterminado de 25 bps por fill y slippage de 10 bps por fill. Sus resultados son una simulación histórica y no predicen rentabilidad. No integra opciones ni futuros. El navegador notifica cambios de estado de órdenes solo cuando la página está abierta y el usuario concedió permiso.

El modelo ML usa solamente indicadores técnicos, volumen y precios históricos; no incorpora sentimiento/noticias. En la consulta real de SPY probada durante el desarrollo obtuvo AUC OOS `0.517` y Brier `0.227` con 238 muestras de prueba, sin evidencia de ventaja predictiva. No se guarda ni reentrena automáticamente.

## Motor multiactivo

`backend/app/multiasset` analiza divisas, cripto, acciones, ETF y oro cada 15 minutos con reglas fijas y verificables; no consulta un modelo de lenguaje. Arranca en pausa y solo funciona en simulación.

1. Crea una clave en Twelve Data y agrégala en `backend\.env` como `TWELVE_DATA_API_KEY`.
2. Ajusta `MULTIASSET_CAPITAL` (100000 por defecto) y, si quieres descontar impuestos, `ESTIMATED_TAX_RATE`.
3. Reinicia el backend y usa **Analizar sin operar** o **Iniciar simulación** en el panel.

- **Análisis:** el régimen se mide en velas de 1 hora y diarias. Los indicadores se calculan localmente para no gastar créditos. El stop está a 2 ATR diarios; el objetivo, a 5 ATR en tendencia o en la resistencia de 20 días en mercado lateral.
- **Activos:** 23, incluidos AMD, META, JPM, XOM, JNJ, WMT, IWM y TLT, que solo opera este motor. Se definen en `universe.py`; cada acción o ETF gasta unos 8 créditos al día.
- **Entrada:** 60 puntos o más, beneficio neto de al menos 2 veces el riesgo y, en tendencia, MACD a favor en velas diarias o de 1 hora.
- **Órdenes:** acciones, ETF y cripto van a Alpaca Paper, salvo que otro bot ya los tenga en la cuenta; divisas y oro se simulan. Sin credenciales de Alpaca se simula todo. USD/COP es solo de referencia.
- **Salidas:** el motor vigila stops y objetivos cada minuto en activos de Alpaca y cada 15 minutos en divisas y oro. La vigilancia continúa en pausa, tras la parada por caída del 10% y al reiniciar el backend. No quedan alojados en Alpaca: si el backend se apaga, no hay stop.
- **Créditos:** se respetan 8 por minuto y 800 por día. El primer análisis tarda unos 6 minutos. Si Twelve Data rechaza la clave, el motor se pausa y muestra el error.
- **Datos ausentes:** no hay calendario económico, así que no se evitan eventos de alto impacto. Los costos son estimaciones definidas en `universe.py`.
- **Estado:** la cartera activa se guarda en `backend/data/multiasset.json`. `MULTIASSET_CAPITAL` solo se aplica al crear la cartera de una cuenta.
- **Cambio de cuenta:** cada cuenta de Alpaca tiene su cartera. Al arrancar, el motor identifica la cuenta conectada, guarda la anterior en `multiasset-<cuenta>.json` y carga la que corresponde. Después registra como cerrado lo que ya no esté en Alpaca. Las posiciones de una cuenta desconectada no se vigilan. Mientras no pueda identificar la cuenta, no opera.
- **Convivencia:** no puede iniciarse junto al bot de Alpaca en el mismo backend, y no toca las posiciones de otros bots: si la cuenta ya tiene una posición u orden en un activo, Casper lo opera en su simulación interna.

`GET /api/multiasset/decisions` devuelve el último ciclo en el formato JSON acordado. `GET /api/multiasset/status` agrega la cartera y el detalle; `POST .../analyze`, `.../start`, `.../pause` y `.../confirm-review` controlan el motor.

## Persistencia y migraciones

Las entidades SQLAlchemy y la migración Alembic inicial cubren cuentas, activos, barras, indicadores, noticias/análisis, estrategias, señales, predicciones, riesgo, órdenes, trades, posiciones, rendimiento, backtests, logs y notificaciones. Para usar PostgreSQL/Neon, añade `DATABASE_URL` a `backend\.env` (no la compartas ni la subas a Git), con una URL `postgresql+psycopg://...`. Luego ejecuta:
La integración Neon de este repositorio usa `.env.local` generado por la CLI y `DATABASE_URL` leído por el backend. El archivo local está ignorado por Git.

```powershell
cd "C:\Users\analista.app6\Desktop\TEST MONEY\backend"
..\.venv\Scripts\alembic.exe upgrade head
..\.venv\Scripts\alembic.exe current
```

Las aplicaciones usan `DATABASE_URL` (pooler); Alembic prefiere `DATABASE_URL_UNPOOLED` para migraciones. Sin base de datos configurada no se puede armar el bot y las migraciones no se aplican implícitamente.

## Neon instalado y verificable

Desde la raíz del proyecto:

```powershell
npm run test
npm run build
npm run start:backend
npm run start
```

El backend se sirve en `http://127.0.0.1:8000`; el dashboard, en `http://127.0.0.1:3000`. El proyecto quedó vinculado a la rama `production` de Neon y las migraciones Alembic están aplicadas. El bot opera solo cuando se arma manualmente y los backtests no envían órdenes.

## Conectar Neon de forma segura

1. En el panel de Neon, abre el proyecto y selecciona la rama base.
2. Pulsa **Connect** y copia la cadena de conexión para SQLAlchemy o PostgreSQL.
3. Abre `backend\.env` y reemplaza solo `DATABASE_URL`. No pegues la cadena en el chat ni la copies en `.env.example`.
4. Usa una URL que termine con `?sslmode=require` si Neon no la incluye.
5. Verifica sin imprimir la contraseña:

```powershell
cd "C:\Users\analista.app6\Desktop\TEST MONEY\backend"
..\.venv\Scripts\python.exe scripts\check_database_connection.py
..\.venv\Scripts\alembic.exe upgrade head
..\.venv\Scripts\alembic.exe current
```

No uses una URL compartida en Vercel/Render hasta haber aplicado las migraciones y agregado la variable solo en el panel seguro del proveedor. Neon requiere SSL y no debe utilizarse con `TRADING_MODE=live`.

## Seguridad Paper

- `TRADING_MODE=paper` y `APCA_API_BASE_URL=https://paper-api.alpaca.markets` son obligatorios.
- El cliente usa `TradingClient(..., paper=True)`.
- `backend/.env` está excluido por `.gitignore`.
- El proyecto sigue en desarrollo: la ejecución está disponible únicamente en Paper; no hay autenticación del dashboard, integración Telegram ni despliegue. No lo expongas públicamente ni cambies a Live.
- Se ejecutan pruebas con `cd backend; ..\.venv\Scripts\python.exe -m pytest -q`; el frontend se valida con `cd frontend; npm run lint; npm run build`.
