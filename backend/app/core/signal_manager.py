"""
Signal manager — persistence, lifecycle tracking and alerts.

Owns the rules for:
  * Persisting a newly generated signal (with dedupe cooldown).
  * Tracking active signals: **entry must trade at the signal entry price**
    before any TP/SL resolution counts. After fill, bars are walked in time
    order; if SL and TP both touch the same candle, **SL wins** (conservative).
  * Resolving to HIT_TP1 / HIT_TP2 / HIT_SL / EXPIRED with optional
    **hold_duration_seconds**, **exit_price** (signal level), and **pnl_usd**
    (position_size * price move minus configured fee bps on entry notional).
  * Broadcasting state changes to dashboards.
  * Forwarding alerts to Telegram / Discord / Slack webhooks (best-effort).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import httpx
import pandas as pd
from sqlalchemy import select

from ..config import settings
from ..data.exchange import TF_SECONDS, market_data, normalize_tf
from ..models.database import SessionLocal
from ..analysis.indicators import atr as compute_atr_series
from ..models.signal import (
    Signal,
    SignalDirection,
    SignalStatus,
    find_recent_signal_for_symbol,
    list_active_signals,
    open_statuses,
)
from ..utils.logger import get_logger
from .broadcast import broadcaster
from .signal_engine import GeneratedSignal
from .slack_notify import (
    post_slack_signal_payload,
    slack_payload_in_trade,
    slack_payload_new_signal,
    slack_payload_tp1_hit,
    slack_payload_trade_closed,
)

log = get_logger("apex.signal_manager")


def _expiry_for_timeframe(tf: str) -> timedelta:
    """Auto-expire signals after ~24 bars on their entry TF."""
    minutes_map = {
        "1m": 1, "3m": 3, "5m": 5, "15m": 15, "30m": 30,
        "1h": 60, "2h": 120, "4h": 240, "6h": 360, "12h": 720,
        "1d": 1440, "1w": 10080,
    }
    base = minutes_map.get(normalize_tf(tf), 60)
    return timedelta(minutes=base * 24)


def _seconds_for_tf(tf: str) -> int:
    return max(60, int(TF_SECONDS.get(normalize_tf(tf), 3600)))


def _as_utc_aware(dt: datetime) -> datetime:
    """SQLite / some drivers return naive UTC datetimes — always compare as aware."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _bars_to_fetch(created_at: datetime, tf: str) -> int:
    """Enough closed candles to cover signal lifetime (capped for exchanges)."""
    now = datetime.now(timezone.utc)
    sec = _seconds_for_tf(tf)
    created = _as_utc_aware(created_at)
    bars = int((now - created).total_seconds() / sec) + 50
    return max(120, min(1500, bars))


def _to_pd_utc(dt: datetime) -> pd.Timestamp:
    ts = pd.Timestamp(dt)
    if ts.tzinfo is None:
        return ts.tz_localize("UTC")
    return ts.tz_convert("UTC")


@dataclass
class PathResult:
    entry_filled_at: Optional[pd.Timestamp]
    close_status: Optional[SignalStatus]
    exit_price: Optional[float]
    close_bar_ts: Optional[pd.Timestamp]
    tp1_hit_at: Optional[pd.Timestamp] = None      # timestamp at which TP1 was first touched
    current_stop: Optional[float] = None           # last stop value (after BE / trailing)
    breakeven_active: bool = False
    trailing_active: bool = False


