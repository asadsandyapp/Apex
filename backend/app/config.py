"""
Centralized configuration for the Apex Signal Engine.

All knobs that control scanning cadence, exchanges, AI providers, gating
thresholds and persistence are exposed here. Values can be overridden via
environment variables (see `.env.example`).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List


def _env_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_float(key: str, default: float) -> float:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _env_list(key: str, default: List[str]) -> List[str]:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    return [item.strip() for item in raw.split(",") if item.strip()]


@dataclass
class Settings:
    # --- Core ---
    app_name: str = "Apex Signal Engine"
    host: str = os.getenv("HOST", "0.0.0.0")
    port: int = _env_int("PORT", 8000)
    debug: bool = _env_bool("DEBUG", False)

    # --- Database ---
    database_url: str = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./apex_signals.db")

    # --- Scanner ---
    # Comma-separated timeframes to scan, e.g. "1m,5m,15m,1h,4h"
    scan_timeframes: List[str] = field(
        default_factory=lambda: _env_list("SCAN_TIMEFRAMES", ["5m", "15m", "1h", "4h"])
    )
    # How frequently the loop runs (seconds). Each tick scans pairs/timeframes due.
    scan_interval_seconds: int = _env_int("SCAN_INTERVAL_SECONDS", 60)
    # Max concurrent symbol analyses
    max_concurrent_scans: int = _env_int("MAX_CONCURRENT_SCANS", 12)
    # Cap top symbols by 24h volume to scan
    top_symbols_limit: int = _env_int("TOP_SYMBOLS_LIMIT", 60)
    # Optional explicit symbol whitelist (e.g. "BTC/USDT,ETH/USDT"). Empty = auto top volume.
    symbol_whitelist: List[str] = field(default_factory=lambda: _env_list("SYMBOL_WHITELIST", []))
    # Quote currency filter
    quote_currency: str = os.getenv("QUOTE_CURRENCY", "USDT")

    # --- Exchanges (CCXT ids) ---
    # Primary exchange used as data source. Others act as cross-confirmation / fallback.
    primary_exchange: str = os.getenv("PRIMARY_EXCHANGE", "binance")
    extra_exchanges: List[str] = field(
        default_factory=lambda: _env_list("EXTRA_EXCHANGES", ["bybit", "okx", "kucoin", "coinbase"])
    )
    use_futures: bool = _env_bool("USE_FUTURES", True)

    # --- Signal gating ---
    min_rr: float = _env_float("MIN_RR", 3.0)
    min_confidence: float = _env_float("MIN_CONFIDENCE", 85.0)
    # Cooldown between signals for same symbol+direction (seconds)
    signal_cooldown_seconds: int = _env_int("SIGNAL_COOLDOWN_SECONDS", 1800)
    # ATR multiplier for stop loss buffer
    atr_sl_multiplier: float = _env_float("ATR_SL_MULTIPLIER", 1.5)

    # --- Risk ---
    account_equity_usd: float = _env_float("ACCOUNT_EQUITY_USD", 10_000.0)
    risk_per_trade_pct: float = _env_float("RISK_PER_TRADE_PCT", 1.0)
    max_active_signals: int = _env_int("MAX_ACTIVE_SIGNALS", 25)
    # Reject markets with extreme volatility (ATR % > threshold)
    max_atr_pct: float = _env_float("MAX_ATR_PCT", 8.0)
    # Estimated total round-trip fee as bps on entry notional (0 = ignore fees in pnl_usd)
    fee_round_trip_bps: float = _env_float("FEE_ROUND_TRIP_BPS", 0.0)

    # --- AI providers ---
    # Order in which providers are tried. The first that has a key configured wins.
    # Supported: "groq", "gemini", "deepseek", "qwen", "mistral", "openrouter", "openai"
    ai_providers: List[str] = field(
        default_factory=lambda: _env_list(
            "AI_PROVIDERS",
            ["groq", "gemini", "deepseek", "qwen", "mistral", "openrouter", "openai"],
        )
    )
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_model: str = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile")
    gemini_api_key: str = os.getenv("GEMINI_API_KEY", "")
    gemini_model: str = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    deepseek_api_key: str = os.getenv("DEEPSEEK_API_KEY", "")
    deepseek_model: str = os.getenv("DEEPSEEK_MODEL", "deepseek-chat")
    qwen_api_key: str = os.getenv("QWEN_API_KEY", "")
    qwen_model: str = os.getenv("QWEN_MODEL", "qwen-plus")
    mistral_api_key: str = os.getenv("MISTRAL_API_KEY", "")
    mistral_model: str = os.getenv("MISTRAL_MODEL", "mistral-large-latest")
    openrouter_api_key: str = os.getenv("OPENROUTER_API_KEY", "")
    openrouter_model: str = os.getenv("OPENROUTER_MODEL", "meta-llama/llama-3.3-70b-instruct:free")
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
    # Cap AI calls per scan tick to avoid burning free quota
    ai_max_calls_per_tick: int = _env_int("AI_MAX_CALLS_PER_TICK", 6)
    ai_timeout_seconds: float = _env_float("AI_TIMEOUT_SECONDS", 25.0)

    # --- Sentiment / News ---
    # Fear & Greed (free, alternative.me) and CoinGecko trending (free)
    enable_sentiment: bool = _env_bool("ENABLE_SENTIMENT", True)

    # --- Funding leaderboard (dashboard) ---
    # Minimum |funding| as a *percent* per funding period (e.g. 0.1 = 0.1%; use 0.5–2.0 for stricter lists).
    funding_leaderboard_min_pct: float = _env_float("FUNDING_LEADERBOARD_MIN_PCT", 0.1)

    # --- Alerts ---
    telegram_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")
    discord_webhook_url: str = os.getenv("DISCORD_WEBHOOK_URL", "")
    # Slack Incoming Webhook (Block Kit) — signal lifecycle (new / in-trade / TP1 / close)
    slack_signal_webhook_url: str = os.getenv("SLACK_SIGNAL_WEBHOOK_URL", "")

    # --- Multi-timeframe weights ---
    # Used to weight indicator/structure votes across timeframes.
    htf_trend_required: bool = _env_bool("HTF_TREND_REQUIRED", True)

    # --- Setup grading ---
    # Only publish signals at or above this grade. Order: S > A+ > A > B > IGNORE.
    min_setup_grade: str = os.getenv("MIN_SETUP_GRADE", "A+")

    # --- Elite execution gates ---
    # Minimum Execution Quality Score (0..100) required to publish a signal.
    # The EQ score blends trade location, asymmetric runway, refinement,
    # delivery phase, trend maturity, time behaviour, retail-trap, and the
    # liquidation map. A directionally confident but poorly-located trade
    # will be rejected here.
    min_execution_quality: float = _env_float("MIN_EXECUTION_QUALITY", 65.0)
    # Reject when the runway to the nearest opposing target is smaller than
    # this number of ATR units (asymmetry guard).
    min_runway_atr: float = _env_float("MIN_RUNWAY_ATR", 1.8)
    # Require entry refinement (reclaim / displacement / impulse) unless the
    # market is clearly in expansion. Set false to soften the filter.
    require_entry_refinement: bool = _env_bool("REQUIRE_ENTRY_REFINEMENT", True)
    # If true, break-even only engages once displacement after TP1 confirms.
    # Otherwise BE engages the moment TP1 is touched (legacy behaviour).
    smart_breakeven: bool = _env_bool("SMART_BREAKEVEN", True)

    # --- Trade lifecycle ---
    # When TP1 is hit, move the stop to entry (break-even).
    enable_breakeven_after_tp1: bool = _env_bool("ENABLE_BREAKEVEN_AFTER_TP1", True)
    # While IN_TRADE, trail the stop by N * ATR (computed off entry-TF ATR).
    enable_atr_trailing: bool = _env_bool("ENABLE_ATR_TRAILING", True)
    atr_trailing_multiplier: float = _env_float("ATR_TRAILING_MULTIPLIER", 2.0)

    # --- HTTP / Networking ---
    http_timeout_seconds: float = _env_float("HTTP_TIMEOUT_SECONDS", 20.0)

    # --- Apex futures additions ------------------------------------- #
    # Confluence tier weights (Section 1 + Fix A in master prompt)
    confluence_tier1_pts: int = _env_int("CONFLUENCE_TIER1_PTS", 3)
    confluence_tier2_pts: int = _env_int("CONFLUENCE_TIER2_PTS", 2)
    confluence_tier3_pts: int = _env_int("CONFLUENCE_TIER3_PTS", 1)
    min_confluence_points: int = _env_int("MIN_CONFLUENCE_POINTS", 12)
    min_confluence_tier1: int = _env_int("MIN_CONFLUENCE_TIER1", 2)

    # Regime weighted multi-TF vote (Fix B). Score per regime label.
    min_regime_vote: float = _env_float("MIN_REGIME_VOTE", -2.0)

    # Volume / squeeze gates (Section 1 indicators 3 + 5)
    breakout_min_rvol: float = _env_float("BREAKOUT_MIN_RVOL", 1.5)
    thin_volume_rvol: float = _env_float("THIN_VOLUME_RVOL", 0.7)
    sweep_rvol_confirm: float = _env_float("SWEEP_RVOL_CONFIRM", 2.0)
    block_on_entry_tf_squeeze: bool = _env_bool("BLOCK_ON_ENTRY_TF_SQUEEZE", True)

    # MFI extreme blocks (Section 1 indicator 7)
    mfi_overbought: float = _env_float("MFI_OVERBOUGHT", 80.0)
    mfi_oversold: float = _env_float("MFI_OVERSOLD", 20.0)

    # Supertrend SL alternative (Section 1 indicator 4)
    use_supertrend_sl: bool = _env_bool("USE_SUPERTREND_SL", True)
    min_sl_atr_units: float = _env_float("MIN_SL_ATR_UNITS", 0.3)

    # RR ladder (Section 4)
    rr_tp1: float = _env_float("RR_TP1", 3.0)
    rr_tp2: float = _env_float("RR_TP2", 5.0)
    rr_tp3: float = _env_float("RR_TP3", 8.0)

    # Session-open and news guards (Section 4 RR-4 / RR-5 / RR-6)
    session_open_blackout_minutes: int = _env_int("SESSION_OPEN_BLACKOUT_MIN", 5)
    block_on_session_open: bool = _env_bool("BLOCK_ON_SESSION_OPEN", True)
    news_window_minutes: int = _env_int("NEWS_WINDOW_MIN", 15)
    news_event_iso_times: List[str] = field(
        default_factory=lambda: _env_list("NEWS_EVENT_ISO_TIMES", [])
    )
    daily_loss_halt_pct: float = _env_float("DAILY_LOSS_HALT_PCT", 2.0)
    enable_daily_loss_halt: bool = _env_bool("ENABLE_DAILY_LOSS_HALT", True)

    # Manipulation veto strictness (Fix E)
    manipulation_hard_veto_confidence: float = _env_float(
        "MANIPULATION_HARD_VETO_CONFIDENCE", 0.90
    )


settings = Settings()
