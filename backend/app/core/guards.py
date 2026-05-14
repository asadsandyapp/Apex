"""
Pre-trade timing and risk guards (Section 4 of master prompt).

Three guards, each returning a (blocked: bool, reason: str) tuple:

  * ``session_open_guard``   — no new entries inside the first N minutes
                                of London (08:00 UTC) or New York (13:30 UTC)
                                sessions.
  * ``news_window_guard``    — no new entries within ±N minutes of a
                                scheduled event listed in
                                ``settings.news_event_iso_times``.
  * ``daily_loss_guard``     — halt publication when realised session
                                PnL ≤ −``settings.daily_loss_halt_pct``.

The daily-loss guard reads from the SQLAlchemy session.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Iterable, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import settings
from ..models.signal import Signal


@dataclass
class GuardResult:
    blocked: bool
    reason: str
    flag: Optional[str] = None


_LONDON_OPEN = time(8, 0)
_NEW_YORK_OPEN = time(13, 30)


def _within_minutes(now: datetime, open_t: time, minutes: int) -> bool:
    open_dt = now.replace(hour=open_t.hour, minute=open_t.minute, second=0, microsecond=0)
    delta = (now - open_dt).total_seconds()
    return 0 <= delta < minutes * 60


def session_open_guard(now: Optional[datetime] = None) -> GuardResult:
    """RR-4 — first N minutes of any major session open is manipulation/stop-hunt
    territory. Suppress new signals; the engine should re-evaluate on the next
    scan tick after the blackout window."""
    if not settings.block_on_session_open:
        return GuardResult(False, "session-open guard disabled")
    now = now or datetime.now(timezone.utc)
    minutes = settings.session_open_blackout_minutes
    if minutes <= 0:
        return GuardResult(False, "blackout=0")
    if _within_minutes(now, _LONDON_OPEN, minutes):
        return GuardResult(
            True,
            f"London open blackout (first {minutes}m) — defer entry",
            flag="session_open_block",
        )
    if _within_minutes(now, _NEW_YORK_OPEN, minutes):
        return GuardResult(
            True,
            f"NY open blackout (first {minutes}m) — defer entry",
            flag="session_open_block",
        )
    return GuardResult(False, "outside session-open blackout")


def _parse_iso(times: Iterable[str]) -> Iterable[datetime]:
    for raw in times:
        raw = (raw or "").strip()
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        yield dt


def news_window_guard(now: Optional[datetime] = None) -> GuardResult:
    """RR-5 — ±N minutes around any scheduled high-impact event."""
    now = now or datetime.now(timezone.utc)
    minutes = settings.news_window_minutes
    if minutes <= 0 or not settings.news_event_iso_times:
        return GuardResult(False, "news window guard inactive")
    window = timedelta(minutes=minutes)
    for evt in _parse_iso(settings.news_event_iso_times):
        if abs((evt - now).total_seconds()) <= window.total_seconds():
            return GuardResult(
                True,
                f"news event {evt.isoformat()} within ±{minutes}m — suppress",
                flag="news_window_block",
            )
    return GuardResult(False, "no near-term scheduled events")


async def daily_loss_guard(db: AsyncSession, now: Optional[datetime] = None) -> Tuple[GuardResult, float]:
    """
    RR-6 — halt new signal publication when cumulative closed-trade PnL %
    for the current UTC day reaches ``-settings.daily_loss_halt_pct``.

    Returns the guard result plus the current session PnL % so callers can
    surface it on the published signal even when not blocked.
    """
    if not settings.enable_daily_loss_halt:
        return GuardResult(False, "daily-loss guard disabled"), 0.0
    now = now or datetime.now(timezone.utc)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    q = select(func.coalesce(func.sum(Signal.pnl_usd), 0.0)).where(
        Signal.closed_at.is_not(None),
        Signal.closed_at >= day_start,
    )
    res = await db.execute(q)
    pnl_usd = float(res.scalar() or 0.0)
    equity = max(float(settings.account_equity_usd), 1.0)
    pnl_pct = (pnl_usd / equity) * 100.0
    if pnl_pct <= -abs(settings.daily_loss_halt_pct):
        return (
            GuardResult(
                True,
                f"session PnL {pnl_pct:+.2f}% ≤ −{settings.daily_loss_halt_pct:.2f}% — halt publishing",
                flag="session_loss_halt",
            ),
            pnl_pct,
        )
    return GuardResult(False, f"session PnL {pnl_pct:+.2f}% within budget"), pnl_pct
