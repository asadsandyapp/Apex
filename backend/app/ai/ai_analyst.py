"""
AI analyst.

Adds a senior-trader sanity check on top of the deterministic confluence
engine. The LLM only sees compact, *already-computed* numbers (no raw OHLCV)
so calls are cheap and consistent.

Provider strategy:
  1. Try providers in the order configured (default:
     groq → gemini → deepseek → qwen → mistral → openrouter → openai).
  2. The first provider with a configured API key wins for a given call.
  3. If the chosen provider errors, fall through to the next one.
  4. If none succeed, return a deterministic heuristic-only verdict so the
     engine still works without keys.

The model must respond with a strict JSON envelope that includes an
institutional setup grade (S / A+ / A / B / IGNORE) — the signal engine uses
that grade alongside its own deterministic gates.
"""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import httpx

from ..config import settings
from ..utils.logger import get_logger

log = get_logger("apex.ai")


SYSTEM_PROMPT = """You are an elite institutional cryptocurrency trader with 20+ years across hedge funds, prop desks, and market making.
You read pre-computed market structure, indicators, smart-money concepts, liquidity, order-flow, premium/discount, session context, derivatives, BTC correlation and regime — and judge whether the proposed trade idea is institutional-grade.

You must respond with STRICT JSON only. No prose outside the JSON. Schema:
{
  "verdict": "LONG" | "SHORT" | "NO_TRADE",
  "grade": "S" | "A+" | "A" | "B" | "IGNORE",
  "confidence_adjust": integer in [-25, 25],
  "fakeout_risk": "low" | "medium" | "high",
  "sentiment": "risk_on" | "risk_off" | "neutral",
  "key_drivers": [string, ...],   // 3-6 short drivers (liquidity, BOS, OB retest, OF, etc.)
  "invalidation": string,         // one-line invalidation condition
  "summary": string               // 1-3 sentence trader-grade explanation
}

Grading rubric:
  S      Exceptional — every key driver aligned (HTF + structure + liquidity sweep + premium/discount + session + OF), realistic >1:5 RR
  A+     Strong — institutional-grade confluence + favorable regime/session, realistic >1:3 RR
  A      Decent — most boxes checked but missing one major confirmation
  B      Mediocre — would only take in a clean trend, weak edge
  IGNORE Skip — manipulation risk, conflicting OF, wrong PD location, or HTF disagrees

Rules:
- If higher-timeframe bias contradicts the proposed direction, lean NO_TRADE / IGNORE.
- Heavily penalise overextended RSI, BB walks, and liquidity grabs not yet reclaimed.
- Reward confluence: BOS + order block retest + FVG + volume + favourable funding + correct PD location.
- Penalise quiet/Asian-session breakouts, choppy regimes, and BTC contradiction for alts.
- Be terse, professional, no fluff.
"""

GRADE_ORDER = {"S": 4, "A+": 3, "A": 2, "B": 1, "IGNORE": 0}


@dataclass
class AIResult:
    verdict: str  # 'LONG' | 'SHORT' | 'NO_TRADE'
    grade: str    # 'S' | 'A+' | 'A' | 'B' | 'IGNORE'
    confidence_adjust: int
    fakeout_risk: str
    sentiment: str
    key_drivers: List[str]
    invalidation: str
    summary: str
    provider: str

    def as_dict(self) -> dict:
        return {
            "verdict": self.verdict,
            "grade": self.grade,
            "confidence_adjust": self.confidence_adjust,
            "fakeout_risk": self.fakeout_risk,
            "sentiment": self.sentiment,
            "key_drivers": self.key_drivers,
            "invalidation": self.invalidation,
            "summary": self.summary,
            "provider": self.provider,
        }

    def grade_rank(self) -> int:
        return GRADE_ORDER.get(self.grade, 0)


def grade_rank(grade: str) -> int:
    return GRADE_ORDER.get(grade, 0)


