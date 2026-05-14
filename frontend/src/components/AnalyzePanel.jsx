import { useState } from 'react';
import { api } from '../lib/api.js';

const QUICK = ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'BNBUSDT', 'XRPUSDT', 'AVAXUSDT'];
const TFS = ['5m', '15m', '1h', '4h', '1d'];

export default function AnalyzePanel() {
  const [sym, setSym] = useState('BTCUSDT');
  const [tfs, setTfs] = useState(['15m', '1h', '4h']);
  const [useAi, setUseAi] = useState(true);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState('');
  const [result, setResult] = useState(null);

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
    <div className="card p-4">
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
                </div>
                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 mb-2 text-[12px] font-mono">
                  <Row k="Entry" v={result.signal.entry} accent="cyan" />
                  <Row k="SL"    v={result.signal.stop_loss} accent="red" />
                  <Row k="TP1"   v={result.signal.take_profit_1} accent="green" />
                  <Row k="TP2"   v={result.signal.take_profit_2} accent="green" />
                </div>
                <div className="flex flex-wrap gap-1.5 mb-2">
                  {(result.signal.confluences || []).map((c, i) => (
                    <span key={i} className="chip-cyan">{c}</span>
                  ))}
                </div>
                {result.signal.ai?.summary && (
                  <p className="text-text2 text-[12px] leading-relaxed border-t border-line/50 pt-2 mt-1">
                    <span className="text-text2 font-mono text-[10px] tracking-widest">AI · </span>
                    {result.signal.ai.summary}
                  </p>
                )}
              </div>
            ) : (
              <div className="card p-3 bg-bg2/50">
                <div className="font-mono text-[10px] tracking-widest text-gold">NO SIGNAL · gating thresholds not met</div>
                <p className="text-text2 text-[12px] mt-2">
                  Multi-TF score: <span className="font-mono text-text">{result.analysis.weighted_score}</span> ·
                  HTF bias: <span className="font-mono text-text">{result.analysis.htf_bias}</span>
                </p>
                <p className="text-text2 text-[11px] mt-1 leading-relaxed">
                  Either the confluence stack is too thin, the proposed direction conflicts with the higher-timeframe bias, or the 1:3 RR target couldn't be reached while keeping the stop beyond structure.
                </p>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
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
