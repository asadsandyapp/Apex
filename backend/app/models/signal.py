"""
Signal ORM model and helpers.

Stores every emitted signal plus its lifecycle status, so the dashboard can
render live trades, history, and win-rate analytics. Volatile payload fields
(indicator snapshot, AI verdict, multi-TF analysis) live in JSON columns to
keep the schema simple.
"""

from __future__ import annotations

import enum
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from sqlalchemy import JSON, Boolean, DateTime, Enum, Float, String, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from .database import Base


class SignalDirection(str, enum.Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class SignalStatus(str, enum.Enum):
    WAITING = "WAITING"        # signal published, price hasn't traded entry yet
    ACTIVE = "ACTIVE"          # legacy alias for IN_TRADE (kept for back-compat)
    IN_TRADE = "IN_TRADE"      # entry filled, exposure live
    HIT_TP1 = "HIT_TP1"
    HIT_TP2 = "HIT_TP2"
    HIT_SL = "HIT_SL"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


def open_statuses() -> List[SignalStatus]:
    return [SignalStatus.WAITING, SignalStatus.ACTIVE, SignalStatus.IN_TRADE]


class Signal(Base):
    __tablename__ = "signals"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    closed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    symbol: Mapped[str] = mapped_column(String(32), index=True)
    exchange: Mapped[str] = mapped_column(String(24), default="binance")
    direction: Mapped[SignalDirection] = mapped_column(Enum(SignalDirection))
    timeframe: Mapped[str] = mapped_column(String(8))
    status: Mapped[SignalStatus] = mapped_column(Enum(SignalStatus), default=SignalStatus.ACTIVE, index=True)

    entry: Mapped[float] = mapped_column(Float)
    stop_loss: Mapped[float] = mapped_column(Float)
    original_stop_loss: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    take_profit_1: Mapped[float] = mapped_column(Float)
    take_profit_2: Mapped[float] = mapped_column(Float)
    rr: Mapped[float] = mapped_column(Float)
    confidence: Mapped[float] = mapped_column(Float, index=True)
    position_size: Mapped[float] = mapped_column(Float, default=0.0)

    last_price: Mapped[float] = mapped_column(Float, default=0.0)
    pnl_pct: Mapped[float] = mapped_column(Float, default=0.0)

    # Lifecycle: TP/SL only count after the signal entry price is traded (touch).
    entry_filled: Mapped[bool] = mapped_column(Boolean, default=False)
    entry_filled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    tp1_hit_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    breakeven_active: Mapped[bool] = mapped_column(Boolean, default=False)
    trailing_active: Mapped[bool] = mapped_column(Boolean, default=False)
    exit_price: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    hold_duration_seconds: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    pnl_usd: Mapped[Optional[float]] = mapped_column(Float, nullable=True)

    # Institutional classification & context
    setup_grade: Mapped[str] = mapped_column(String(8), default="")
    market_regime: Mapped[str] = mapped_column(String(32), default="")
    session: Mapped[str] = mapped_column(String(24), default="")
    pd_location: Mapped[str] = mapped_column(String(16), default="")
    btc_alignment: Mapped[str] = mapped_column(String(24), default="")
    fakeout_risk: Mapped[str] = mapped_column(String(8), default="")

    # Elite-execution context
    execution_quality: Mapped[float] = mapped_column(Float, default=0.0)
    location_score: Mapped[float] = mapped_column(Float, default=0.0)
    asymmetry_ratio: Mapped[float] = mapped_column(Float, default=0.0)
    delivery_phase: Mapped[str] = mapped_column(String(16), default="")
    trend_stage: Mapped[str] = mapped_column(String(16), default="")

    setup_reason: Mapped[str] = mapped_column(String(2048), default="")
    confluences: Mapped[List[str]] = mapped_column(JSON, default=list)
    ai_summary: Mapped[str] = mapped_column(String(2048), default="")
    ai_payload: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    indicators: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    timeframes: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)
    extras: Mapped[Dict[str, Any]] = mapped_column(JSON, default=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
            "closed_at": self.closed_at.isoformat() if self.closed_at else None,
            "symbol": self.symbol,
            "exchange": self.exchange,
            "direction": self.direction.value if isinstance(self.direction, SignalDirection) else self.direction,
            "timeframe": self.timeframe,
            "status": self.status.value if isinstance(self.status, SignalStatus) else self.status,
            "entry": self.entry,
            "stop_loss": self.stop_loss,
            "original_stop_loss": self.original_stop_loss,
            "take_profit_1": self.take_profit_1,
            "take_profit_2": self.take_profit_2,
            "rr": self.rr,
            "confidence": self.confidence,
            "position_size": self.position_size,
            "last_price": self.last_price,
            "pnl_pct": self.pnl_pct,
            "entry_filled": bool(self.entry_filled),
            "entry_filled_at": self.entry_filled_at.isoformat() if self.entry_filled_at else None,
            "tp1_hit_at": self.tp1_hit_at.isoformat() if self.tp1_hit_at else None,
            "breakeven_active": bool(self.breakeven_active),
            "trailing_active": bool(self.trailing_active),
            "exit_price": self.exit_price,
            "hold_duration_seconds": self.hold_duration_seconds,
            "hold_duration_hours": (
                round(self.hold_duration_seconds / 3600.0, 4)
                if self.hold_duration_seconds is not None
                else None
            ),
            "pnl_usd": self.pnl_usd,
            "setup_grade": self.setup_grade,
            "market_regime": self.market_regime,
            "session": self.session,
            "pd_location": self.pd_location,
            "btc_alignment": self.btc_alignment,
            "fakeout_risk": self.fakeout_risk,
            "execution_quality": float(self.execution_quality or 0.0),
            "location_score": float(self.location_score or 0.0),
            "asymmetry_ratio": float(self.asymmetry_ratio or 0.0),
            "delivery_phase": self.delivery_phase,
            "trend_stage": self.trend_stage,
            "setup_reason": self.setup_reason,
            "confluences": self.confluences or [],
            "ai_summary": self.ai_summary,
            "ai_payload": self.ai_payload or {},
            "indicators": self.indicators or {},
            "timeframes": self.timeframes or {},
            "extras": self.extras or {},
        }


# ----------------------- repository helpers ------------------------ #
async def list_active_signals(session: AsyncSession) -> List[Signal]:
    res = await session.execute(
        select(Signal)
        .where(Signal.status.in_(open_statuses()))
        .order_by(Signal.created_at.desc())
    )
    return list(res.scalars().all())


async def list_recent_signals(session: AsyncSession, limit: int = 100) -> List[Signal]:
    res = await session.execute(select(Signal).order_by(Signal.created_at.desc()).limit(limit))
    return list(res.scalars().all())


async def find_recent_signal_for_symbol(
    session: AsyncSession, symbol: str, direction: SignalDirection, since: datetime
) -> Optional[Signal]:
    res = await session.execute(
        select(Signal)
        .where(Signal.symbol == symbol)
        .where(Signal.direction == direction)
        .where(Signal.created_at >= since)
        .order_by(Signal.created_at.desc())
        .limit(1)
    )
    return res.scalar_one_or_none()
