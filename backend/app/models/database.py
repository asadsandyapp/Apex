"""SQLAlchemy async database setup."""

from __future__ import annotations

from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from ..config import settings


class Base(DeclarativeBase):
    pass


engine = create_async_engine(settings.database_url, echo=False, future=True)
SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


def _migrate_signals_schema_sqlite(sync_conn) -> None:
    """Add columns introduced after v0.1 for existing SQLite databases."""
    insp = inspect(sync_conn)
    if not insp.has_table("signals"):
        return
    existing = {c["name"] for c in insp.get_columns("signals")}
    additions: list[tuple[str, str]] = [
        # Lifecycle (v0.2)
        ("entry_filled", "INTEGER NOT NULL DEFAULT 0"),
        ("entry_filled_at", "DATETIME"),
        ("exit_price", "FLOAT"),
        ("hold_duration_seconds", "FLOAT"),
        ("pnl_usd", "FLOAT"),
        # Lifecycle (v0.3 — break-even / trailing)
        ("original_stop_loss", "FLOAT"),
        ("tp1_hit_at", "DATETIME"),
        ("breakeven_active", "INTEGER NOT NULL DEFAULT 0"),
        ("trailing_active", "INTEGER NOT NULL DEFAULT 0"),
        # Classification & context (v0.3)
        ("setup_grade", "VARCHAR(8) NOT NULL DEFAULT ''"),
        ("market_regime", "VARCHAR(32) NOT NULL DEFAULT ''"),
        ("session", "VARCHAR(24) NOT NULL DEFAULT ''"),
        ("pd_location", "VARCHAR(16) NOT NULL DEFAULT ''"),
        ("btc_alignment", "VARCHAR(24) NOT NULL DEFAULT ''"),
        ("fakeout_risk", "VARCHAR(8) NOT NULL DEFAULT ''"),
        # Elite execution (v0.4)
        ("execution_quality", "FLOAT NOT NULL DEFAULT 0.0"),
        ("location_score", "FLOAT NOT NULL DEFAULT 0.0"),
        ("asymmetry_ratio", "FLOAT NOT NULL DEFAULT 0.0"),
        ("delivery_phase", "VARCHAR(16) NOT NULL DEFAULT ''"),
        ("trend_stage", "VARCHAR(16) NOT NULL DEFAULT ''"),
    ]
    for name, ddl in additions:
        if name not in existing:
            sync_conn.execute(text(f"ALTER TABLE signals ADD COLUMN {name} {ddl}"))


async def init_db() -> None:
    from . import signal as _signal  # noqa: F401 — ensure mapping is registered

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        if settings.database_url.startswith("sqlite"):
            await conn.run_sync(_migrate_signals_schema_sqlite)


async def get_session() -> AsyncSession:
    return SessionLocal()