def _simulate_price_path(
    df: pd.DataFrame,
    direction: SignalDirection,
    entry: float,
    stop_loss: float,
    tp1: float,
    tp2: float,
    atr_series: Optional[pd.Series] = None,
    enable_breakeven: bool = True,
    enable_trailing: bool = True,
    trailing_mult: float = 2.0,
    smart_breakeven: bool = True,
) -> PathResult:
    """
    Walk candles in chronological order.

    * Entry fill: LONG when ``low <= entry``; SHORT when ``high >= entry``.
    * After fill, same bar can resolve TP/SL using wicks. If both touch,
      **stop loss is assumed first** (conservative intrabar ordering).
    * After TP1 touches, optionally move stop to entry (break-even). When
      ``smart_breakeven=True`` the BE move waits for **a confirming close
      beyond TP1 in the trade direction** instead of triggering on the wick —
      this avoids the classic "TP1 wick → BE stop-out" trap. Trailing then
      tightens the stop by ``trailing_mult * ATR`` from the running MFE.
    * Exit prices are always the **signal** SL / TP prices when those levels
      are touched (not intra-bar mid prices).
    """
    entry_filled_at: Optional[pd.Timestamp] = None
    tp1_hit_at: Optional[pd.Timestamp] = None
    current_stop = float(stop_loss)
    be_active = False
    trail_active = False
    running_extreme: Optional[float] = None
    be_pending = False  # waiting for a confirming close past TP1 when smart_breakeven

    for ts, row in df.iterrows():
        hi = float(row["high"])
        lo = float(row["low"])
        cl = float(row["close"])

        if entry_filled_at is None:
            if direction == SignalDirection.LONG and lo <= entry:
                entry_filled_at = ts
            elif direction == SignalDirection.SHORT and hi >= entry:
                entry_filled_at = ts
            else:
                continue

        # Smart BE confirmation: a closed bar past TP1 (LONG: close >= TP1)
        # promotes the BE/trailing state we marked pending on the wick bar.
        if be_pending:
            if direction == SignalDirection.LONG and cl >= tp1:
                if enable_breakeven:
                    current_stop = max(current_stop, float(entry))
                    be_active = True
                if enable_trailing:
                    trail_active = True
                be_pending = False
            elif direction == SignalDirection.SHORT and cl <= tp1:
                if enable_breakeven:
                    current_stop = min(current_stop, float(entry))
                    be_active = True
                if enable_trailing:
                    trail_active = True
                be_pending = False

        # Trailing-stop update *before* hit-detection for this bar:
        # the trail follows the prior bar's extreme.
        if direction == SignalDirection.LONG:
            running_extreme = max(running_extreme, hi) if running_extreme is not None else hi
            if trail_active and atr_series is not None:
                try:
                    atr_val = float(atr_series.loc[ts])
                except (KeyError, ValueError):
                    atr_val = float(atr_series.iloc[-1])
                if atr_val and atr_val > 0:
                    candidate = running_extreme - trailing_mult * atr_val
                    current_stop = max(current_stop, candidate)

            if lo <= current_stop:
                return PathResult(
                    entry_filled_at, SignalStatus.HIT_SL, float(current_stop), ts,
                    tp1_hit_at=tp1_hit_at, current_stop=current_stop,
                    breakeven_active=be_active, trailing_active=trail_active,
                )
            if hi >= tp2:
                return PathResult(
                    entry_filled_at, SignalStatus.HIT_TP2, float(tp2), ts,
                    tp1_hit_at=tp1_hit_at, current_stop=current_stop,
                    breakeven_active=be_active, trailing_active=trail_active,
                )
            if hi >= tp1 and tp1_hit_at is None:
                tp1_hit_at = ts
                if smart_breakeven:
                    if cl >= tp1:
                        if enable_breakeven:
                            current_stop = max(current_stop, float(entry))
                            be_active = True
                        if enable_trailing:
                            trail_active = True
                    else:
                        be_pending = True
                else:
                    if enable_breakeven:
                        current_stop = max(current_stop, float(entry))
                        be_active = True
                    if enable_trailing:
                        trail_active = True
        else:
            running_extreme = min(running_extreme, lo) if running_extreme is not None else lo
            if trail_active and atr_series is not None:
                try:
                    atr_val = float(atr_series.loc[ts])
                except (KeyError, ValueError):
                    atr_val = float(atr_series.iloc[-1])
                if atr_val and atr_val > 0:
                    candidate = running_extreme + trailing_mult * atr_val
                    current_stop = min(current_stop, candidate)

            if hi >= current_stop:
                return PathResult(
                    entry_filled_at, SignalStatus.HIT_SL, float(current_stop), ts,
                    tp1_hit_at=tp1_hit_at, current_stop=current_stop,
                    breakeven_active=be_active, trailing_active=trail_active,
                )
            if lo <= tp2:
                return PathResult(
                    entry_filled_at, SignalStatus.HIT_TP2, float(tp2), ts,
                    tp1_hit_at=tp1_hit_at, current_stop=current_stop,
                    breakeven_active=be_active, trailing_active=trail_active,
                )
            if lo <= tp1 and tp1_hit_at is None:
                tp1_hit_at = ts
                if smart_breakeven:
                    if cl <= tp1:
                        if enable_breakeven:
                            current_stop = min(current_stop, float(entry))
                            be_active = True
                        if enable_trailing:
                            trail_active = True
                    else:
                        be_pending = True
                else:
                    if enable_breakeven:
                        current_stop = min(current_stop, float(entry))
                        be_active = True
                    if enable_trailing:
                        trail_active = True

    return PathResult(
        entry_filled_at, None, None, None,
        tp1_hit_at=tp1_hit_at, current_stop=current_stop,
        breakeven_active=be_active, trailing_active=trail_active,
    )


