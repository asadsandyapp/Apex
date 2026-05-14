function formatFundingPct(pct) {
  const n = Number(pct);
  if (!Number.isFinite(n)) return '—';
  const s = n >= 0 ? '+' : '';
  return `${s}${n.toFixed(3)}%`;
}

function tickLabel(ts) {
  if (!ts) return '';
  try {
    const d = new Date(typeof ts === 'number' ? ts * 1000 : ts);
    return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  } catch {
    return '';
  }
}

export default function MarketOverview({ overview, onPick }) {
  if (!overview) {
    return (
      <div className="card p-4">
        <div className="font-mono text-[10px] tracking-widest text-text2 mb-2">MARKET BIAS</div>
        <p className="text-text2 text-[11px] font-mono">Waiting for first scanner tick…</p>
      </div>
    );
  }
  const total = (overview.bullish_count || 0) + (overview.bearish_count || 0) + (overview.neutral_count || 0);
  const bullPct = total ? (overview.bullish_count / total) * 100 : 0;
  const bearPct = total ? (overview.bearish_count / total) * 100 : 0;
  const neutPct = 100 - bullPct - bearPct;
  const corr = overview.correlation || {};
  const thr = overview.funding_threshold_pct ?? 0.1;
  const fundingScope = overview.funding_leaderboard_scope;
  const fundingScopeLabel =
    fundingScope === 'binance_usdt_m_all' ? 'Binance USDT-M' : 'scanned';
  const posFund = overview.top_funding_positive || [];
  const negFund = overview.top_funding_negative || [];

  return (
    <div className="card p-4">
      <div className="flex items-center justify-between mb-3">
        <div className="font-mono text-[10px] tracking-widest text-text2">MARKET BIAS</div>
        <div className="font-mono text-[10px] text-text2">{total} pairs</div>
      </div>
      <div className="w-full h-2 rounded overflow-hidden flex bg-bg2">
        <div className="h-full bg-green" style={{ width: `${bullPct}%` }} />
        <div className="h-full bg-text2/45" style={{ width: `${neutPct}%` }} />
        <div className="h-full bg-red" style={{ width: `${bearPct}%` }} />
      </div>
      <div className="flex justify-between text-[10px] font-mono mt-1">
        <span className="text-green">{overview.bullish_count} bull</span>
        <span className="text-text2">{overview.neutral_count} flat</span>
        <span className="text-red">{overview.bearish_count} bear</span>
      </div>

      {(corr.btc_bias || corr.eth_bias) && (
        <div className="mt-3 grid grid-cols-2 gap-2 text-[10px] font-mono">
          {corr.btc_bias && (
            <div className="flex justify-between border border-line/40 rounded px-2 py-1">
              <span className="text-text2">BTC</span>
              <span className={corr.btc_bias === 'bullish' ? 'text-green' : corr.btc_bias === 'bearish' ? 'text-red' : 'text-text2'}>
                {corr.btc_bias} {corr.btc_score != null && `(${Number(corr.btc_score).toFixed(2)})`}
              </span>
            </div>
          )}
          {corr.eth_bias && (
            <div className="flex justify-between border border-line/40 rounded px-2 py-1">
              <span className="text-text2">ETH</span>
              <span className={corr.eth_bias === 'bullish' ? 'text-green' : corr.eth_bias === 'bearish' ? 'text-red' : 'text-text2'}>
                {corr.eth_bias} {corr.eth_score != null && `(${Number(corr.eth_score).toFixed(2)})`}
              </span>
            </div>
          )}
        </div>
      )}

      <div className="mt-4 grid grid-cols-2 gap-3">
        <div>
          <div className="font-mono text-[9px] tracking-widest text-green mb-1.5">TOP BULL</div>
          <ul className="space-y-1">
            {(overview.top_bullish || []).slice(0, 5).map((r, i) => (
              <li key={i}>
                <button
                  type="button"
                  onClick={() => onPick?.(r.symbol)}
                  className="w-full text-left text-[11px] font-mono text-text bg-transparent border-0 p-0 cursor-pointer rounded hover:bg-cyan/10 hover:text-cyan flex justify-between gap-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-cyan"
                >
                  <span className="truncate">{r.symbol}</span>
                  <span className="text-green shrink-0">+{(r.score * 100).toFixed(0)}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
        <div>
          <div className="font-mono text-[9px] tracking-widest text-red mb-1.5">TOP BEAR</div>
          <ul className="space-y-1">
            {(overview.top_bearish || []).slice(0, 5).map((r, i) => (
              <li key={i}>
                <button
                  type="button"
                  onClick={() => onPick?.(r.symbol)}
                  className="w-full text-left text-[11px] font-mono text-text bg-transparent border-0 p-0 cursor-pointer rounded hover:bg-cyan/10 hover:text-cyan flex justify-between gap-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-cyan"
                >
                  <span className="truncate">{r.symbol}</span>
                  <span className="text-red shrink-0">{(r.score * 100).toFixed(0)}</span>
                </button>
              </li>
            ))}
          </ul>
        </div>
      </div>

      <div className="mt-4 pt-4 border-t border-line/30">
        <div className="flex items-center justify-between mb-2">
          <div className="font-mono text-[10px] tracking-widest text-text2">FUNDING (PERP)</div>
          <div className="font-mono text-[9px] text-text2/80">
            |f| ≥ {thr}% · {fundingScopeLabel} · {tickLabel(overview.tick_at)}
          </div>
        </div>
        <div className="grid grid-cols-2 gap-3">
          <div>
            <div className="font-mono text-[9px] tracking-widest text-green mb-1.5">TOP + FUNDING</div>
            <ul className="space-y-1">
              {posFund.length === 0 && (
                <li className="text-[10px] font-mono text-text2">None above threshold</li>
              )}
              {posFund.map((r, i) => (
                <li key={i}>
                  <button
                    type="button"
                    onClick={() => onPick?.(r.symbol)}
                    className="w-full text-left text-[11px] font-mono text-text bg-transparent border-0 p-0 cursor-pointer rounded hover:bg-cyan/10 hover:text-cyan flex justify-between gap-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-cyan"
                  >
                    <span className="truncate">{r.symbol}</span>
                    <span className="text-green shrink-0">{formatFundingPct(r.funding_pct)}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
          <div>
            <div className="font-mono text-[9px] tracking-widest text-red mb-1.5">TOP − FUNDING</div>
            <ul className="space-y-1">
              {negFund.length === 0 && (
                <li className="text-[10px] font-mono text-text2">None above threshold</li>
              )}
              {negFund.map((r, i) => (
                <li key={i}>
                  <button
                    type="button"
                    onClick={() => onPick?.(r.symbol)}
                    className="w-full text-left text-[11px] font-mono text-text bg-transparent border-0 p-0 cursor-pointer rounded hover:bg-cyan/10 hover:text-cyan flex justify-between gap-2 focus:outline-none focus-visible:ring-1 focus-visible:ring-cyan"
                  >
                    <span className="truncate">{r.symbol}</span>
                    <span className="text-red shrink-0">{formatFundingPct(r.funding_pct)}</span>
                  </button>
                </li>
              ))}
            </ul>
          </div>
        </div>
        <p className="text-[9px] font-mono text-text2/70 mt-2 leading-relaxed">
          Ranks by |funding| across {fundingScopeLabel.toLowerCase()} each tick. Set{' '}
          <span className="text-text2">FUNDING_LEADERBOARD_MIN_PCT</span> in backend env (e.g. 0.05–0.2 to match Binance-style lists).
        </p>
      </div>
    </div>
  );
}
