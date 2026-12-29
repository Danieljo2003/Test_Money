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
Copy-Item frontend\.env.example frontend\.env.local
```

Desde la raíz del proyecto, activa Neon Auth en la rama configurada con `neon deploy` y copia su URL de Auth a `NEON_AUTH_BASE_URL` en `backend\.env` y `frontend\.env.local`; configura también `NEON_AUTH_JWKS_URL` en `backend\.env` si Neon no la proporciona automáticamente. Genera un secreto para `NEON_AUTH_COOKIE_SECRET` con `node -e "console.log(require('crypto').randomBytes(32).toString('base64'))"` y guárdalo en `frontend\.env.local`. Genera `ALPACA_CREDENTIALS_ENCRYPTION_KEY` con `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` y guárdala solo en el entorno del backend; respáldala de forma segura porque se necesita para descifrar las credenciales guardadas.

Configura `backend\.env` con `DATABASE_URL`, las URLs de Neon Auth, `ALPACA_CREDENTIALS_ENCRYPTION_KEY` y las variables de notificación necesarias. Las credenciales de Alpaca para el dashboard se agregan desde la interfaz, no se comparten en el `.env`. Mantén `backend\.env` fuera de Git.

```powershell
cd backend
..\.venv\Scripts\alembic.exe upgrade head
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

Abre `http://localhost:3000`, crea un usuario o inicia sesión y conecta una cuenta Alpaca Paper propia. Cada usuario tiene sus credenciales, controles, señales, órdenes y estado del bot aislados; todos usan el mismo código y la misma versión desplegada de la interfaz. Comparte el acceso solo con personas autorizadas: el registro permite crear usuarios. Mantén una sola instancia/worker del backend para que un mismo usuario no ejecute el bot desde varios procesos.

## Agente de IA local opcional

