"""Strict JSON helpers — jq and strict parsers reject Python's ``NaN`` / ``Infinity`` literals."""

from __future__ import annotations

import json
import logging
import math
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any

try:
    import pandas as pd

    _TS = (pd.Timestamp,)
except ImportError:  # pragma: no cover
    pd = None  # type: ignore[assignment]
    _TS = ()

try:
    import numpy as np

    _NP_FLOAT = (np.floating,)
    _NP_INT = (np.integer,)
except ImportError:  # pragma: no cover
    np = None  # type: ignore[assignment]
    _NP_FLOAT = ()
    _NP_INT = ()


def sanitize_for_json(obj: Any) -> Any:
    """Recursively replace non-finite floats and numpy scalars with JSON-safe values."""
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, str):
        return obj
    if pd is not None:
        try:
            if obj is pd.NaT:
                return None
        except (AttributeError, TypeError):
            pass
    if _TS and isinstance(obj, _TS):
        try:
            return obj.isoformat()
        except Exception:
            return str(obj)
    if isinstance(obj, (datetime, date)):
        return obj.isoformat()
    if isinstance(obj, Enum):
        return sanitize_for_json(obj.value)
    if isinstance(obj, Decimal):
        try:
            x = float(obj)
        except (TypeError, ValueError, OverflowError):
            return None
        return x if math.isfinite(x) else None
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, int) and not isinstance(obj, bool):
        return obj
    if _NP_INT and isinstance(obj, _NP_INT):
        return int(obj)
    if _NP_FLOAT and isinstance(obj, _NP_FLOAT):
        x = float(obj)
        return x if math.isfinite(x) else None
    # Catch-all for np.bool_, np.str_, np.timedelta64, longdouble, etc. (not always np.floating).
    if np is not None and isinstance(obj, np.generic):
        try:
            return sanitize_for_json(obj.item())
        except (ValueError, AttributeError, OverflowError):
            return str(obj)
    if np is not None and isinstance(obj, np.ndarray):
        return sanitize_for_json(obj.tolist())
    if isinstance(obj, dict):
        return {str(k): sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_for_json(v) for v in obj]
    if isinstance(obj, set):
        return [sanitize_for_json(v) for v in sorted(obj, key=lambda x: str(type(x).__name__) + str(x))]
    return obj


def dumps_strict(obj: Any) -> str:
    """
    Serialize to RFC-compliant JSON (no ``NaN`` / ``Infinity`` tokens).

    Use for HTTP bodies consumed by ``jq`` and strict clients. Bypasses
    encoders that allow non-standard JSON literals.
    """
    log = logging.getLogger("apex.json_safe")
    clean = sanitize_for_json(obj)
    try:
        return json.dumps(
            clean,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (ValueError, TypeError) as exc:
        log.exception("dumps_strict failed after sanitize: %s", exc)
        return json.dumps(
            {
                "schema_version": 0,
                "trades": [],
                "symbol": None,
                "primary_tf": None,
                "stats": {
                    "trades": 0,
                    "closed": 0,
                    "wins": 0,
                    "losses": 0,
                    "open": 0,
                    "win_rate": 0.0,
                    "expectancy_r": 0.0,
                    "avg_confidence": 0.0,
                    "message": "Response could not be encoded as strict JSON; see server logs.",
                    "error": f"{type(exc).__name__}: {exc}",
                },
                "meta": {"schema_version": 0, "encode_fallback": True},
            },
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