def _fee_usd(qty: float, entry: float) -> float:
    if qty <= 0 or settings.fee_round_trip_bps <= 0:
        return 0.0
    return abs(qty) * abs(entry) * (settings.fee_round_trip_bps / 10_000.0)


def _realized_pnl_usd(sig: Signal, exit_price: float) -> float:
    qty = float(sig.position_size or 0.0)
    if qty <= 0:
        return 0.0
    if sig.direction == SignalDirection.LONG:
        gross = qty * (exit_price - float(sig.entry))
    else:
        gross = qty * (float(sig.entry) - exit_price)
    return gross - _fee_usd(qty, float(sig.entry))


def _pnl_pct_from_exit(direction: SignalDirection, entry: float, exit_price: float) -> float:
    if entry == 0:
        return 0.0
    if direction == SignalDirection.LONG:
        return (exit_price - entry) / entry * 100.0
    return (entry - exit_price) / entry * 100.0


def _hold_seconds(entry_ts: datetime, close_ts: datetime) -> float:
    e = _as_utc_aware(entry_ts)
    c = _as_utc_aware(close_ts)
    return max(0.0, (c - e).total_seconds())


async def persist_signal(generated: GeneratedSignal) -> Optional[Signal]:
    """Persist a generated signal if no duplicate exists within the cooldown."""
    async with SessionLocal() as session:
        since = datetime.now(timezone.utc) - timedelta(seconds=settings.signal_cooldown_seconds)
        existing = await find_recent_signal_for_symbol(session, generated.symbol, generated.direction, since)
        if existing is not None:
            log.debug("Skip %s %s — cooldown active (last %s)", generated.symbol, generated.direction, existing.created_at)
            return None

        actives = await list_active_signals(session)
        if len(actives) >= settings.max_active_signals:
            log.debug("Skip %s — max active signals reached (%d)", generated.symbol, len(actives))
            return None

        sig = Signal(
            symbol=generated.symbol,
            exchange=settings.primary_exchange,
            direction=generated.direction,
            timeframe=generated.timeframe,
            status=SignalStatus.WAITING,
            entry=generated.plan.entry,
            stop_loss=generated.plan.stop_loss,
            original_stop_loss=generated.plan.stop_loss,
            take_profit_1=generated.plan.take_profit_1,
            take_profit_2=generated.plan.take_profit_2,
            rr=generated.plan.rr,
            confidence=generated.confidence,
            position_size=generated.plan.position_size,
            last_price=generated.plan.entry,
            entry_filled=False,
            entry_filled_at=None,
            tp1_hit_at=None,
            breakeven_active=False,
            trailing_active=False,
            exit_price=None,
            hold_duration_seconds=None,
            pnl_usd=None,
            setup_grade=getattr(generated, "setup_grade", "") or "",
            market_regime=getattr(generated, "market_regime", "") or "",
            session=getattr(generated, "session", "") or "",
            pd_location=getattr(generated, "pd_location", "") or "",
            btc_alignment=getattr(generated, "btc_alignment", "") or "",
            fakeout_risk=getattr(generated, "fakeout_risk", "") or "",
            execution_quality=float(getattr(generated, "execution_quality", 0.0) or 0.0),
            location_score=float(getattr(generated, "location_score", 0.0) or 0.0),
            asymmetry_ratio=float(getattr(generated, "asymmetry_ratio", 0.0) or 0.0),
            delivery_phase=getattr(generated, "delivery_phase", "") or "",
            trend_stage=getattr(generated, "trend_stage", "") or "",
            setup_reason=generated.setup_reason,
            confluences=generated.confluences,
            ai_summary=generated.ai.summary if generated.ai else "",
            ai_payload=generated.ai.as_dict() if generated.ai else {},
            indicators=generated.indicators,
            timeframes=generated.timeframes,
            extras={
                **generated.extras,
                "apex": {
                    "rvol": generated.rvol,
                    "mfi": generated.mfi,
                    "mfi_divergence": generated.mfi_divergence,
                    "squeeze_state": generated.squeeze_state,
                    "avwap_levels": generated.avwap_levels,
                    "vwap_band_position": generated.vwap_band_position,
                    "oi_roc_fast": generated.oi_roc_fast,
                    "oi_roc_slow": generated.oi_roc_slow,
                    "btc_correlation_24h": generated.btc_correlation_24h,
                    "regime_vote_score": generated.regime_vote_score,
                    "confluence_breakdown": generated.confluence_breakdown,
                    "tp1": generated.plan.take_profit_1,
                    "tp2": generated.plan.take_profit_2,
                    "tp3": generated.plan.take_profit_3,
                    "rr_at_tp1": generated.rr_at_tp1,
                    "rr_at_tp2": generated.rr_at_tp2,
                    "rr_at_tp3": generated.rr_at_tp3,
                    "sl_source": generated.plan.sl_source,
                    "session_pnl_guard": generated.session_pnl_guard,
                    "flags": generated.flags,
                },
            },
        )
        session.add(sig)
        await session.commit()
        await session.refresh(sig)

    await broadcaster.publish("signal.created", sig.to_dict())
    await _send_alerts(sig)
    return sig


