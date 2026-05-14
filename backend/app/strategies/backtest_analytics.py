"""
Portfolio-level analytics for walk-forward backtest trade rows.

Pure functions over normalized trade dicts (see ``backtest.build_trade_row``).
"""

from __future__ import annotations

import math
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


def _safe_float(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def _group_stats(rows: List[Dict[str, Any]], key_fn) -> Dict[str, Dict[str, Any]]:
    buckets: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for r in rows:
        k = key_fn(r) or "unknown"
        buckets[str(k)].append(r)
    out: Dict[str, Dict[str, Any]] = {}
    for k, lst in buckets.items():
        closed = [x for x in lst if x.get("trade_status") not in ("OPEN", "CANCELLED")]
        wins = [x for x in closed if _safe_float(x.get("pnl_usd")) > 0]
        losses = [x for x in closed if _safe_float(x.get("pnl_usd")) < 0]
        pnl = sum(_safe_float(x.get("pnl_usd")) for x in closed)
        out[k] = {
            "trades": len(lst),
            "closed": len(closed),
            "win_rate": round(len(wins) / len(closed) * 100.0, 2) if closed else 0.0,
            "total_pnl_usd": round(pnl, 2),
            "expectancy_r": round(
                sum(_safe_float(x.get("pnl_r")) for x in closed) / len(closed), 4
            )
            if closed
            else 0.0,
        }
    return out


def _max_consecutive_losses(pnls: List[float]) -> int:
    m, cur = 0, 0
    for p in pnls:
        if p < 0:
            cur += 1
            m = max(m, cur)
        else:
            cur = 0
    return m


def _max_consecutive_wins(pnls: List[float]) -> int:
    m, cur = 0, 0
    for p in pnls:
        if p > 0:
            cur += 1
            m = max(m, cur)
        else:
            cur = 0
    return m


def _sharpe_sortino(returns: List[float]) -> Tuple[float, float]:
    if len(returns) < 2:
        return 0.0, 0.0
    m = sum(returns) / len(returns)
    var = sum((x - m) ** 2 for x in returns) / (len(returns) - 1)
    std = math.sqrt(var) if var > 0 else 0.0
    sharpe = (m / std * math.sqrt(len(returns))) if std > 1e-12 else 0.0
    downs = [x for x in returns if x < 0]
    if len(downs) < 2:
        sortino = sharpe
    else:
        dm = sum(downs) / len(downs)
        dvar = sum((x - dm) ** 2 for x in downs) / (len(downs) - 1)
        dstd = math.sqrt(dvar) if dvar > 0 else 0.0
        sortino = (m / dstd * math.sqrt(len(returns))) if dstd > 1e-12 else 0.0
    return round(sharpe, 3), round(sortino, 3)


def build_equity_series(
    trades: List[Dict[str, Any]],
    initial_equity: float = 100_000.0,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Chronological equity / drawdown / cumulative PnL from closed trades only.
    """
    closed = [
        t
        for t in sorted(trades, key=lambda x: x.get("closed_at") or x.get("opened_at") or "")
        if t.get("trade_status") not in ("OPEN", "CANCELLED") and t.get("closed_at")
    ]
    equity_pts: List[Dict[str, Any]] = []
    dd_pts: List[Dict[str, Any]] = []
    cum_pts: List[Dict[str, Any]] = []
    eq = float(initial_equity)
    peak = eq
    cum = 0.0
    if not closed:
        return [{"t": None, "equity": round(eq, 2)}], [], []
    equity_pts.append({"t": closed[0].get("opened_at"), "equity": round(eq, 2)})
    for t in closed:
        pnl = _safe_float(t.get("pnl_usd"))
        cum += pnl
        eq += pnl
        peak = max(peak, eq)
        dd = (peak - eq) / peak * 100.0 if peak > 0 else 0.0
        ts = t.get("closed_at") or t.get("opened_at")
        equity_pts.append({"t": ts, "equity": round(eq, 2), "trade_id": t.get("id")})
        dd_pts.append({"t": ts, "drawdown_pct": round(dd, 4), "trade_id": t.get("id")})
        cum_pts.append({"t": ts, "cumulative_pnl_usd": round(cum, 2), "trade_id": t.get("id")})
    return equity_pts, dd_pts, cum_pts


def monthly_returns(trades: List[Dict[str, Any]]) -> Dict[str, float]:
    """Aggregate closed PnL by YYYY-MM on exit time."""
    buckets: Dict[str, float] = defaultdict(float)
    for t in trades:
        if t.get("trade_status") in ("OPEN", "CANCELLED"):
            continue
        ts = t.get("closed_at")
        if not ts:
            continue
        key = str(ts)[:7] if isinstance(ts, str) else ts.strftime("%Y-%m") if isinstance(ts, datetime) else "unknown"
        buckets[key] += _safe_float(t.get("pnl_usd"))
    return {k: round(v, 2) for k, v in sorted(buckets.items())}


def rolling_expectancy(trades: List[Dict[str, Any]], window: int = 20) -> List[Dict[str, Any]]:
    closed = [
        t
        for t in sorted(trades, key=lambda x: x.get("closed_at") or "")
        if t.get("trade_status") not in ("OPEN", "CANCELLED") and t.get("closed_at")
    ]
    out: List[Dict[str, Any]] = []
    rs: List[float] = []
    for t in closed:
        rs.append(_safe_float(t.get("pnl_r")))
        if len(rs) >= window:
            chunk = rs[-window:]
            exp = sum(chunk) / len(chunk)
            out.append({"t": t.get("closed_at"), "expectancy_r": round(exp, 4), "window": window})
    return out


def compute_full_analytics(
    trades: List[Dict[str, Any]],
    initial_equity: float = 100_000.0,
) -> Dict[str, Any]:
    closed = [t for t in trades if t.get("trade_status") not in ("OPEN", "CANCELLED")]
    wins = [t for t in closed if _safe_float(t.get("pnl_usd")) > 0]
    losses = [t for t in closed if _safe_float(t.get("pnl_usd")) < 0]
    flat = [t for t in closed if _safe_float(t.get("pnl_usd")) == 0]
    open_cnt = len([t for t in trades if t.get("trade_status") == "OPEN"])

    gross_win = sum(_safe_float(t.get("pnl_usd")) for t in wins)
    gross_loss = abs(sum(_safe_float(t.get("pnl_usd")) for t in losses))
    profit_factor = (gross_win / gross_loss) if gross_loss > 1e-9 else (gross_win if gross_win > 0 else 0.0)

    expectancy_r = (
        sum(_safe_float(t.get("pnl_r")) for t in closed) / len(closed) if closed else 0.0
    )
    expectancy_usd = (
        sum(_safe_float(t.get("pnl_usd")) for t in closed) / len(closed) if closed else 0.0
    )

    rets = [_safe_float(t.get("pnl_usd")) for t in closed]
    sharpe, sortino = _sharpe_sortino(rets)

    equity_pts, dd_pts, cum_pts = build_equity_series(trades, initial_equity=initial_equity)
    eq_values = [p["equity"] for p in equity_pts if p.get("equity") is not None]
    max_dd_pct = max((p.get("drawdown_pct") or 0) for p in dd_pts) if dd_pts else 0.0

    # Calmar: annualized return / max DD — approximate with total return / max_dd
    final_eq = eq_values[-1] if eq_values else initial_equity
    total_ret_pct = (final_eq - initial_equity) / initial_equity * 100.0 if initial_equity else 0.0
    calmar = (total_ret_pct / max_dd_pct) if max_dd_pct > 1e-6 else 0.0

    durations = [_safe_float(t.get("duration_seconds")) for t in closed if t.get("duration_seconds")]
    avg_hold = sum(durations) / len(durations) if durations else 0.0

    pnls_usd = [_safe_float(t.get("pnl_usd")) for t in closed]
    consec_loss = _max_consecutive_losses(pnls_usd)
    consec_win = _max_consecutive_wins(pnls_usd)

    # Best / worst setup grade by total pnl
    by_grade = _group_stats(trades, lambda r: (r.get("setup_grade") or "").upper() or "—")
    if by_grade:
        best_grade = max(by_grade.items(), key=lambda kv: kv[1]["total_pnl_usd"])[0]
        worst_grade = min(by_grade.items(), key=lambda kv: kv[1]["total_pnl_usd"])[0]
    else:
        best_grade, worst_grade = "—", "—"

    by_session = _group_stats(trades, lambda r: r.get("session_type") or "unknown")
    if by_session:
        best_session = max(by_session.items(), key=lambda kv: kv[1]["win_rate"])[0]
        worst_session = min(by_session.items(), key=lambda kv: kv[1]["win_rate"])[0]
    else:
        best_session, worst_session = "—", "—"

    by_regime = _group_stats(trades, lambda r: r.get("market_regime") or "unknown")

    # AI bucket (backtest uses heuristic only)
    ai_ok = [t for t in closed if (t.get("ai_validation_result") or "").startswith("HEURISTIC")]
    ai_other = [t for t in closed if t not in ai_ok]

    avg_rr = sum(_safe_float(t.get("rr")) for t in closed) / len(closed) if closed else 0.0

    return {
        "totals": {
            "trades": len(trades),
            "closed": len(closed),
            "open": open_cnt,
            "wins": len(wins),
            "losses": len(losses),
            "breakeven": len(flat),
            "win_rate": round(len(wins) / len(closed) * 100.0, 2) if closed else 0.0,
            "loss_rate": round(len(losses) / len(closed) * 100.0, 2) if closed else 0.0,
            "total_pnl_usd": round(sum(_safe_float(t.get("pnl_usd")) for t in closed), 2),
            "profit_factor": round(float(profit_factor), 3),
            "expectancy_r": round(expectancy_r, 4),
            "expectancy_usd": round(expectancy_usd, 2),
            "sharpe": sharpe,
            "sortino": sortino,
            "calmar_proxy": round(float(calmar), 3),
            "max_drawdown_pct": round(float(max_dd_pct), 4),
            "consecutive_losses_max": consec_loss,
            "consecutive_wins_max": consec_win,
            "avg_hold_seconds": round(avg_hold, 1),
            "avg_rr": round(avg_rr, 3),
            "avg_confidence": round(
                sum(_safe_float(t.get("confidence")) for t in trades) / len(trades), 2
            )
            if trades
            else 0.0,
            "best_setup_grade": best_grade,
            "worst_setup_grade": worst_grade,
            "best_session": best_session,
            "worst_session": worst_session,
        },
        "by_regime": by_regime,
        "by_session": by_session,
        "by_grade": by_grade,
        "by_symbol": _group_stats(trades, lambda r: r.get("symbol") or "?"),
        "ai_buckets": {
            "heuristic_pass": len(ai_ok),
            "other": len(ai_other),
            "win_rate_heuristic": round(
                len([x for x in ai_ok if _safe_float(x.get("pnl_usd")) > 0]) / len(ai_ok) * 100.0, 2
            )
            if ai_ok
            else 0.0,
        },
        "equity_curve": equity_pts,
        "drawdown_curve": dd_pts,
        "cumulative_pnl": cum_pts,
        "monthly_returns": monthly_returns(trades),
        "rolling_expectancy_r": rolling_expectancy(trades, window=20),
    }
