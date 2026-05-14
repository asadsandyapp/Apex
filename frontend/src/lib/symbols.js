/** Normalize CCXT-style symbols for matching (e.g. NVDA/USDT:USDT → NVDA/USDT). */
export function canonicalSymbol(sym) {
  if (!sym) return '';
  return String(sym)
    .trim()
    .replace(/:USDT$/i, '')
    .replace(/:USD$/i, '')
    .toUpperCase();
}

/** Find a signal row whose symbol matches an overview / market list symbol. */
export function findSignalBySymbol(signals, marketSymbol) {
  const key = canonicalSymbol(marketSymbol);
  return signals.find((s) => canonicalSymbol(s.symbol) === key) ?? null;
}

/** Symbol string for the analyze API path (e.g. BTCUSDT → BTC/USDT). */
export function toAnalyzeSymbol(marketSymbol) {
  const c = canonicalSymbol(marketSymbol);
  if (c.includes('/')) return c;
  if (c.endsWith('USDT')) return `${c.slice(0, -4)}/USDT`;
  return marketSymbol;
}

/** Compact form for the analyze text box (e.g. BTC/USDT → BTCUSDT). */
export function toAnalyzeInputSymbol(marketSymbol) {
  const c = canonicalSymbol(marketSymbol);
  if (!c.includes('/')) return c;
  const [base, quote] = c.split('/');
  return `${base}${quote}`;
}