async def update_active_signals() -> None:
    """
    Re-price every active signal and resolve hits / expirations.

    Uses enough OHLCV history since ``created_at`` to replay whether the
    **entry** traded first, then whether **signal** TP/SL prices were touched.
    """
    slack_payloads: list[dict] = []
    async with SessionLocal() as session:
        actives = await list_active_signals(session)
        if not actives:
            return

        now = datetime.now(timezone.utc)
        for sig in actives:
            prev_entry_filled = bool(sig.entry_filled)
            prev_tp1_hit_at = sig.tp1_hit_at
            limit = _bars_to_fetch(sig.created_at, sig.timeframe)
            df = await market_data.fetch_ohlcv(sig.symbol, timeframe=sig.timeframe, limit=limit)
            if df is None or df.empty:
                continue

            start = _to_pd_utc(sig.created_at)
            hist = df[df.index >= start].sort_index()
            if hist.empty:
                continue

            atr_series = compute_atr_series(hist, 14) if len(hist) >= 15 else None
            path = _simulate_price_path(
                hist,
                sig.direction,
                float(sig.entry),
                float(sig.original_stop_loss or sig.stop_loss),
                float(sig.take_profit_1),
                float(sig.take_profit_2),
                atr_series=atr_series,
                enable_breakeven=settings.enable_breakeven_after_tp1,
                enable_trailing=settings.enable_atr_trailing,
                trailing_mult=settings.atr_trailing_multiplier,
                smart_breakeven=settings.smart_breakeven,
            )

            last_close = float(df["close"].iloc[-1])
            sig.last_price = last_close
            sig.updated_at = now

            if path.entry_filled_at is not None:
                sig.entry_filled = True
                sig.entry_filled_at = _as_utc_aware(path.entry_filled_at.to_pydatetime())
                if sig.direction == SignalDirection.LONG:
                    sig.pnl_pct = (last_close - float(sig.entry)) / float(sig.entry) * 100.0
                else:
                    sig.pnl_pct = (float(sig.entry) - last_close) / float(sig.entry) * 100.0
                if sig.status == SignalStatus.WAITING:
                    sig.status = SignalStatus.IN_TRADE
            else:
                sig.entry_filled = False
                sig.entry_filled_at = None
                sig.pnl_pct = 0.0
                # Ensure WAITING status (was set on persist; in case of legacy rows)
                if sig.status not in {SignalStatus.WAITING, SignalStatus.EXPIRED, SignalStatus.CANCELLED}:
                    sig.status = SignalStatus.WAITING

            if path.tp1_hit_at is not None:
                sig.tp1_hit_at = _as_utc_aware(path.tp1_hit_at.to_pydatetime())
            sig.breakeven_active = bool(path.breakeven_active)
            sig.trailing_active = bool(path.trailing_active)
            if path.current_stop is not None:
                sig.stop_loss = float(path.current_stop)

            if settings.slack_signal_webhook_url:
                if path.entry_filled_at is not None and not prev_entry_filled:
                    slack_payloads.append(slack_payload_in_trade(sig))
                if path.tp1_hit_at is not None and prev_tp1_hit_at is None:
                    slack_payloads.append(slack_payload_tp1_hit(sig))

            new_status: Optional[SignalStatus] = None
            if path.close_status is not None:
                new_status = path.close_status
            elif now - _as_utc_aware(sig.created_at) > _expiry_for_timeframe(sig.timeframe):
                # If the entry was never filled, mark CANCELLED (waiting timeout)
                if not sig.entry_filled:
                    new_status = SignalStatus.CANCELLED
                else:
                    new_status = SignalStatus.EXPIRED

            if new_status is not None:
                sig.status = new_status
                sig.closed_at = now
                if new_status in {SignalStatus.EXPIRED, SignalStatus.CANCELLED}:
                    sig.exit_price = None
                    sig.pnl_usd = None
                    if path.entry_filled_at is None:
                        sig.hold_duration_seconds = None
                    elif path.close_bar_ts is None:
                        sig.hold_duration_seconds = round(
                            _hold_seconds(
                                _as_utc_aware(path.entry_filled_at.to_pydatetime()),
                                now,
                            ),
                            3,
                        )
                    if path.exit_price is not None:
                        sig.exit_price = float(path.exit_price)
                        sig.pnl_usd = round(_realized_pnl_usd(sig, float(path.exit_price)), 4)
                        sig.pnl_pct = round(
                            _pnl_pct_from_exit(sig.direction, float(sig.entry), float(path.exit_price)), 4
                        )
                else:
                    assert path.exit_price is not None and path.close_bar_ts is not None
                    sig.exit_price = float(path.exit_price)
                    sig.pnl_usd = round(_realized_pnl_usd(sig, float(path.exit_price)), 4)
                    sig.pnl_pct = round(
                        _pnl_pct_from_exit(sig.direction, float(sig.entry), float(path.exit_price)), 4
                    )
                    assert path.entry_filled_at is not None
                    sig.hold_duration_seconds = round(
                        _hold_seconds(
                            _as_utc_aware(path.entry_filled_at.to_pydatetime()),
                            _as_utc_aware(path.close_bar_ts.to_pydatetime()),
                        ),
                        3,
                    )

                if settings.slack_signal_webhook_url:
                    slack_payloads.append(slack_payload_trade_closed(sig, new_status))

                await session.flush()
                await broadcaster.publish("signal.closed", sig.to_dict())
            else:
                await session.flush()
                await broadcaster.publish("signal.update", {
                    "id": sig.id,
                    "status": sig.status.value if hasattr(sig.status, "value") else str(sig.status),
                    "last_price": sig.last_price,
                    "pnl_pct": round(sig.pnl_pct, 4),
                    "entry_filled": sig.entry_filled,
                    "entry_filled_at": sig.entry_filled_at.isoformat() if sig.entry_filled_at else None,
                    "tp1_hit_at": sig.tp1_hit_at.isoformat() if sig.tp1_hit_at else None,
                    "stop_loss": sig.stop_loss,
                    "breakeven_active": sig.breakeven_active,
                    "trailing_active": sig.trailing_active,
                    "updated_at": sig.updated_at.isoformat(),
                })

        await session.commit()

    if slack_payloads:
        await asyncio.gather(
            *[post_slack_signal_payload(p) for p in slack_payloads],
            return_exceptions=True,
        )


