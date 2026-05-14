# APEX · AI Crypto Signal Engine

> Institutional-grade AI signal platform that behaves like a hedge-fund trading assistant.
> Multi-exchange scanner → multi-timeframe confluence → SMC/ICT structure →
> AI sanity-check → 1:3+ RR risk-managed trade plans. Quality over quantity.

---

## What this is

A complete, working, end-to-end system you can run locally with `python` and `npm`:

- **Backend** (FastAPI, async): scans dozens of pairs across multiple exchanges
  every minute, runs full TA + SMC + pattern detection across the configured
  timeframe ladder, and only emits signals that meet a strict institutional
  checklist.
- **AI analyst**: every candidate signal is sanity-checked by an LLM acting as
  an elite trader (see [Free AI providers](#free-ai-providers)). The AI returns
  a **setup grade** (S / A+ / A / B / IGNORE), can veto a setup, downgrade
  confidence, or stamp it as "low fakeout risk". Only S / A+ signals are
  published by default (configurable via `MIN_SETUP_GRADE`).
- **Risk manager**: ATR-aware stops beyond structure, **dynamic** 1:3 minimum
  RR ladder. TP candidates come from liquidity pools, HVNs / naked POCs,
  swing highs/lows, FVG midpoints — never just a fixed multiple. Auto position
  sizing from account equity, max-active-signals cap, volatility-instability
  veto.
- **Institutional gates** (all must agree before publish):
  - **Market regime** (`trending` / `range_bound` / `choppy` / `compression`
    / `expansion` / `high_volatility` / `low_liquidity`)
  - **Liquidity** (equal H/L, BSL/SSL pools, voids, inducement,
    engineered sweeps)
  - **Premium / Discount** (LONGs from discount, SHORTs from premium)
  - **Session** (Asian / London / NY / overlap — adjusts confidence,
    avoids dead-zone breakouts)
  - **Order flow** (synthetic CVD, delta divergence, absorption,
    exhaustion, aggression)
  - **False-breakout engine** (wick/volume/HTF-resistance/session checks)
  - **BTC / ETH correlation** (rejects altcoin LONGs into a bearish BTC)
  - **News / event filter** (F&G + abnormal ATR spike → pause signals)
- **Trade lifecycle**: `WAITING` → `IN_TRADE` → `HIT_TP1` / `HIT_TP2` /
  `HIT_SL` / `EXPIRED` / `CANCELLED`. **TP/SL only count after price trades
  at the signal entry** (wick touch). After TP1, the stop optionally moves to
  break-even and an ATR trailing stop engages (configurable). Closed trades
  store **hold time** (`hold_duration_seconds`), **exit price**, and
  **estimated realized PnL in USD** (`pnl_usd` = `position_size` × (exit −
  entry) direction, minus optional `FEE_ROUND_TRIP_BPS`). **EXPIRED** /
  **CANCELLED** without an entry fill has no dollar PnL.
- **Dashboard** (React + Vite + Tailwind + TradingView lightweight charts):
  live signals table, multi-TF breakdown, AI heatmap, market bias, F&G index,
  on-demand analyze panel, full candlestick chart per signal with SL/TP
  overlays.
- **Backtester**: walk-forward replay of the same engine against history.
- **Alerts**: Telegram, Discord, and **Slack** (Block Kit webhooks) out of the box.

---

## Project layout

```
crypto/
├── backend/                     # FastAPI service
│   ├── app/
│   │   ├── main.py              # FastAPI entrypoint + lifespan
│   │   ├── config.py            # Centralised settings (env-driven)
│   │   ├── core/
│   │   │   ├── scanner.py       # Async market scanner loop
│   │   │   ├── signal_engine.py # Confluence + gating + AI integration
│   │   │   ├── signal_manager.py# Persistence + lifecycle + alerts
│   │   │   ├── risk_manager.py  # SL/TP placement + position sizing
│   │   │   └── broadcast.py     # asyncio pub/sub for the WS hub
│   │   ├── analysis/
│   │   │   ├── indicators.py             # RSI, MACD, EMA, BB, ATR, VWAP, VolProfile, Fib, RSI div
│   │   │   ├── patterns.py               # Engulfing, pin, doji, stars, soldiers, sweeps, rejection
│   │   │   ├── smc.py                    # SMC/ICT: pivots, BOS/CHOCH, OB, FVG, sweeps, S/D zones
│   │   │   ├── regime.py                 # Trending / range / choppy / compression / expansion / high vol / low liq
│   │   │   ├── liquidity.py              # Equal H/L, BSL/SSL pools, voids, inducement, engineered sweeps
│   │   │   ├── pd_zones.py               # Dealing range, equilibrium, premium / discount gating
│   │   │   ├── session.py                # Asian / London / NY / overlap context + confidence
│   │   │   ├── order_flow.py             # Synthetic CVD, delta div, absorption, exhaustion
│   │   │   ├── divergence.py             # MACD / volume / momentum divergence
│   │   │   ├── false_breakout.py         # Multi-factor false-breakout rejection
│   │   │   ├── derivatives.py            # Funding/OI interpretation rules
│   │   │   ├── correlation.py            # BTC/ETH alignment for alt-coin trades
│   │   │   ├── news_filter.py            # F&G + abnormal-vol pause
│   │   │   ├── volume_profile_advanced.py# HVN / LVN / naked POC
│   │   │   └── multi_tf.py               # Multi-TF orchestrator + bias engine
│   │   ├── ai/ai_analyst.py     # Groq / Gemini / DeepSeek / Qwen / Mistral / OpenRouter / OpenAI
│   │   ├── data/exchange.py     # ccxt multi-exchange + funding / OI / sentiment
│   │   ├── strategies/backtest.py # Walk-forward backtester
│   │   ├── models/              # SQLAlchemy async + Signal model
│   │   └── api/                 # REST + WebSocket routes
│   ├── requirements.txt
│   ├── .env.example
│   └── run.sh
├── frontend/                    # React + Vite + Tailwind dashboard
│   ├── src/
│   │   ├── App.jsx              # Dashboard root
│   │   ├── components/          # Header, SignalTable, SignalDetail, charts, panels…
│   │   ├── hooks/useWebSocket.js
│   │   └── lib/api.js
│   ├── vite.config.js
│   └── package.json
├── symbol analysis.html         # Standalone single-file analyzer (was already here)
└── README.md
```

---

## Quick start

You need: **Python 3.10+** and **Node 18+**.

```bash
# 1) Backend
cd backend
cp .env.example .env
# Edit .env — add GROQ_API_KEY for the best free AI (see below).
./run.sh
# Backend now serves http://localhost:8000  (docs at /docs)

# 2) Frontend (in a separate terminal)
cd frontend
npm install
npm run dev
# Dashboard now at http://localhost:5173
```

That's it. The scanner starts automatically; the dashboard hydrates from REST
on first load and then streams updates over `/ws`.

### Docker Compose

From the repo root: `docker compose up --build`. The backend image must own `/app`
(application code); only `/app/data` is on a named volume. For a SQLite file that
survives container restarts, set `DATABASE_URL=sqlite+aiosqlite:///./data/apex_signals.db`
in `backend/.env`. If you previously used a compose file that mounted a volume on
`/app`, remove that old volume (`docker volume ls`, then `docker volume rm …`) so
you are not still running a frozen copy of the app tree.

---

## Free AI providers

The AI analyst tries providers in the order configured (`AI_PROVIDERS`).
**You only need ONE key.** The first provider whose key is set wins; failures
fall through to the next.

| Provider     | Model                                       | Free tier? | Notes                                |
|--------------|---------------------------------------------|------------|--------------------------------------|
| **Groq**     | `llama-3.3-70b-versatile` (default)         | Yes        | Best free option — fast and capable. Get a key at <https://console.groq.com/keys> |
| **Gemini**   | `gemini-2.0-flash` (default)                | Yes        | Generous free tier, structured JSON output. Get a key at <https://aistudio.google.com/apikey> |
| **DeepSeek** | `deepseek-chat` (default)                   | Yes        | OpenAI-compatible. Get a key at <https://platform.deepseek.com/api_keys> |
| **Qwen**     | `qwen-plus` (default)                       | Yes        | Alibaba DashScope (OpenAI mode). Get a key at <https://dashscope.console.aliyun.com> |
| **Mistral**  | `mistral-large-latest` (default)            | Limited    | Get a key at <https://console.mistral.ai/api-keys> |
| **OpenRouter** | `meta-llama/llama-3.3-70b-instruct:free` | Yes        | Truly free Llama model. Get a key at <https://openrouter.ai/keys> |
| **OpenAI**   | `gpt-4o-mini` (default)                     | No (paid)  | Fallback for users who already have a paid key |

If **no** key is set, the engine still runs and uses a deterministic
heuristic verdict instead of an LLM. The signals are still strict, just not
LLM-supervised.

---

## What makes a signal fire

Every candidate must pass **all** of the following (configurable in `.env`):

1. **Direction proposed** by the weighted multi-TF directional score
   (\|score\| ≥ 0.35 by default).
2. **Higher-TF bias confirms** (or is neutral — never against). See
   `HTF_TREND_REQUIRED`.
3. **Hard gates** (engine vetoes if any fail):
   - **Market regime**: not `choppy`, not `low_liquidity`, must allow breakout
     or reversion.
   - **Premium/Discount**: LONGs from discount / equilibrium, SHORTs from
     premium / equilibrium.
   - **False-breakout engine**: not a high-risk fake of the proposed direction.
   - **Order flow**: not contradicting the trade (no CVD divergence /
     aggressive opposing side).
   - **News / volatility filter**: no abnormal ATR spike (> 2.5× median).
   - **BTC correlation**: no aggressive alt LONG into a clearly bearish BTC
     (and vice versa).
4. **≥ 4 confluences** from this expanded checklist (each engine contributes):
   - HTF bias + structure (BOS / CHOCH)
   - Smart-money liquidity sweep + engineered sweep + inducement reclaim
   - EMA 21/55 trend / cross, MACD cross
   - RSI / MACD / volume / momentum / CVD divergence
   - VWAP side, demand/supply zone retest
   - Order block / FVG in play
   - Bollinger squeeze, volume spike, regime (expansion / trending /
     compression)
   - Pattern hits (engulfing, pin, star, three soldiers, rejection…)
   - Funding / OI signals (rising OI continuation, extreme funding fade)
   - Premium/Discount location, session window
5. **Risk plan** placing the stop **beyond structure** (swing + ATR buffer)
   with a **dynamic** TP ladder (liquidity pools / HVNs / FVGs / S/R / ATR
   projections) at **≥ 1:3 RR** to TP1.
6. **Confidence ≥ `MIN_CONFIDENCE`** (default 85). Composed from
   weighted-score magnitude, HTF agreement, confluence count, RR upside,
   regime, session, derivatives, news, BTC alignment, ATR-pct penalty, AI
   nudge.
7. **AI grade ≥ `MIN_SETUP_GRADE`** (default `A+`). Grades: S > A+ > A > B >
   IGNORE.
8. **AI verdict ≠ NO_TRADE** and AI direction agrees (or is silent).
9. **No duplicate** signal for the same symbol+direction within
   `SIGNAL_COOLDOWN_SECONDS` (default 30 minutes).
10. **Active-signal cap** not exceeded.

## Trade lifecycle

States: `WAITING` → `IN_TRADE` → `HIT_TP1` | `HIT_TP2` | `HIT_SL`,
or `EXPIRED` / `CANCELLED`. Transitions are driven by replaying OHLCV bars
since the signal's `created_at`:

* **WAITING**: signal published, price hasn't traded back to the signal entry.
* **IN_TRADE**: a candle wick touched the signal entry. PnL%/USD now tick.
* **TP1 hit**: if `ENABLE_BREAKEVEN_AFTER_TP1=true` (default), stop moves to
  entry. If `ENABLE_ATR_TRAILING=true` the stop then trails by
  `ATR_TRAILING_MULTIPLIER × ATR` from the running MFE.
* **HIT_SL / HIT_TP2**: closed at the exact signal level (intrabar SL wins
  on ties).
* **EXPIRED**: ran past the per-TF time cap while in trade.
* **CANCELLED**: ran past the time cap while still WAITING (entry never
  filled).

---

## API reference

All REST endpoints live under `/api`.

| Method | Path                          | Notes                                                       |
|--------|-------------------------------|-------------------------------------------------------------|
| GET    | `/api/health`                 | Liveness + scanner state                                    |
| GET    | `/api/config`                 | Current engine config snapshot                              |
| GET    | `/api/status`                 | Scanner snapshot, last tick, market overview                |
| GET    | `/api/stats`                  | Win-rate, totals, top symbols, avg confidence/RR            |
| GET    | `/api/signals`                | Recent signals (`?status=ACTIVE&limit=…&symbol=…`)          |
| GET    | `/api/signals/active`         | Currently active signals only                               |
| GET    | `/api/signals/{id}`           | Full signal record (including AI payload + per-TF analysis) |
| GET    | `/api/symbols`                | Top symbols on the primary exchange (by 24h volume)         |
| GET    | `/api/ohlcv`                  | OHLCV for charting (`?symbol=…&timeframe=1h&limit=200`)     |
| POST   | `/api/analyze/{symbol}`       | One-shot multi-TF analysis + candidate signal (no persist)  |
| POST   | `/api/backtest/{symbol}`      | Walk-forward backtest with engine in offline mode           |
| GET    | `/api/sentiment`              | Fear & Greed + CoinGecko trending                            |
| POST   | `/api/scanner/start`          | Resume background scanner                                   |
| POST   | `/api/scanner/stop`           | Pause background scanner                                    |
| WS     | `/ws`                         | Live snapshot + `signal.created` / `update` / `closed` / `stats` events |

Open the interactive API docs at <http://localhost:8000/docs>.

---

## Configuration cheat-sheet

Edit `backend/.env`:

```bash
# Cadence / scope
SCAN_TIMEFRAMES=5m,15m,1h,4h          # ladder (lowest = entry TF)
SCAN_INTERVAL_SECONDS=60               # scanner loop cadence
TOP_SYMBOLS_LIMIT=60                   # top N USDT pairs scanned each tick
MAX_CONCURRENT_SCANS=12                # parallel analyses
QUOTE_CURRENCY=USDT
SYMBOL_WHITELIST=                      # optional comma list e.g. BTC/USDT,ETH/USDT

# Exchanges (any ccxt id; primary is authoritative)
PRIMARY_EXCHANGE=binance
EXTRA_EXCHANGES=bybit,okx,kucoin,coinbase
USE_FUTURES=true                        # enables funding-rate / open-interest extras

# Quality gates
MIN_RR=3.0
MIN_CONFIDENCE=85.0
MIN_SETUP_GRADE=A+                      # publish only S / A+ (set to B for more signals)
SIGNAL_COOLDOWN_SECONDS=1800
HTF_TREND_REQUIRED=true

# Lifecycle intelligence
ENABLE_BREAKEVEN_AFTER_TP1=true         # move SL to entry after TP1
ENABLE_ATR_TRAILING=true                # trail SL after TP1 by N * ATR
ATR_TRAILING_MULTIPLIER=2.0

# Risk
ACCOUNT_EQUITY_USD=10000
RISK_PER_TRADE_PCT=1.0
MAX_ACTIVE_SIGNALS=25
MAX_ATR_PCT=8.0
ATR_SL_MULTIPLIER=1.5
FEE_ROUND_TRIP_BPS=0                    # subtract from realized pnl_usd (bps on entry notional)

# AI (pick one)
GROQ_API_KEY=...
# GEMINI_API_KEY=...
# DEEPSEEK_API_KEY=...
# QWEN_API_KEY=...
# MISTRAL_API_KEY=...
# OPENROUTER_API_KEY=...

# Alerts (optional)
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
DISCORD_WEBHOOK_URL=
SLACK_SIGNAL_WEBHOOK_URL=
```

---

## Scaling beyond local

The defaults (SQLite, in-process scanner) handle ~60–100 pairs comfortably on
a modest VM. To scale further:

1. Swap `DATABASE_URL` for `postgresql+asyncpg://…`.
2. Run the scanner as a separate process and put a Redis Streams or Celery
   broker between the scanner and the API (the codebase is structured so
   `Scanner.start()` can be lifted out into its own worker).
3. Front the FastAPI app with `gunicorn -k uvicorn.workers.UvicornWorker`.

---

## How to verify it's working

After `./run.sh` the backend prints a tick summary each cycle:

```
INFO | apex.scanner | Scanner tick done in 30.12s — sleeping 29.9s
```

To see the engine reason about a live symbol immediately:

```bash
curl -s -X POST 'http://localhost:8000/api/analyze/BTCUSDT?timeframes=15m,1h,4h'
```

To run a walk-forward backtest:

```bash
curl -s -X POST 'http://localhost:8000/api/backtest/ETHUSDT?timeframes=15m,1h,4h&bars=600&walk_forward=200'
```

---

## Note on signals & expectations

This is a **professional-grade decision support system**, not a get-rich-quick
robot. The gates are intentionally strict — most ticks produce zero signals.
That's the design: hedge-fund desks reject 99% of "interesting" setups and
only fire on confluence. If you want more signals, lower `MIN_CONFIDENCE` or
the directional-score threshold in `core/signal_engine.py::_propose_direction`
— but win-rate will degrade in line with quantity.

**Do your own due diligence.** No part of this software is financial advice.