El agente usa Ollama en el mismo equipo y solo puede analizar señales que ya aprobó la estrategia. Para activarlo, instala Ollama desde [su sitio oficial](https://ollama.com/download), inicia su servicio y descarga el modelo configurado:

```powershell
ollama pull qwen2.5:3b
```

En `backend\.env`, configura `PAPER_AI_AGENT_ENABLED=true`. Los valores `OLLAMA_BASE_URL=http://127.0.0.1:11434`, `OLLAMA_MODEL=qwen2.5:3b` y `OLLAMA_TIMEOUT_SECONDS=15` se pueden cambiar; la URL solo admite localhost/loopback para que los datos de posiciones no se envíen a un proveedor externo. El estado del dashboard muestra si está activado y qué modelo está configurado.

El agente puede aprobar/rechazar entradas y recomendar cierres tempranos en Paper, pero no puede crear señales, elegir tamaños, omitir los límites de riesgo, ni acceder a credenciales o a la API de Alpaca. Se requiere una confianza declarada de al menos 65%; se revisa como máximo una posición cada 15 segundos y cada posición como máximo una vez cada 5 minutos. Stops, objetivos, salidas estratégicas y paro de emergencia conservan prioridad. Las posiciones con bracket OCO mantienen sus protecciones en Alpaca; si la IA recomienda cerrar una, el bot cancela la bracket y verifica la posición antes de enviar el cierre. Si Ollama no responde o entrega una respuesta inválida, se bloquean nuevas entradas y las salidas deterministas siguen funcionando. Sin activación, el bot conserva su comportamiento anterior.

La selección de pares cripto excluye monedas estables como activo base (por ejemplo, `USDC/USD`): un alto volumen de ese par no implica una oportunidad de movimiento y puede no cubrir el spread/comisiones.

Endpoints de solo lectura:

- `GET /api/trading-account`: indica si el usuario conectó su cuenta Alpaca Paper.
- `POST /api/trading-account`: valida y conecta las credenciales Paper del usuario; se cifran en el backend.
- `GET /api/account`: saldo, equity y buying power de Paper.
- `GET /api/assets`: activos iniciales habilitados en la cuenta.
- `GET /api/positions`: posiciones abiertas.
- `GET /api/market-data/SPY/bars?timeframe=1Day&days=30`: barras históricas; la fuente inicial está fijada a IEX, con precios ajustados por splits y dividendos.
- `GET /api/market-data/SPY/analysis?timeframe=1Day&days=365`: indicadores técnicos y suficiencia de datos; los valores no disponibles por poco historial se devuelven como `null`.
- `GET /api/strategies/trend-momentum/SPY?timeframe=1Day&days=365`: señal explicable de tendencia/momentum; no envía órdenes.
- `GET /api/backtests/trend-momentum/SPY?days=3650&train_fraction=0.7`: backtest cronológico con periodo fuera de muestra, comisión y slippage configurables. Requiere suficientes barras; no envía órdenes.
- `GET /api/crypto/assets`: pares cripto seleccionados y negociables en la cuenta Paper; solo catálogo.
- `GET /api/crypto/scan`: señales técnicas de hasta 100 pares spot más líquidos de todo el catálogo cripto negociable de Alpaca, con velas completas de 4 horas; este endpoint no envía órdenes.
- `GET /api/crypto/backtest?symbol=BTC%2FUSD&days=730`: walk-forward long-only en velas de 4 horas, tamaños fraccionarios, fees taker y slippage estimados; no envía órdenes ni persiste operaciones.
- `GET /api/news/SPY?days=7`: noticias de Alpaca con análisis de sentimiento de referencia por palabras clave; no es una predicción ni un modelo de lenguaje.
- `GET /api/ml/train/SPY?days=3650&horizon=10`: entrena bajo demanda una regresión logística con calibración Platt cronológica y purga de horizonte; devuelve métricas OOS y probabilidad experimental, nunca opera.
- `GET /api/scan/5min?mode=trend`: niveles para hasta 100 acciones/ETF más líquidos del catálogo negociable en velas de 5 minutos; admite `trend`, `long_short`, `candles` o `protected`; no envía órdenes.
- `POST /api/bot/mode`: cambia entre `trend`, `test1`, `test2`, `long_short`, `candles` y `protected` solo mientras el bot está pausado. `test1` conserva las entradas de ruptura, con bracket Alpaca de objetivo +1% y stop -1%; `test2` usa las mismas entradas, stop -1% y trailing de 0.5% bajo el máximo después de +1%. Al seleccionarlos se aplican también a las posiciones de ruptura largas que el bot ya gestiona. Son pruebas Paper sin backtest validado ni promesa de rentabilidad; Test 2 necesita el backend encendido para ir moviendo el trailing.
- `POST /api/bot/position-control`: elige `normal` (comportamiento actual), `thirty` (tope de hasta 30 posiciones) o `autonomous` (ajusta el tope entre 5 y 30 según señales válidas; el tamaño sigue sujeto a riesgo, exposición y buying power). Solo se cambia con el bot pausado; al apagar ambas opciones vuelve a `normal`. Es un tope, no una meta: solo se opera entre los 100 candidatos más líquidos de cada clase, y solo cuando hay señales.
- `POST /api/bot/strategy-comparison`: activa o desactiva el modo comparativo con el bot pausado. Al iniciarlo, ejecuta en Paper las seis estrategias de acciones/ETF y la estrategia cripto habilitada, con señales y resultados atribuidos por separado; el tope global es 30 operaciones abiertas. `GET /api/bot/status` incluye `strategy_performance` con P&L realizado/no realizado, operaciones cerradas, aciertos y posiciones abiertas por estrategia. Las órdenes comparten la misma cuenta y Alpaca mantiene una posición neta por símbolo; las señales opuestas se gestionan localmente y necesitan el backend activo, así que las métricas son una comparación simulada, no saldos o fills independientes garantizados. No garantiza rentabilidad; conserva los límites de riesgo y el paro de emergencia.
- `POST /api/bot/protection`: guarda los números del modo `protected` solo mientras el bot está pausado.
- `GET /api/account/history?period=1M`: valor de la cuenta en el tiempo (`1D`, `1W`, `1M` o `1A`).
- `GET /api/trades?days=90`: compras y ventas ejecutadas.
- `GET /api/bot/activity?limit=40`: órdenes y decisiones recientes del bot.
- `GET /api/bot/status`: estado del motor de ejecución Paper.
- `POST /api/bot/start`: arma manualmente el bot tras confirmar en el dashboard; no se reactiva automáticamente al reiniciar.
- `POST /api/bot/pause`: pausa nuevas entradas.
- `POST /api/bot/emergency-stop`: persiste un bloqueo de nuevas entradas hasta su restablecimiento manual.
- `POST /api/bot/reset-emergency-stop`: restablece el bloqueo, pero deja el bot pausado.
- `POST /api/bot/aggression`: cambia el nivel de riesgo 1–6 solo mientras el bot está pausado.

El bot no está limitado a símbolos iniciales codificados: descubre dinámicamente los activos activos y negociables de Alpaca y evalúa una selección de hasta 100 por clase según liquidez.
Temporalidades: `5Min`, `15Min`, `1Hour`, `4Hour` y `1Day`. Barras/análisis admiten 1 a 3650 días; noticias, 1 a 30 días.

El bot tiene cuatro modos en velas de 5 minutos, que se eligen en el panel con el bot en pausa: **Tendencia** (por defecto), **Sube o baja**, **Velas** y **Protegido**. El modo, sus números, el nivel de riesgo y el paro de emergencia se guardan por cuenta Alpaca. Las posiciones abiertas terminan con las reglas con que se abrieron.

Tendencia usa `equity_breakout_5min`, en velas de 5 minutos y solo en largo. Compra cuando una vela cierra sobre el máximo de las 1560 velas anteriores (20 sesiones) y el precio está sobre su promedio de 50 días. Vende cuando una vela cierra bajo el mínimo de las 780 anteriores (10 sesiones) o si toca un stop de 3 ATR diarios, que queda en Alpaca como orden GTC en el ciclo siguiente a la compra. Usa 20% de la cuenta en cada acción, hasta 5 a la vez; si hay más rupturas que cupos, elige las más fuertes. Puede mantener una posición varios días o semanas, así que el stop no protege de los saltos de precio entre un día y otro. No usa noticias ni el nivel de riesgo. Tiene límites propios: 3% diario, 6% semanal y 25% de caída máxima. Se apaga con `EQUITY_BREAKOUT_ENABLED=false`.

Los modos **Test 1** y **Test 2** mantienen exactamente esas entradas de Tendencia, pero prueban salidas más cercanas, no validadas históricamente. Test 1 coloca en Alpaca una bracket OCO con objetivo +1% y stop -1%; al cambiar a este modo, posiciones de ruptura ya gestionadas reciben el límite -1% y el bot vigila el objetivo mientras esté encendido. Test 2 coloca stop -1% y, cuando alcanza +1%, lo eleva a 0.5% debajo del máximo observado; el trailing requiere que el backend siga encendido y el último stop confirmado queda en Alpaca si se apaga. Las salidas a mercado pueden diferir del porcentaje indicado por gaps, deslizamiento o latencia. No se aplican a posiciones ajenas que el bot no gestione, pero el botón **Cerrar** del panel permite enviar el cierre de cualquier posición realmente abierta en la cuenta; en acciones, Alpaca exige que el mercado esté abierto.

Se eligió entre 220 variantes de 5 minutos con datos de Alpaca SIP, usando solo 2017 a 2023; 2024 a 2026 quedó como prueba. Resultado con costos: 24.0% anual en 2017-2021 (peor caída 19.9%), 25.1% en 2022-2023 (14.8%) y 14.7% en 2024-2026 (22.7%), con unas 37 compras al año. En 2024-2026, comprar SPY y esperar dio 16.9% anual con una caída de 18.7%. Mantener las nueve acciones en partes iguales dio 39.3%, con una caída de 40.7%: la lista ya incluye empresas que subieron mucho, así que parte del resultado viene de esa selección. Resultados pasados no aseguran ganancias.

Sube o baja usa `intraday_impulse_5min`. Entre las 10:00 y las 14:30 de Nueva York, compra si una vela cierra más de 1 ATR diario por encima del cierre anterior y sobre el promedio del día (VWAP), y vende en corto en el caso contrario. Cada operación es una orden bracket con stop a 0.5 ATR y objetivo a 1 ATR, que quedan en Alpaca. Además sale si una vela cruza el promedio del día y cierra todo unos 5 minutos antes del fin de la sesión. Usa 20% de la cuenta por acción, hasta 5 posiciones y 10 operaciones por día, con los mismos límites de pérdida de Tendencia. Solo vende en corto acciones que Alpaca marca como fáciles de pedir prestadas. Si el backend está apagado al cierre, la posición queda abierta con su stop y se cierra al volver a operar. En corto, la pérdida puede superar lo invertido si el precio salta por encima del stop. Alpaca no ofrece futuros en esta API.

Se eligió entre 172 variantes con apuestas a la baja, entre las que cierran el mismo día y con la misma separación de datos. Con costos dio 3.3% anual en 2017-2021, 2.4% en 2022-2023 y -1.6% en 2024-2026 (peor caída 10.5%), con unas 666 operaciones al año y 35% de aciertos. Sirve para ver operaciones más seguido, no para ganar más que Tendencia.

Velas usa `candle_patterns_5min`. Entre las 10:00 y las 15:00 de Nueva York abre a favor de un patrón alcista (envolvente, martillo, estrella de la mañana, tres velas alcistas, cuerpo completo o ruptura de vela interior) si el precio está sobre el promedio del día, y en corto con el patrón contrario por debajo. Stop, objetivo, cierre diario y tamaño son como en Sube o baja, sin la salida por cruce del promedio. Si hay más señales que cupos, elige las de mayor volumen relativo. Permite 15 operaciones por día y una caída máxima de 35%.

Además, la última vela de QQQ debe haber cerrado en la dirección de la apuesta. QQQ representa al Nasdaq: su salto de apertura coincide casi por completo con el movimiento nocturno de los futuros (correlación 0.97 desde agosto de 2024).

Con costos dio 4.6% anual en 2017-2021 (peor caída 24.8%), 13.9% en 2022-2023 y 4.8% en 2024-2026 (13.7%), con unas 1617 operaciones al año y 48% de aciertos. Sin el filtro del Nasdaq daba 2.3%, 5.0% y 3.3%. No es una ventaja demostrada: el modo se eligió entre 480 variantes y el filtro entre unas 130, conociendo los tres periodos. Con costos 50% mayores casi empata (-1.2%, 7.6% y -0.7%). También se probaron stops de 0.1 a 1 ATR, stops que siguen el precio, salidas por tiempo, por patrón contrario y por cruce del promedio, y operar solo al alza o solo a la baja; ninguna ganó más en los tres periodos con una diferencia que importe.

Protegido abre con las señales de Velas y cambia las salidas. Sus cuatro números se editan en el panel con el bot en pausa:

- **Pérdida máxima** (`max_loss`, $100): el stop queda en Alpaca a esa distancia, o en el del patrón si está más cerca. Un salto del precio puede hacer que se pierda algo más.
- **Ganancia desde la que se protege** (`protect_from`, $100) y **parte que puede devolver** (`give_back_percent`, 20%): si llegó a ganar $100 y baja a $80, cierra.
- **Minutos perdiendo** (`max_losing_minutes`, 60): si pasado ese tiempo sigue en pérdida, cierra. Con 0 no se usa.

Las salidas por ganancia y por tiempo las decide el bot, que revisa estas posiciones cada 15 segundos: solo funcionan con el backend encendido y el bot operando. En pausa quedan el stop y el objetivo de Alpaca. Cuando una operación protegida se cierra, busca otra entrada con la última vela cerrada sin esperar la siguiente. Los límites diarios son los de Velas. Al cambiar los números, las posiciones abiertas de este modo usan los nuevos, salvo su stop, que ya está en Alpaca.

Con costos perdió 22.8% anual en 2017-2021, 19.9% en 2022-2023 y 23.0% en 2024-2026 (peor caída 55%), con unas 3765 operaciones al año y 38% de aciertos. La simulación recorre cada vela en pasos de 15 segundos y repone cupos en la vela siguiente. Sin costos ganaría entre 1% y 6% al año: la diferencia son los costos de unas 15 operaciones diarias. De 320 combinaciones de los cuatro números, ninguna superó a Velas en los tres periodos. La más pareja ($400, $300, 70% y 0 minutos) dio 0.9%, 6.6% y 4.6%.

Para cerrar una operación de Sube o baja, Velas o Protegido, el bot cancela primero su stop y su objetivo. Si Alpaca tarda en confirmarlo, el bot termina la salida reintentando cada 15 segundos y avisa por Telegram si el segundo intento falla o si el mercado cierra antes. Si una de estas operaciones aparece sin stop en Alpaca, la cierra. Todo esto requiere el bot operando y el mercado abierto.

En **Posiciones abiertas** puedes cerrar una operación o todas, también con el bot en pausa. El bot cancela primero el stop y el objetivo, espera hasta 25 segundos a que Alpaca lo confirme y cierra a mercado. Las acciones solo se cierran con el mercado abierto. Si el bot sigue encendido, puede abrir otras en la próxima vela.

La señal original de 5 minutos (`trend_momentum`) está desactivada por defecto porque no mostró ventaja después de costos. Se activa con `EQUITY_ENTRIES_ENABLED=true` en `backend\.env`. Al activarla, la ejecución Paper usa señales `trend_momentum` sobre barras IEX cerradas de 5 minutos, valida horario y frescura de datos, filtra noticias recientes de Alpaca News y crea órdenes de mercado bracket GTC, para que el stop y el objetivo sigan activos después del cierre. Cripto spot está habilitado por defecto para Paper (`CRYPTO_ENTRIES_ENABLED=true`); el bot evalúa hasta 100 de los pares negociables más líquidos de Alpaca cada cinco minutos, incluidos fines de semana, con la estrategia `crypto_trend_4h`: tendencia en velas de 4 horas completas, stop de 3 ATR, sin objetivo de ganancia y salida cuando la tendencia se vuelve bajista. Cripto es long-only; el tamaño fraccionario respeta el incremento mínimo del par, el riesgo configurado, el efectivo disponible y los límites comunes. No usa noticias para cripto.

Como Alpaca no expone órdenes bracket/OCO para estos pares, el bot deja el stop cripto en Alpaca como orden stop-limit GTC en el ciclo siguiente a la compra, con el límite 2% por debajo del stop. Esa orden sigue activa si el backend se apaga, pero puede no ejecutarse en una caída brusca, así que el bot también vigila el stop cada cinco minutos. Si la última operación de un par tiene más de 60 segundos, consulta la cotización más reciente y usa el ask para entradas o el bid para revisar salidas, únicamente si la cotización también tiene menos de 60 segundos y el spread no supera 1%; si no hay cotización fiable, bloquea la entrada en vez de operar con precio viejo. La salida por cambio de tendencia solo funciona con el backend encendido. La compra de prueba SPY de $1 también se adopta para gestión local con esos niveles ATR sobre velas de 5 minutos y señal bajista. La salida de esa compra de prueba no queda alojada en el broker: el backend debe permanecer encendido y conectado. Los stops no garantizan el precio de ejecución ni el límite de pérdida. Las comisiones cripto taker se estiman al 25 bps por lado para calcular tamaño, pero las comisiones reales pueden variar.

Un corte breve de conexión se reintenta a los 15 segundos; tres ciclos seguidos con error, una orden sin confirmar o un error de otro tipo pausan el motor. Si Telegram está configurado, el bot avisa de cada operación ejecutada: al abrir, si apuesta al alza o a la baja, el monto, el stop y el objetivo; al cerrar, cuánto ganó o perdió y por qué. Cada aviso termina con el saldo de la cuenta y las operaciones abiertas. Los stops y objetivos que ejecuta Alpaca se avisan en el ciclo siguiente, hasta 5 minutos después. También avisa si se pausa por un error. `TELEGRAM_BOT_TOKEN` y `TELEGRAM_CHAT_ID` son globales, así que los avisos de todas las cuentas conectadas llegan al mismo chat. Los IDs idempotentes reducen duplicados y las decisiones/órdenes se registran en Neon. El paro de emergencia bloquea nuevas entradas; las órdenes bracket de acciones ya enviadas continúan vigentes en Alpaca. El paro no cancela órdenes ni cierra posiciones.

El bot permanece pausado tras iniciar el backend y solo opera después de pulsar **Iniciar Paper** en el dashboard y confirmar. Los niveles cambian únicamente el riesgo máximo por operación: 1=0.05%, 2=0.10%, 3=0.15%, 4=0.20%, 5=0.25% y 6=1.00%. El nivel 5 sigue siendo el valor inicial. El nivel 6 puede planificar hasta $1,000 de riesgo por operación sobre $100,000, equivalente al límite diario del 1%; el stop no garantiza ese límite ante gaps o deslizamiento. Los niveles no aumentan la frecuencia de señales ni fuerzan operaciones. Los topes de cripto y de la señal original se mantienen: capital autorizado $100,000, pérdida diaria 1%, semanal 2%, drawdown 5%, máximo 3 entradas diarias y 3 posiciones. La primera ejecución inicializa la referencia semanal desde el equity actual. El dashboard muestra la última orden; las notificaciones del navegador requieren permiso y que la página permanezca abierta. No es asesoría financiera ni se garantiza que gane dinero. Alpaca News y un clasificador léxico sencillo no cubren todas las noticias ni sustituyen la revisión humana; noticias negativas o eventos detectados bloquean nuevas entradas.

El backtest calcula señales usando solo barras disponibles hasta el cierre actual, entra en la apertura siguiente, modela comisión/slippage y elige el stop si stop y objetivo se tocan en la misma barra. Walk-forward divide cronológicamente los datos y conserva barras previas únicamente como calentamiento del periodo de prueba. Resultados pasados no predicen rentabilidad futura.

El catálogo de Alpaca se descubre dinámicamente: acciones/ETF de EE. UU. activos y negociables, y pares cripto spot activos y negociables. En cada ciclo se priorizan por volumen monetario del día anterior hasta 100 acciones/ETF (con precio de al menos $5) y hasta 100 pares cripto; no significa revisar cada instrumento existente en todas las bolsas del mundo. Opciones, futuros y perpetuos no están soportados. El nivel seleccionado ajusta el riesgo máximo planificado por operación hasta un techo de 1.00%; los límites diarios/semanales, drawdown, cantidad de órdenes y posiciones permanecen fijos. El backtest cripto usa velas de 4 horas de al menos 730 días, solo posiciones long, incremento/tamaño mínimo del activo, fee taker predeterminado de 25 bps por fill y slippage de 10 bps por fill. Sus resultados son una simulación histórica y no predicen rentabilidad. El navegador notifica cambios de estado de órdenes solo cuando la página está abierta y el usuario concedió permiso.

El modelo ML usa solamente indicadores técnicos, volumen y precios históricos; no incorpora sentimiento/noticias. En la consulta real de SPY probada durante el desarrollo obtuvo AUC OOS `0.517` y Brier `0.227` con 238 muestras de prueba, sin evidencia de ventaja predictiva. No se guarda ni reentrena automáticamente.

## Persistencia y migraciones

Las entidades SQLAlchemy y las migraciones Alembic cubren cuentas, activos, barras, indicadores, noticias/análisis, estrategias, señales, predicciones, riesgo, órdenes, trades, posiciones, rendimiento, backtests, logs y notificaciones. La migración multiusuario vincula las cuentas y controles del bot con la identidad Neon Auth y limita señales/eventos por cuenta; los usuarios y sesiones de Neon Auth se administran en su esquema propio. Para usar PostgreSQL/Neon, añade `DATABASE_URL` a `backend\.env` (no la compartas ni la subas a Git), con una URL `postgresql+psycopg://...`. Luego ejecuta:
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
- La autenticación del dashboard usa Neon Managed Auth; el backend valida el JWT en todas las rutas `/api/*` excepto las notificaciones, que conservan su API key. La ejecución está disponible únicamente en Paper; no cambies a Live.
- Se ejecutan pruebas con `cd backend; ..\.venv\Scripts\python.exe -m pytest -q`; el frontend se valida con `cd frontend; npm run lint; npm run build`.