# ----------------------------------------------------------------- #
# Alerts
# ----------------------------------------------------------------- #
async def _send_alerts(sig: Signal) -> None:
    grade = sig.setup_grade or "—"
    regime = sig.market_regime or "—"
    sess = sig.session or "—"
    msg = (
        f"*APEX SIGNAL* [{grade}]  ({sig.confidence:.1f}%)\n"
        f"`{sig.symbol}`  *{sig.direction.value}*  [{sig.timeframe}]\n"
        f"Entry: `{sig.entry}`\n"
        f"SL: `{sig.stop_loss}`\n"
        f"TP1: `{sig.take_profit_1}` · TP2: `{sig.take_profit_2}`\n"
        f"RR: `1:{sig.rr:.2f}`\n"
        f"Regime: `{regime}`  Session: `{sess}`\n"
        f"\n{sig.setup_reason}"
    )
    tasks = []
    if settings.telegram_bot_token and settings.telegram_chat_id:
        tasks.append(_send_telegram(msg))
    if settings.discord_webhook_url:
        tasks.append(_send_discord(msg))
    if settings.slack_signal_webhook_url:
        tasks.append(post_slack_signal_payload(slack_payload_new_signal(sig)))
    if tasks:
        try:
            await asyncio.gather(*tasks, return_exceptions=True)
        except Exception as exc:  # pragma: no cover
            log.debug("alert dispatch error: %s", exc)


