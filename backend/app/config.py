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


settings = Settings()
