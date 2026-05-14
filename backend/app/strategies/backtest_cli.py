"""
CLI entrypoint for walk-forward backtests.

Usage (from ``backend/`` with venv active)::

    python -m app.strategies.backtest_cli --symbols BTC/USDT,ETH/USDT \\
        --timeframes 5m,15m,1h,4h --anchor 1h --walk-forward 600 \\
        --anchor-step 2 --progress-every 25 --min-total-signals 200

Each loop iteration rebuilds all timeframes and runs the full ``generate_signal``
pipeline — large ``walk_forward`` × narrow ``anchor_step`` runs can take **many
minutes**. Use ``--anchor-step 2``–``4`` for exploratory runs; watch INFO logs.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv

        load_dotenv()
    except ImportError:
        pass


async def _run(args: argparse.Namespace) -> None:
    from app.config import settings
    from app.data.exchange import market_data
    from app.strategies.backtest import backtest, portfolio_backtest

    await market_data.start()
    try:
        symbols = [s.strip() for s in args.symbols.split(",") if s.strip()]
        tfs = [t.strip() for t in args.timeframes.split(",")] if args.timeframes else settings.scan_timeframes

        if len(symbols) == 1:
            out = await backtest(
                symbols[0],
                timeframes=tfs,
                anchor_timeframe=args.anchor,
                bars=args.bars,
                walk_forward=args.walk_forward,
                forward_bars=args.forward_bars,
                max_signals=args.max_signals,
                use_ai=args.use_ai,
                anchor_step=args.anchor_step,
                progress_every=args.progress_every,
            )
        else:
            out = await portfolio_backtest(
                symbols,
                timeframes=tfs,
                anchor_timeframe=args.anchor,
                bars=args.bars,
                walk_forward=args.walk_forward,
                forward_bars=args.forward_bars,
                max_signals_per_symbol=args.max_signals_per_symbol,
                min_total_signals=args.min_total_signals,
                anchor_step=args.anchor_step,
                progress_every=args.progress_every,
            )
        if args.json:
            json.dump(out, sys.stdout, indent=2)
            sys.stdout.write("\n")
        else:
            stats = out.get("stats") or {}
            print(json.dumps(stats, indent=2))
    finally:
        await market_data.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Apex walk-forward backtest (generate_signal pipeline)")
    p.add_argument("--symbols", default="BTC/USDT", help="Comma-separated ccxt symbols")
    p.add_argument("--timeframes", default="", help="Comma-separated TFs; default from SCAN_TIMEFRAMES")
    p.add_argument("--anchor", default="", help="Anchor TF for stepping (e.g. 1h, 4h); default coarsest ladder TF")
    p.add_argument("--bars", type=int, default=300, help="Warmup bars per TF")
    p.add_argument("--walk-forward", type=int, default=1200, dest="walk_forward")
    p.add_argument("--forward-bars", type=int, default=96, dest="forward_bars")
    p.add_argument("--max-signals", type=int, default=400, dest="max_signals")
    p.add_argument("--max-signals-per-symbol", type=int, default=120, dest="max_signals_per_symbol")
    p.add_argument("--min-total-signals", type=int, default=200, dest="min_total_signals")
    p.add_argument(
        "--anchor-step",
        type=int,
        default=2,
        dest="anchor_step",
        help="evaluate every Nth anchor bar (default 2 ≈ half the CPU of step 1; use 1 for full resolution)",
    )
    p.add_argument(
        "--progress-every",
        type=int,
        default=25,
        dest="progress_every",
        help="log progress every N loop iterations (0 disables)",
    )
    p.add_argument("--use-ai", action="store_true", dest="use_ai")
    p.add_argument("--json", action="store_true", help="Print full JSON (trades + stats)")
    args = p.parse_args()
    args.anchor = args.anchor or None
    args.timeframes = args.timeframes or ""
    if not logging.root.handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s | %(levelname)-7s | %(name)-28s | %(message)s",
        )
    _load_dotenv()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
