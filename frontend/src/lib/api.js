// API helpers — all calls go through the Vite proxy in dev, or same-origin in prod.

const BASE = '/api';

async function jget(path, opts = {}) {
  const r = await fetch(`${BASE}${path}`, opts);
  if (!r.ok) throw new Error(`${r.status} ${r.statusText} on ${path}`);
  return r.json();
}

export const api = {
  health: () => jget('/health'),
  config: () => jget('/config'),
  status: () => jget('/status'),
  stats:  () => jget('/stats'),
  activeSignals: () => jget('/signals/active'),
  recentSignals: (limit = 100) => jget(`/signals?limit=${limit}`),
  signalsByStatus: (status, limit = 100) => jget(`/signals?status=${status}&limit=${limit}`),
  ohlcv: (symbol, tf = '1h', limit = 200) => jget(`/ohlcv?symbol=${encodeURIComponent(symbol)}&timeframe=${tf}&limit=${limit}`),
  analyze: (symbol, timeframes, runAi = false) => {
    const qs = new URLSearchParams();
    if (timeframes) qs.set('timeframes', timeframes);
    qs.set('run_ai', runAi ? 'true' : 'false');
    return jget(`/analyze/${encodeURIComponent(symbol).replace(/%2F/g, '/')}?${qs}`, { method: 'POST' });
  },
  sentiment: () => jget('/sentiment'),
  symbols: (limit = 60) => jget(`/symbols?limit=${limit}`),
  backtest: (symbol, timeframes, bars = 600, walk = 200) => {
    const qs = new URLSearchParams();
    if (timeframes) qs.set('timeframes', timeframes);
    qs.set('bars', String(bars));
    qs.set('walk_forward', String(walk));
    return jget(`/backtest/${encodeURIComponent(symbol).replace(/%2F/g, '/')}?${qs}`, { method: 'POST' });
  },
  backtestPortfolio: (symbolsCsv, timeframes, bars = 600, walk = 200) => {
    const qs = new URLSearchParams();
    qs.set('symbols', symbolsCsv);
    if (timeframes) qs.set('timeframes', timeframes);
    qs.set('bars', String(bars));
    qs.set('walk_forward', String(walk));
    return jget(`/backtest/portfolio?${qs}`, { method: 'POST' });
  },
};