class AIAnalyst:
    def __init__(self) -> None:
        self._http: Optional[httpx.AsyncClient] = None
        self._call_count: int = 0
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=settings.ai_timeout_seconds)

    async def close(self) -> None:
        if self._http is not None:
            await self._http.aclose()
            self._http = None

    def reset_tick_budget(self) -> None:
        self._call_count = 0

    def has_budget(self) -> bool:
        return self._call_count < settings.ai_max_calls_per_tick

    def has_any_key(self) -> bool:
        return any(
            getattr(settings, f"{p}_api_key", "")
            for p in ("groq", "gemini", "deepseek", "qwen", "mistral", "openrouter", "openai")
        )

    # ------------------------------------------------------------------ #
    # Public entry
    # ------------------------------------------------------------------ #
    async def analyse(self, payload: Dict[str, Any]) -> AIResult:
        if not self.has_budget() or not self.has_any_key():
            return self._heuristic_fallback(payload)

        await self.start()
        prompt = self._build_prompt(payload)

        async with self._lock:
            self._call_count += 1

        for provider in settings.ai_providers:
            try:
                key = getattr(settings, f"{provider}_api_key", "")
                if not key:
                    continue
                if provider == "groq":
                    return await self._call_openai_compatible(
                        prompt, "https://api.groq.com/openai/v1/chat/completions",
                        settings.groq_model, settings.groq_api_key, "groq",
                    )
                if provider == "gemini":
                    return await self._call_gemini(prompt)
                if provider == "deepseek":
                    return await self._call_openai_compatible(
                        prompt, "https://api.deepseek.com/v1/chat/completions",
                        settings.deepseek_model, settings.deepseek_api_key, "deepseek",
                    )
                if provider == "qwen":
                    return await self._call_openai_compatible(
                        prompt,
                        "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions",
                        settings.qwen_model, settings.qwen_api_key, "qwen",
                    )
                if provider == "mistral":
                    return await self._call_openai_compatible(
                        prompt, "https://api.mistral.ai/v1/chat/completions",
                        settings.mistral_model, settings.mistral_api_key, "mistral",
                    )
                if provider == "openrouter":
                    return await self._call_openai_compatible(
                        prompt, "https://openrouter.ai/api/v1/chat/completions",
                        settings.openrouter_model, settings.openrouter_api_key, "openrouter",
                        extra_headers={
                            "HTTP-Referer": "https://apex.local",
                            "X-Title": "Apex Signal Engine",
                        },
                    )
                if provider == "openai":
                    return await self._call_openai_compatible(
                        prompt, "https://api.openai.com/v1/chat/completions",
                        settings.openai_model, settings.openai_api_key, "openai",
                    )
            except Exception as exc:
                log.warning("AI provider %s failed: %s", provider, exc)
                continue

        return self._heuristic_fallback(payload)

    # ------------------------------------------------------------------ #
    # Prompt
    # ------------------------------------------------------------------ #
    def _build_prompt(self, payload: Dict[str, Any]) -> str:
        return (
            "Analyse this market snapshot and respond with the JSON schema only.\n\n"
            + json.dumps(payload, default=str, ensure_ascii=False)
        )

    # ------------------------------------------------------------------ #
    # Provider calls
    # ------------------------------------------------------------------ #
    async def _call_openai_compatible(
        self,
        prompt: str,
        url: str,
        model: str,
        api_key: str,
        provider_name: str,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> AIResult:
        body = {
            "model": model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
        headers = {"Authorization": f"Bearer {api_key}"}
        if extra_headers:
            headers.update(extra_headers)
        r = await self._http.post(url, json=body, headers=headers)
        # Some free providers reject `response_format`; retry once without it
        if r.status_code in {400, 422}:
            body.pop("response_format", None)
            r = await self._http.post(url, json=body, headers=headers)
        r.raise_for_status()
        content = r.json()["choices"][0]["message"]["content"]
        return self._parse_json_response(content, provider_name)

    async def _call_gemini(self, prompt: str) -> AIResult:
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{settings.gemini_model}:generateContent?key={settings.gemini_api_key}"
        )
        body = {
            "systemInstruction": {"role": "system", "parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }
        r = await self._http.post(url, json=body)
        r.raise_for_status()
        data = r.json()
        try:
            content = data["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError) as exc:
            raise RuntimeError(f"Bad Gemini response shape: {exc}")
        return self._parse_json_response(content, "gemini")

    # ------------------------------------------------------------------ #
    # Parsing
    # ------------------------------------------------------------------ #
    def _parse_json_response(self, content: str, provider: str) -> AIResult:
        cleaned = content.strip()
        match = re.search(r"\{.*\}", cleaned, re.S)
        if match:
            cleaned = match.group(0)
        data = json.loads(cleaned)
        verdict = str(data.get("verdict", "NO_TRADE")).upper()
        if verdict not in {"LONG", "SHORT", "NO_TRADE"}:
            verdict = "NO_TRADE"
        grade = str(data.get("grade", "IGNORE")).upper().strip()
        if grade not in GRADE_ORDER:
            grade = "IGNORE"
        adjust = int(data.get("confidence_adjust", 0))
        adjust = max(-25, min(25, adjust))
        return AIResult(
            verdict=verdict,
            grade=grade,
            confidence_adjust=adjust,
            fakeout_risk=str(data.get("fakeout_risk", "medium")).lower(),
            sentiment=str(data.get("sentiment", "neutral")).lower(),
            key_drivers=list(data.get("key_drivers", []))[:6],
            invalidation=str(data.get("invalidation", "")).strip(),
            summary=str(data.get("summary", "")).strip(),
            provider=provider,
        )

    # ------------------------------------------------------------------ #
    # Heuristic fallback (no AI key configured / all providers failed)
    # ------------------------------------------------------------------ #
    def _heuristic_fallback(self, payload: Dict[str, Any]) -> AIResult:
        proposed = payload.get("proposed_direction", "NO_TRADE")
        score = payload.get("weighted_score", 0.0) or 0.0
        htf_bias = payload.get("htf_bias", "neutral")
        confluences = payload.get("confluences", []) or []
        rr = float(payload.get("rr") or 0)
        confidence_adjust = 0
        fakeout = "medium"
        grade = "IGNORE"

        if proposed != "NO_TRADE":
            aligned = (
                (proposed == "LONG" and htf_bias == "bullish" and score > 0.3)
                or (proposed == "SHORT" and htf_bias == "bearish" and score < -0.3)
            )
            contradict = (
                (proposed == "LONG" and htf_bias == "bearish")
                or (proposed == "SHORT" and htf_bias == "bullish")
            )
            n = len(confluences)
            if aligned and n >= 7 and rr >= 5:
                grade, confidence_adjust, fakeout = "S", 8, "low"
            elif aligned and n >= 5 and rr >= 3:
                grade, confidence_adjust, fakeout = "A+", 5, "low"
            elif aligned and n >= 4:
                grade, confidence_adjust, fakeout = "A", 0, "medium"
            elif contradict:
                grade, confidence_adjust, fakeout = "IGNORE", -20, "high"
            else:
                grade, confidence_adjust, fakeout = "B", -5, "medium"

        return AIResult(
            verdict=proposed,
            grade=grade,
            confidence_adjust=confidence_adjust,
            fakeout_risk=fakeout,
            sentiment="neutral",
            key_drivers=list(confluences)[:5],
            invalidation=payload.get("invalidation", ""),
            summary=(
                f"Heuristic grade {grade}. Engine score {score:+.2f} with "
                f"{htf_bias} HTF bias, {len(confluences)} confluences, RR 1:{rr:.2f}."
            ),
            provider="heuristic",
        )


ai_analyst = AIAnalyst()