async def _send_telegram(msg: str) -> None:
    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    async with httpx.AsyncClient(timeout=10) as client:
        await client.post(url, json={
            "chat_id": settings.telegram_chat_id,
            "text": msg,
            "parse_mode": "Markdown",
        })


async def _send_discord(msg: str) -> None:
    async with httpx.AsyncClient(timeout=10) as client:
        await client.post(settings.discord_webhook_url, json={"content": msg})


# ----------------------------------------------------------------- #
# Stats helpers
# ----------------------------------------------------------------- #
async def compute_stats() -> Dict[str, Any]:
    async with SessionLocal() as session:
        res = await session.execute(select(Signal))
        sigs = list(res.scalars().all())
    total = len(sigs)
    open_set = set(open_statuses())
    waiting = sum(1 for s in sigs if s.status == SignalStatus.WAITING)
    in_trade = sum(1 for s in sigs if s.status in {SignalStatus.ACTIVE, SignalStatus.IN_TRADE})
    active = waiting + in_trade  # backward-compatible total of "open" signals
    tp1 = sum(1 for s in sigs if s.status == SignalStatus.HIT_TP1)
    tp2 = sum(1 for s in sigs if s.status == SignalStatus.HIT_TP2)
    sl = sum(1 for s in sigs if s.status == SignalStatus.HIT_SL)
    expired = sum(1 for s in sigs if s.status == SignalStatus.EXPIRED)
    cancelled = sum(1 for s in sigs if s.status == SignalStatus.CANCELLED)
    closed_with_winloss = tp1 + tp2 + sl
    win_rate = ((tp1 + tp2) / closed_with_winloss * 100.0) if closed_with_winloss else 0.0
    avg_conf = sum(s.confidence for s in sigs) / total if total else 0.0
    avg_rr = sum(s.rr for s in sigs) / total if total else 0.0
    by_symbol: Dict[str, int] = {}
    by_grade: Dict[str, int] = {}
    for s in sigs:
        by_symbol[s.symbol] = by_symbol.get(s.symbol, 0) + 1
        g = (s.setup_grade or "").upper()
        if g:
            by_grade[g] = by_grade.get(g, 0) + 1
    top_symbols = sorted(by_symbol.items(), key=lambda x: x[1], reverse=True)[:10]

    realized = [s for s in sigs if s.pnl_usd is not None]
    total_realized_usd = sum(float(s.pnl_usd) for s in realized)
    avg_realized_usd = (total_realized_usd / len(realized)) if realized else 0.0

    return {
        "total": total,
        "waiting": waiting,
        "in_trade": in_trade,
        "active": active,
        "hit_tp1": tp1,
        "hit_tp2": tp2,
        "hit_sl": sl,
        "expired": expired,
        "cancelled": cancelled,
        "win_rate": round(win_rate, 2),
        "avg_confidence": round(avg_conf, 2),
        "avg_rr": round(avg_rr, 2),
        "top_symbols": top_symbols,
        "by_grade": by_grade,
        "realized_trades": len(realized),
        "total_realized_pnl_usd": round(total_realized_usd, 2),
        "avg_realized_pnl_usd": round(avg_realized_usd, 2),
    }
