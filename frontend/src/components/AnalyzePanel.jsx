import { useEffect, useState } from 'react';
import { api } from '../lib/api.js';
import { toAnalyzeInputSymbol } from '../lib/symbols.js';

const QUICK = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT', 'AVAXUSDT'];
const TFS = ['5m', '15m', '1h', '4h', '1d'];

export default function AnalyzePanel({ analyzeJump }) {
  const [sym, setSym] = useState('BTCUSDT');
  const [tfs, setTfs] = useState(['15m', '1h', '4h']);
  const [useAi, setUseAi] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [result, setResult] = useState(null);

  useEffect(() => {
    if (!analyzeJump?.sym) return;
    setSym(toAnalyzeInputSymbol(analyzeJump.sym));
    setResult(null);
    setErr('');
  }, [analyzeJump?.id, analyzeJump?.sym]);

  const toggleTf = (t) => setTfs((cur) => cur.includes(t) ? cur.filter((x) => x !== t) : [...cur, t]);

  const run = async () => {
    setBusy(true); setErr(''); setResult(null);
    try {
      const d = await api.analyze(sym.trim().toUpperCase(), tfs.join(','), useAi);
      setResult(d);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div id="apex-analyze-panel" className="card p-4">
      <div className="font-mono text-[10px] tracking-widest text-text2 mb-3">ON-DEMAND ANALYSIS</div>
      <div className="flex flex-wrap gap-2 items-stretch">
        <input
          value={sym}
          onChange={(e) => setSym(e.target.value.toUpperCase())}
          placeholder="BTCUSDT or BTC/USDT"
          className="flex-1 min-w-[200px] bg-bg2 border border-line2 rounded-lg font-display tracking-widest px-4 py-2.5 text-text uppercase focus:outline-none focus:border-cyan"
        />
        <div className="flex gap-1.5">
          {TFS.map((t) => (
            <button key={t}
                    onClick={() => toggleTf(t)}
                    className={`font-mono text-[10px] px-3 py-2 rounded border tracking-widest transition-colors ${
                      tfs.includes(t)
                        ? 'bg-cyan/10 border-cyan text-cyan'
                        : 'bg-bg2 border-line2 text-text2 hover:text-text'
                    }`}>{t}</button>
          ))}
        </div>
        <label className="flex items-center gap-1.5 px-3 py-2 rounded border border-line2 bg-bg2 font-mono text-[10px] text-text2 cursor-pointer">
          <input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} />
          AI
        </label>
        <button onClick={run} disabled={busy || tfs.length === 0}
                className="bg-gradient-to-br from-cyan to-cyan2 text-black font-display text-lg tracking-widest px-6 py-2.5 rounded-lg disabled:opacity-40 disabled:cursor-not-allowed">
          {busy ? 'SCANNING…' : 'ANALYZE'}
        </button>
      </div>
      <div className="flex flex-wrap gap-1.5 mt-2">
        {QUICK.map((q) => (
          <button key={q} onClick={() => setSym(q)}
                  className="font-mono text-[10px] px-2.5 py-1 rounded border border-line text-text2 hover:text-cyan hover:border-cyan tracking-widest">{q}</button>
        ))}
      </div>

      {err && (
        <div className="mt-3 text-[11px] font-mono text-red border border-red/30 bg-red/5 rounded px-3 py-2">{err}</div>
      )}

      {result && (
        <div className="mt-4 grid grid-cols-12 gap-3">
          <div className="col-span-12 md:col-span-4 card p-3 bg-bg2/50">
            <div className="font-mono text-[10px] tracking-widest text-text2 mb-2">BIAS</div>
            <div className="space-y-1 text-[12px] font-mono">
              <Row k="HTF bias"   v={result.analysis.htf_bias} accent={result.analysis.htf_bias === 'bullish' ? 'green' : result.analysis.htf_bias === 'bearish' ? 'red' : ''} />
              <Row k="HTF score"  v={result.analysis.htf_score} />
              <Row k="Weighted"   v={result.analysis.weighted_score} />
              {result.analysis.regime_gate_timeframe && (
                <Row k="Regime gate TF" v={result.analysis.regime_gate_timeframe} accent="cyan" />
              )}
              <Row k="Last px"    v={result.analysis.last_price} />
              <Row k="ATR %"      v={result.analysis.atr_pct} />
              {result.extras?.funding_rate != null && (
                <Row k="Funding"  v={`${(result.extras.funding_rate * 100).toFixed(4)}%`} />
              )}
              {result.extras?.open_interest != null && (
                <Row k="OI"       v={result.extras.open_interest.toLocaleString()} />
              )}
            </div>
          </div>

          <div className="col-span-12 md:col-span-8">
            {result.signal ? (
              <div className="card p-3 bg-bg2/50 signal-new">
                <div className="flex items-center gap-2 mb-2">
                  <span className="font-display text-2xl text-cyan tracking-widest">{result.signal.symbol}</span>
                  <span className={`font-display tracking-widest text-xl ${result.signal.direction === 'LONG' ? 'text-green' : 'text-red'}`}>{result.signal.direction}</span>
                  <span className="chip-gold">{result.signal.confidence.toFixed(1)}%</span>
                  <span className="chip-cyan">1:{result.signal.rr.toFixed(2)}</span>
                  <span className="chip-mute">{result.signal.timeframe}</span>
                  {result.signal.setup_grade ? (
                    <span className="chip-mute font-mono text-[10px]">{result.signal.setup_grade}</span>
                  ) : null}
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mb-2 text-[12px] font-mono">
                  <Row k="Entry" v={result.signal.entry} accent="cyan" />
                  <Row k="SL"    v={result.signal.stop_loss} accent="red" />
                  <Row k="TP1"   v={result.signal.take_profit_1} accent="green" />
                  <Row k="TP2"   v={result.signal.take_profit_2} accent="green" />
                </div>
                {(result.signal.tp_sources?.length > 0) && (
                  <div className="text-[10px] font-mono text-text2 mb-2">
                    TP logic: {result.signal.tp_sources.join(' · ')}
                  </div>
                )}
                {(result.signal.execution_quality != null) && (
                  <div className="text-[10px] font-mono text-text2 mb-2">
                    Execution quality {Number(result.signal.execution_quality).toFixed(1)}
                    {result.signal.location_score != null && ` · location ${Number(result.signal.location_score).toFixed(2)}`}
                    {result.signal.asymmetry_ratio != null && Number(result.signal.asymmetry_ratio) > 0
                      ? ` · asymmetry ≈ ${Number(result.signal.asymmetry_ratio).toFixed(2)}R`
                      : ''}
                  </div>
                )}
                {result.signal.setup_reason && (
                  <p className="text-text text-[12px] leading-relaxed border-t border-line/50 pt-2 mb-2">
                    <span className="text-text2 font-mono text-[10px] tracking-widest">WHY · </span>
                    {result.signal.setup_reason}
                  </p>
                )}
                <div className="font-mono text-[10px] tracking-widest text-text2 mb-1.5">CONFLUENCES</div>
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {(result.signal.confluences || []).map((c, i) => (
                    <span key={i} className="chip-cyan">{c}</span>
                  ))}
                </div>
                {result.signal.ai?.key_drivers?.length > 0 && (
                  <div className="border-t border-line/50 pt-2 mt-1">
                    <div className="font-mono text-[10px] tracking-widest text-text2 mb-1">AI KEY DRIVERS</div>
                    <ul className="text-[11px] text-text2 space-y-0.5 list-disc pl-4">
                      {result.signal.ai.key_drivers.map((d, i) => (
                        <li key={i}>{d}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {result.signal.ai?.summary && (
                  <p className="text-text2 text-[12px] leading-relaxed border-t border-line/50 pt-2 mt-1">
                    <span className="text-text2 font-mono text-[10px] tracking-widest">AI · </span>
                    {result.signal.ai.summary}
                  </p>
                )}
              </div>
            ) : (
              <div className="card p-3 bg-bg2/50">
                <div className="font-mono text-[10px] tracking-widest text-gold">NO SIGNAL · engine did not publish</div>
                <p className="text-text2 text-[12px] mt-2">
                  Multi-TF score: <span className="font-mono text-text">{result.analysis.weighted_score}</span> ·
                  HTF bias: <span className="font-mono text-text">{result.analysis.htf_bias}</span>
                </p>
                {result.signal_audit?.blocked_stage ? (
                  <div className="mt-3 rounded border border-gold/35 bg-gold/5 px-3 py-2">
                    <div className="font-mono text-[10px] tracking-widest text-gold mb-1">
                      BLOCKED AT · {stageTitle(result.signal_audit.blocked_stage)}
                    </div>
                    <p className="text-text text-[12px] leading-relaxed font-mono">
                      {result.signal_audit.blocked_detail || 'See pipeline below.'}
                    </p>
                  </div>
                ) : result.signal_audit?.steps?.length ? (
                  <p className="text-text2 text-[11px] mt-2 leading-relaxed">
                    See pipeline log — no single failure flag (unexpected empty blocker).
                  </p>
                ) : (
                  <p className="text-text2 text-[11px] mt-2 leading-relaxed">
                    No pipeline log returned. Is the backend up to date?
                  </p>
                )}
              </div>
            )}
            {result.signal_audit?.steps?.length > 0 && (
              <div className="mt-3 rounded border border-line/40 bg-bg2/30 px-3 py-2">
                {result.signal ? (
                  <div className="text-[11px] text-text2 leading-relaxed mb-1">
                    <span className="font-mono text-[10px] text-cyan tracking-widest">PIPELINE · </span>
                    All automated gates passed for this direction. RR uses structured stop vs liquidity/SMC targets ({result.signal.tp_sources?.join(' · ') || 'TP1 = first valid target ≥ MIN_RR'}).
                  </div>
                ) : null}
                <AuditSteps steps={result.signal_audit.steps} />
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function stageTitle(stage) {
  const labels = {
    primary_timeframe: 'Primary timeframe',
    direction: 'Directional edge vs HTF',
    regime: 'Regime gate',
    premium_discount: 'Premium / discount (PD)',
    false_breakout: 'False breakout filter',
    order_flow: 'Order flow alignment',
    news_filter: 'News & volatility filter',
    btc_eth_alignment: 'BTC / ETH alignment',
    trade_plan: 'Risk-reward geometry',
    confluence_stacking: 'Confluence checklist',
    smart_skip: 'Smart skip (location / maturity)',
    execution_quality: 'Execution quality score',
    ai_analyst: 'AI analyst',
    confidence: 'Confidence blend',
    ai_verdict_gate: 'AI verdict gate',
    setup_grade: 'Setup grade vs MIN_SETUP_GRADE',
    accepted: 'Accepted',
  };
  return labels[stage] || stage;
}

function AuditSteps({ steps }) {
  if (!steps?.length) return null;
  return (
    <details className="mt-2 group">
      <summary className="text-[10px] font-mono text-cyan cursor-pointer tracking-widest select-none">
        Full pipeline ({steps.length} checks)
      </summary>
      <ol className="mt-2 space-y-2 pl-4 list-decimal text-[11px] font-mono text-text2 leading-snug max-h-[320px] overflow-y-auto scrollbar-thin">
        {steps.map((s, i) => (
          <li key={i} className="pl-1">
            <span className={s.ok ? 'text-green' : 'text-gold'}>{s.ok ? 'PASS' : 'FAIL'}</span>
            <span className="text-text2"> · </span>
            <span className="text-text">{stageTitle(s.stage)}</span>
            {s.detail ? (
              <div className="text-text2 mt-0.5 whitespace-pre-wrap break-words">{s.detail}</div>
            ) : null}
            {Array.isArray(s.confluences) && s.confluences.length > 0 ? (
              <ul className="mt-1 space-y-0.5 pl-2 border-l border-line/40 ml-1">
                {s.confluences.slice(0, 12).map((c, j) => (
                  <li key={j} className="text-[10px] text-text2/90">• {c}</li>
                ))}
                {s.confluences.length > 12 ? (
                  <li className="text-[10px] text-text2/60">… +{s.confluences.length - 12} more</li>
                ) : null}
              </ul>
            ) : null}
          </li>
        ))}
      </ol>
    </details>
  );
}

function Row({ k, v, accent }) {
  const color =
    accent === 'green' ? 'text-green' :
    accent === 'red'   ? 'text-red'   :
    accent === 'cyan'  ? 'text-cyan'  :
                         'text-text';
  return (
    <div className="flex justify-between gap-2">
      <span className="text-text2">{k}</span>
      <span className={color}>{typeof v === 'number' ? Number(v).toLocaleString(undefined, { maximumFractionDigits: 8 }) : (v ?? '—')}</span>
    </div>
  );
}
