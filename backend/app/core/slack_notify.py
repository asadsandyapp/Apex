"""
Slack Incoming Webhooks — rich Block Kit alerts for signal lifecycle.

Uses SLACK_SIGNAL_WEBHOOK_URL (see config). Best-effort; failures are logged only.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import httpx

from ..config import settings
from ..models.signal import Signal, SignalDirection, SignalStatus
from ..utils.logger import get_logger

log = get_logger("apex.slack")

_SLACK_TIMEOUT = 12.0
_MAX_REASON = 900


def _direction(sig: Signal) -> SignalDirection:
    d = sig.direction
    if isinstance(d, SignalDirection):
        return d
    return SignalDirection(str(d))


def _dir_emoji(direction: SignalDirection) -> str:
    return "🟢" if direction == SignalDirection.LONG else "🔴"


def _fmt_price(x: Optional[float]) -> str:
    if x is None:
        return "—"
    ax = abs(float(x))
    if ax >= 1000:
        return f"{float(x):,.2f}"
    if ax >= 1:
        return f"{float(x):,.4f}"
    return f"{float(x):,.6f}"


def _truncate(s: str, max_len: int = _MAX_REASON) -> str:
    s = (s or "").strip()
    if len(s) <= max_len:
        return s
    return s[: max_len - 1] + "…"


def _slack_post_payload(text_fallback: str, blocks: List[Dict[str, Any]]) -> Dict[str, Any]:
    return {"text": text_fallback, "blocks": blocks}


async def post_slack_signal_payload(payload: Dict[str, Any]) -> None:
    url = (settings.slack_signal_webhook_url or "").strip()
    if not url:
        return
    try:
        async with httpx.AsyncClient(timeout=_SLACK_TIMEOUT) as client:
            r = await client.post(url, json=payload)
            if r.status_code >= 400:
                log.warning("Slack webhook HTTP %s: %s", r.status_code, r.text[:500])
    except Exception as exc:  # pragma: no cover
        log.debug("Slack webhook error: %s", exc)


def slack_payload_new_signal(sig: Signal) -> Dict[str, Any]:
    grade = sig.setup_grade or "—"
    regime = sig.market_regime or "—"
    sess = sig.session or "—"
    d_enum = _direction(sig)
    d = d_enum.value
    emoji = _dir_emoji(d_enum)
    eq = float(getattr(sig, "execution_quality", 0.0) or 0.0)
    asym = float(getattr(sig, "asymmetry_ratio", 0.0) or 0.0)
    phase = getattr(sig, "delivery_phase", "") or "—"
    stage = getattr(sig, "trend_stage", "") or "—"
    header = f"{emoji} New signal · {sig.symbol}"
    blocks: List[Dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": header, "emoji": True}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Grade*\n`{grade}`"},
                {"type": "mrkdwn", "text": f"*Confidence*\n`{sig.confidence:.1f}%`"},
                {"type": "mrkdwn", "text": f"*Direction*\n*{d}* · `{sig.timeframe}`"},
                {"type": "mrkdwn", "text": f"*RR*\n`1:{sig.rr:.2f}`"},
                {"type": "mrkdwn", "text": f"*Entry*\n`{_fmt_price(sig.entry)}`"},
                {"type": "mrkdwn", "text": f"*Stop*\n`{_fmt_price(sig.stop_loss)}`"},
                {"type": "mrkdwn", "text": f"*TP1*\n`{_fmt_price(sig.take_profit_1)}`"},
                {"type": "mrkdwn", "text": f"*TP2*\n`{_fmt_price(sig.take_profit_2)}`"},
                {"type": "mrkdwn", "text": f"*Regime*\n`{regime}`"},
                {"type": "mrkdwn", "text": f"*Session*\n`{sess}`"},
                {"type": "mrkdwn", "text": f"*Execution*\n`{eq:.1f}/100`"},
                {"type": "mrkdwn", "text": f"*Runway*\n`{asym:.2f}R`" if asym else "*Runway*\n`—`"},
                {"type": "mrkdwn", "text": f"*Phase*\n`{phase}`"},
                {"type": "mrkdwn", "text": f"*Trend*\n`{stage}`"},
            ],
        },
        {"type": "divider"},
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Setup*\n{_truncate(sig.setup_reason)}"},
        },
        {
            "type": "context",
            "elements": [
                {"type": "mrkdwn", "text": f"APEX · `{sig.id[:8]}…` · _waiting entry_"},
            ],
        },
    ]
    return _slack_post_payload(f"New APEX signal: {sig.symbol} {d}", blocks)


def slack_payload_in_trade(sig: Signal) -> Dict[str, Any]:
    d_enum = _direction(sig)
    d = d_enum.value
    emoji = _dir_emoji(d_enum)
    blocks: List[Dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"{emoji} In trade · {sig.symbol}", "emoji": True},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Direction*\n*{d}* · `{sig.timeframe}`"},
                {"type": "mrkdwn", "text": f"*Entry filled*\n`{_fmt_price(sig.entry)}`"},
                {"type": "mrkdwn", "text": f"*Last*\n`{_fmt_price(sig.last_price)}`"},
                {"type": "mrkdwn", "text": f"*Unrealized*\n`{sig.pnl_pct:+.2f}%`"},
                {"type": "mrkdwn", "text": f"*Stop*\n`{_fmt_price(sig.stop_loss)}`"},
                {"type": "mrkdwn", "text": f"*TP1 / TP2*\n`{_fmt_price(sig.take_profit_1)}` / `{_fmt_price(sig.take_profit_2)}`"},
            ],
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"APEX · `{sig.id[:8]}…` · _position live_"}],
        },
    ]
    return _slack_post_payload(f"In trade: {sig.symbol} {d}", blocks)


def slack_payload_tp1_hit(sig: Signal) -> Dict[str, Any]:
    d = _direction(sig).value
    be = "✓ BE on" if sig.breakeven_active else "—"
    tr = "✓ Trail on" if sig.trailing_active else "—"
    blocks: List[Dict[str, Any]] = [
        {
            "type": "header",
            "text": {"type": "plain_text", "text": f"🎯 TP1 touched · {sig.symbol}", "emoji": True},
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Direction*\n*{d}*"},
                {"type": "mrkdwn", "text": f"*TP1*\n`{_fmt_price(sig.take_profit_1)}`"},
                {"type": "mrkdwn", "text": f"*Stop (now)*\n`{_fmt_price(sig.stop_loss)}`"},
                {"type": "mrkdwn", "text": f"*Manage*\n{be} · {tr}"},
            ],
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"APEX · `{sig.id[:8]}…`"}],
        },
    ]
    return _slack_post_payload(f"TP1 hit: {sig.symbol}", blocks)


def slack_payload_trade_closed(sig: Signal, status: SignalStatus) -> Dict[str, Any]:
    d = _direction(sig).value
    st = status.value if isinstance(status, SignalStatus) else str(status)
    if status == SignalStatus.HIT_TP2:
        header = f"🏆 TP2 hit · {sig.symbol}"
        color_emoji = "🟢"
    elif status == SignalStatus.HIT_SL:
        header = f"🛑 Stop loss · {sig.symbol}"
        color_emoji = "🔻"
    elif status == SignalStatus.EXPIRED:
        header = f"⏱ Expired · {sig.symbol}"
        color_emoji = "⚪"
    elif status == SignalStatus.CANCELLED:
        header = f"✖️ Cancelled · {sig.symbol}"
        color_emoji = "⚪"
    else:
        header = f"📋 {st} · {sig.symbol}"
        color_emoji = "📌"

    pnl_usd = sig.pnl_usd
    pnl_txt = f"`{pnl_usd:+.2f} USD`" if pnl_usd is not None else "—"
    pnl_pct = sig.pnl_pct
    pct_txt = f"`{pnl_pct:+.2f}%`" if pnl_pct is not None else "—"
    exit_p = _fmt_price(sig.exit_price) if sig.exit_price is not None else "—"
    hold = sig.hold_duration_seconds
    hold_txt = f"`{hold:.0f}s`" if hold is not None else "—"

    blocks: List[Dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": header, "emoji": True}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Outcome*\n{color_emoji} *{st}*"},
                {"type": "mrkdwn", "text": f"*Direction*\n*{d}* · `{sig.timeframe}`"},
                {"type": "mrkdwn", "text": f"*Entry*\n`{_fmt_price(sig.entry)}`"},
                {"type": "mrkdwn", "text": f"*Exit*\n`{exit_p}`"},
                {"type": "mrkdwn", "text": f"*Est. PnL*\n{pnl_txt}"},
                {"type": "mrkdwn", "text": f"*PnL %*\n{pct_txt}"},
                {"type": "mrkdwn", "text": f"*Hold*\n{hold_txt}"},
                {"type": "mrkdwn", "text": f"*Grade*\n`{sig.setup_grade or '—'}`"},
            ],
        },
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": f"APEX · `{sig.id[:8]}…` · _closed_"}],
        },
    ]
    return _slack_post_payload(f"APEX {st}: {sig.symbol}", blocks)
