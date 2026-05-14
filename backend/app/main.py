"""
Apex Signal Engine — FastAPI application entrypoint.

Boots the database, starts the AI client / market data layer, mounts the REST
and WebSocket APIs, and launches the async market scanner as a background
task. Designed to run with `uvicorn app.main:app`.
"""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .ai.ai_analyst import ai_analyst
from .api.routes import router as rest_router
from .api.ws import router as ws_router
from .config import settings
from .core.scanner import scanner
from .data.exchange import market_data
from .models.database import init_db
from .utils.logger import get_logger, setup_logging

log = get_logger("apex.main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging("DEBUG" if settings.debug else "INFO")
    log.info("Booting %s", settings.app_name)
    await init_db()
    await market_data.start()
    await ai_analyst.start()
    await scanner.start()
    log.info("%s ready on %s:%d", settings.app_name, settings.host, settings.port)
    try:
        yield
    finally:
        log.info("Shutting down…")
        await scanner.stop()
        await ai_analyst.close()
        await market_data.close()


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description=(
        "Institutional-grade AI crypto signal engine. "
        "Multi-exchange scanning, multi-timeframe confluence, SMC/ICT, "
        "AI sanity-check, and 1:3+ RR risk-managed trade plans."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(rest_router, prefix="/api")
app.include_router(ws_router)


@app.get("/")
async def root() -> dict:
    return {
        "name": settings.app_name,
        "version": "0.1.0",
        "endpoints": {
            "docs": "/docs",
            "websocket": "/ws",
            "status": "/api/status",
            "signals": "/api/signals",
            "active": "/api/signals/active",
            "analyze": "/api/analyze/{symbol}",
            "backtest": "/api/backtest/{symbol}",
            "backtest_portfolio": "/api/backtest/portfolio?symbols=BTC/USDT,ETH/USDT",
            "stats": "/api/stats",
        },
    }
