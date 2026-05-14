import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createChart } from 'lightweight-charts';
import { api } from '../lib/api.js';

function fmtNum(x, d = 2) {
  if (x == null || Number.isNaN(x)) return '—';
  return Number(x).toLocaleString(undefined, { maximumFractionDigits: d });
}

function fmtDur(sec) {
  if (sec == null) return '—';
  const s = Number(sec);
  if (s < 60) return `${s.toFixed(0)}s`;
  if (s < 3600) return `${(s / 60).toFixed(1)}m`;
  return `${(s / 3600).toFixed(2)}h`;
}

function KV({ l, v }) {
  return (
    <div className="border border-line2 rounded p-2 bg-bg">
      <div className="text-text2 text-[9px] tracking-wider">{l}</div>
      <div className="text-text mt-1 break-all">{v}</div>
    </div>
  );
}

function rowTone(t) {
  const st = t.trade_status;
  if (st === 'OPEN') return 'bg-slate-900/50 text-text2';
  if (st === 'CANCELLED') return 'bg-amber-950/25 text-amber-200/90';
  const p = Number(t.pnl_usd);
  if (Number.isFinite(p)) {
    if (p > 0) return 'bg-emerald-950/35 text-emerald-50';
    if (p < 0) return 'bg-rose-950/40 text-rose-50';
    return 'bg-slate-800/40';
  }
  return '';
}

function StatCard({ label, value, sub }) {
  return (
    <div className="card p-4 border border-line2">
      <div className="font-mono text-[10px] text-text2 tracking-widest">{label}</div>
      <div className="font-display text-2xl text-cyan mt-1">{value}</div>
      {sub && <div className="font-mono text-[10px] text-text2 mt-1">{sub}</div>}
    </div>
  );
}

function EquityPanel({ equity, drawdown }) {
  const refEq = useRef(null);
  const refDd = useRef(null);
  useEffect(() => {
    if (!refEq.current || !refDd.current || !equity?.length) return undefined;
    const c1 = createChart(refEq.current, {
      width: refEq.current.clientWidth,
      height: 220,
      layout: { background: { color: '#060d14' }, textColor: '#9db3c7' },
      grid: { vertLines: { color: '#1a2d42' }, horzLines: { color: '#1a2d42' } },
      rightPriceScale: { borderColor: '#243a52' },
    });
    const s1 = c1.addAreaSeries({ lineColor: '#00d4ff', topColor: 'rgba(0,212,255,0.35)', bottomColor: 'rgba(0,212,255,0.02)' });
    const pts = (equity || [])
      .filter((p) => p.t)
      .map((p) => ({ time: Math.floor(new Date(p.t).getTime() / 1000), value: p.equity }));
    if (pts.length) s1.setData(pts);
    c1.timeScale().fitContent();

    const c2 = createChart(refDd.current, {
      width: refDd.current.clientWidth,
      height: 180,
      layout: { background: { color: '#060d14' }, textColor: '#9db3c7' },
      grid: { vertLines: { color: '#1a2d42' }, horzLines: { color: '#1a2d42' } },
      rightPriceScale: { borderColor: '#243a52' },
    });
    const s2 = c2.addAreaSeries({ lineColor: '#ff5252', topColor: 'rgba(255,82,82,0.35)', bottomColor: 'rgba(255,82,82,0.02)' });
    const dpts = (drawdown || [])
      .filter((p) => p.t)
      .map((p) => ({ time: Math.floor(new Date(p.t).getTime() / 1000), value: p.drawdown_pct }));
    if (dpts.length) s2.setData(dpts);
    c2.timeScale().fitContent();
    const ro = new ResizeObserver(() => {
      c1.applyOptions({ width: refEq.current?.clientWidth || 400 });
      c2.applyOptions({ width: refDd.current?.clientWidth || 400 });
    });
    if (refEq.current) ro.observe(refEq.current);
    return () => {
      ro.disconnect();
      c1.remove();
      c2.remove();
    };
  }, [equity, drawdown]);
  return (
    <div className="grid grid-cols-1 xl:grid-cols-2 gap-4">
      <div>
        <div className="font-mono text-[10px] text-text2 tracking-widest mb-2">EQUITY CURVE (CLOSED TRADES)</div>
        <div ref={refEq} className="w-full rounded border border-line2 overflow-hidden" />
      </div>
      <div>
        <div className="font-mono text-[10px] text-text2 tracking-widest mb-2">DRAWDOWN %</div>
        <div ref={refDd} className="w-full rounded border border-line2 overflow-hidden" />
      </div>
    </div>
  );
}

function TradeDetailModal({ trade, onClose }) {
  const [tab, setTab] = useState('overview');
  if (!trade) return null;
  return (
    <div className="fixed inset-0 bg-bg/85 backdrop-blur z-[60] flex items-center justify-center p-3 overflow-auto" onClick={onClose}>
      <div className="card max-w-5xl w-full max-h-[95vh] overflow-auto scrollbar-thin border border-line2" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between px-4 py-3 border-b border-line2 sticky top-0 bg-bg1 z-10">
          <div className="flex items-center gap-2 flex-wrap">
            <span className="font-display text-2xl text-cyan">{trade.symbol}</span>
            <span className={`font-display text-xl ${trade.direction === 'LONG' ? 'text-green' : 'text-red'}`}>{trade.direction}</span>
            <span className="chip-mute">{trade.timeframe}</span>
            <span className="chip-mute">{trade.trade_status}</span>
          </div>
          <button type="button" className="font-mono text-xs text-text2 hover:text-text px-2 py-1 border border-line2 rounded" onClick={onClose}>CLOSE</button>
        </div>
        <div className="px-3 pt-2 flex gap-2 border-b border-line2">
          {['overview', 'context', 'timeline'].map((k) => (
            <button
              key={k}
              type="button"
              onClick={() => setTab(k)}
              className={`font-mono text-[10px] tracking-widest px-3 py-2 border-b-2 -mb-px ${tab === k ? 'border-cyan text-cyan' : 'border-transparent text-text2'}`}
            >
              {k.toUpperCase()}
            </button>
          ))}
        </div>
        <div className="p-4 space-y-3">
          {tab === 'overview' && (
            <div className="grid grid-cols-2 md:grid-cols-4 gap-3 font-mono text-xs">
              <KV l="Trade ID" v={trade.id} />
              <KV l="Entry" v={fmtNum(trade.entry, 6)} />
              <KV l="Exit" v={trade.exit_price != null ? fmtNum(trade.exit_price, 6) : '—'} />
              <KV l="PnL $" v={trade.pnl_usd != null ? fmtNum(trade.pnl_usd, 2) : '—'} />
              <KV l="PnL %" v={trade.pnl_pct != null ? `${fmtNum(trade.pnl_pct, 3)}%` : '—'} />
              <KV l="RR plan" v={`1:${fmtNum(trade.rr, 2)}`} />
              <KV l="Leverage (model)" v={`${fmtNum(trade.leverage_assumed, 1)}×`} />
              <KV l="Margin $" v={fmtNum(trade.margin_used_usd, 0)} />
              <KV l="Size" v={fmtNum(trade.position_size, 4)} />
              <KV l="Fees" v={fmtNum(trade.fees_usd, 2)} />
              <KV l="Slippage (model)" v={fmtNum(trade.slippage_usd, 2)} />
              <KV l="Exec quality" v={String(trade.execution_quality_score ?? '—')} />
            </div>
          )}
          {tab === 'context' && (
            <div className="space-y-3 font-mono text-[11px] text-text leading-relaxed">
              <div><span className="text-text2">AI · </span>{trade.ai_validation_result}</div>
              <div><span className="text-text2">ENTRY · </span>{trade.reason_for_entry}</div>
              <div><span className="text-text2">EXIT · </span>{trade.reason_for_exit}</div>
              <pre className="bg-bg rounded p-3 text-[10px] overflow-auto max-h-[40vh] text-text2 border border-line2">
                {JSON.stringify(trade.context || {}, null, 2)}
              </pre>
            </div>
          )}
          {tab === 'timeline' && (
            <ol className="space-y-2 border-l border-line2 pl-3 ml-1">
              {(trade.management_timeline || []).map((ev, i) => (
                <li key={i} className="font-mono text-[11px]">
                  <span className="text-cyan">{ev.time}</span>
                  <span className="text-text2 mx-2">{ev.event}</span>
                  <div className="text-text mt-0.5">{ev.detail}</div>
                </li>
              ))}
            </ol>
          )}
        </div>
      </div>
    </div>
  );
}

export default function BacktestLab() {
  const [sym, setSym] = useState('BTC/USDT');
  const [portfolio, setPortfolio] = useState(false);
  const [bars, setBars] = useState(600);
  const [walk, setWalk] = useState(200);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState(null);
  const [pack, setPack] = useState(null);
  const [detail, setDetail] = useState(null);
  const [progMsg, setProgMsg] = useState('');

  const [fSym, setFSym] = useState('');
  const [fSess, setFSess] = useState('ALL');
  const [fReg, setFReg] = useState('ALL');
  const [fGrade, setFGrade] = useState('ALL');
  const [fWL, setFWL] = useState('ALL');
  const [fDir, setFDir] = useState('ALL');
  const [fMinConf, setFMinConf] = useState(0);

  const trades = pack?.trades || [];
  const analytics = pack?.analytics || {};
  const totals = analytics.totals || {};

  const filtered = useMemo(() => {
    return trades.filter((t) => {
      if (fSym && !String(t.symbol).toLowerCase().includes(fSym.toLowerCase())) return false;
      if (fSess !== 'ALL' && String(t.session_type) !== fSess) return false;
      if (fReg !== 'ALL' && String(t.market_regime) !== fReg) return false;
      if (fGrade !== 'ALL' && String(t.setup_grade || '').toUpperCase() !== fGrade) return false;
      if (fDir !== 'ALL' && t.direction !== fDir) return false;
      if (Number(t.confidence) < fMinConf) return false;
      if (fWL === 'W' && !((t.pnl_usd || 0) > 0)) return false;
      if (fWL === 'L' && !((t.pnl_usd || 0) < 0)) return false;
      if (fWL === 'BE' && Number(t.pnl_usd) !== 0) return false;
      return true;
    });
  }, [trades, fSym, fSess, fReg, fGrade, fWL, fDir, fMinConf]);

  const sessions = useMemo(() => ['ALL', ...new Set(trades.map((t) => t.session_type).filter(Boolean))], [trades]);
  const regimes = useMemo(() => ['ALL', ...new Set(trades.map((t) => t.market_regime).filter(Boolean))], [trades]);

  const run = useCallback(async () => {
    setErr(null);
    setPack(null);
    setLoading(true);
    const msgs = portfolio ? ['Merging portfolio…', 'Fetching OHLCV…', 'Walking forward…'] : ['Fetching OHLCV…', 'Walking forward…'];
    let mi = 0;
    const iv = setInterval(() => {
      setProgMsg(msgs[mi % msgs.length]);
      mi += 1;
    }, 700);
    try {
      const tfs = null;
      const data = portfolio
        ? await api.backtestPortfolio(sym, tfs, bars, walk)
        : await api.backtest(sym, tfs, bars, walk);
      setPack(data);
    } catch (e) {
      setErr(String(e.message || e));
    } finally {
      clearInterval(iv);
      setLoading(false);
      setProgMsg('');
    }
  }, [sym, portfolio, bars, walk]);

  const exportCsv = useCallback(() => {
    const cols = [
      'id', 'symbol', 'exchange', 'direction', 'timeframe', 'entry', 'exit_price', 'stop_loss', 'take_profit_1', 'take_profit_2',
      'rr', 'leverage_assumed', 'margin_used_usd', 'position_size', 'notional_usd', 'confidence', 'setup_grade', 'market_regime',
      'session_type', 'opened_at', 'closed_at', 'duration_seconds', 'trade_status', 'pnl_pct', 'pnl_usd', 'pnl_r', 'fees_usd',
      'slippage_usd', 'execution_quality_score', 'ai_validation_result', 'strategy_type', 'reason_for_entry', 'reason_for_exit',
    ];
    const esc = (v) => {
      const s = v == null ? '' : String(v).replace(/"/g, '""');
      return `"${s}"`;
    };
    const lines = [cols.join(',')];
    filtered.forEach((t) => {
      lines.push(cols.map((c) => esc(t[c])).join(','));
    });
    const blob = new Blob([lines.join('\n')], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `apex_backtest_${Date.now()}.csv`;
    a.click();
    URL.revokeObjectURL(url);
  }, [filtered]);

  return (
    <div className="min-h-screen pb-16">
      <div className="mb-6">
        <div className="font-display text-3xl tracking-[0.2em] text-cyan">BACKTEST LAB</div>
        <div className="font-mono text-[10px] text-text2 tracking-widest mt-1">Walk-forward · analytics · execution transparency</div>
      </div>

      <div className="card p-4 border border-line2 mb-6 space-y-3">
        <div className="flex flex-wrap gap-3 items-end">
          <label className="flex flex-col gap-1 font-mono text-[10px] text-text2">
            {portfolio ? 'SYMBOLS (comma)' : 'SYMBOL'}
            <input
              className="bg-bg border border-line2 rounded px-3 py-2 font-mono text-sm text-text min-w-[220px]"
              value={sym}
              onChange={(e) => setSym(e.target.value)}
            />
          </label>
          <label className="flex items-center gap-2 font-mono text-[10px] text-text2 cursor-pointer">
            <input type="checkbox" checked={portfolio} onChange={(e) => setPortfolio(e.target.checked)} />
            Portfolio merge
          </label>
          <label className="flex flex-col gap-1 font-mono text-[10px] text-text2">
            BARS
            <input type="number" className="bg-bg border border-line2 rounded px-2 py-2 w-24 font-mono text-sm" value={bars} min={200} max={2000} onChange={(e) => setBars(Number(e.target.value))} />
          </label>
          <label className="flex flex-col gap-1 font-mono text-[10px] text-text2">
            WALK
            <input type="number" className="bg-bg border border-line2 rounded px-2 py-2 w-24 font-mono text-sm" value={walk} min={50} max={1000} onChange={(e) => setWalk(Number(e.target.value))} />
          </label>
          <button type="button" disabled={loading} onClick={run} className="font-display tracking-widest text-sm px-6 py-2 rounded bg-cyan text-black hover:opacity-90 disabled:opacity-40">
            {loading ? 'RUNNING…' : 'RUN BACKTEST'}
          </button>
          {pack && (
            <button type="button" onClick={exportCsv} className="font-mono text-xs px-4 py-2 border border-line2 rounded hover:border-cyan">
              Export CSV
            </button>
          )}
        </div>
        {loading && <div className="font-mono text-xs text-cyan animate-pulse">{progMsg}</div>}
        {err && <div className="text-red text-sm font-mono">{err}</div>}
        {pack?.meta && (
          <div className="font-mono text-[10px] text-text2 mt-2 border-t border-line2 pt-2">
            Anchor: <span className="text-cyan">{pack.meta.anchor_timeframe}</span>
            {' · '}
            Ladder: {(pack.meta.scan_timeframes || []).join(', ')}
            {' · '}
            Forward {pack.meta.forward_bars} bars · Cooldown {pack.meta.cooldown_bars_after_close} · Min RR ≥ {pack.meta.min_rr_enforced}
          </div>
        )}
      </div>

      {pack && (
        <>
          <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-3 mb-6">
            <StatCard label="TOTAL TRADES" value={totals.trades ?? 0} sub={`closed ${totals.closed ?? 0}`} />
            <StatCard label="WIN RATE" value={`${fmtNum(totals.win_rate, 2)}%`} sub={`PF ${fmtNum(totals.profit_factor, 2)}`} />
            <StatCard label="EXPECTANCY (R)" value={fmtNum(totals.expectancy_r, 4)} sub={`$ ${fmtNum(totals.expectancy_usd, 2)} / trade`} />
            <StatCard label="TOTAL P/L $" value={fmtNum(totals.total_pnl_usd, 0)} sub={`Sharpe ${fmtNum(totals.sharpe, 2)}`} />
            <StatCard label="MAX DD %" value={fmtNum(totals.max_drawdown_pct, 2)} sub={`Sortino ${fmtNum(totals.sortino, 2)}`} />
            <StatCard label="CALMAR PROXY" value={fmtNum(totals.calmar_proxy, 2)} sub="return / max DD" />
            <StatCard label="CONSEC. LOSS" value={totals.consecutive_losses_max ?? 0} sub={`wins streak ${totals.consecutive_wins_max ?? 0}`} />
            <StatCard label="BEST GRADE" value={totals.best_setup_grade || '—'} sub={`worst ${totals.worst_setup_grade || '—'}`} />
            <StatCard label="BEST SESSION" value={totals.best_session || '—'} sub={`avoid ${totals.worst_session || '—'}`} />
            <StatCard label="LOSS RATE" value={`${fmtNum(totals.loss_rate, 2)}%`} sub={`BE ${totals.breakeven ?? 0}`} />
            <StatCard label="AVG HOLD" value={fmtDur(totals.avg_hold_seconds)} sub={`avg RR 1:${fmtNum(totals.avg_rr, 2)}`} />
          </div>

          {Object.keys(analytics.monthly_returns || {}).length > 0 && (
            <div className="card p-3 border border-line2 mb-6">
              <div className="font-mono text-[10px] text-text2 tracking-widest mb-2">MONTHLY P/L (USD, EXIT MONTH)</div>
              <div className="flex flex-wrap gap-2 font-mono text-[10px]">
                {Object.entries(analytics.monthly_returns).map(([m, v]) => (
                  <span key={m} className={`px-2 py-1 rounded border border-line2 ${v >= 0 ? 'text-green' : 'text-red'}`}>
                    {m}: {fmtNum(v, 0)}
                  </span>
                ))}
              </div>
            </div>
          )}
          <EquityPanel equity={analytics.equity_curve} drawdown={analytics.drawdown_curve} />

          <div className="grid grid-cols-1 lg:grid-cols-4 gap-4 mt-6">
            <div className="card p-3 border border-line2">
              <div className="font-mono text-[10px] text-text2 tracking-widest mb-2">PAIR LEADERBOARD</div>
              <div className="space-y-1 font-mono text-[10px] max-h-48 overflow-auto">
                {Object.entries(analytics.by_symbol || {})
                  .sort((a, b) => (b[1].total_pnl_usd || 0) - (a[1].total_pnl_usd || 0))
                  .map(([k, v]) => (
                    <div key={k} className="flex justify-between border-b border-line2 py-1">
                      <span className="text-text truncate mr-2">{k}</span>
                      <span className="text-cyan shrink-0">{v.win_rate}% · ${v.total_pnl_usd} · n={v.trades}</span>
                    </div>
                  ))}
              </div>
            </div>
            <div className="card p-3 border border-line2">
              <div className="font-mono text-[10px] text-text2 tracking-widest mb-2">BY REGIME</div>
              <div className="space-y-1 font-mono text-[10px] max-h-48 overflow-auto">
                {Object.entries(analytics.by_regime || {}).map(([k, v]) => (
                  <div key={k} className="flex justify-between border-b border-line2 py-1">
                    <span className="text-text truncate mr-2">{k}</span>
                    <span className="text-cyan shrink-0">{v.win_rate}% · ${v.total_pnl_usd}</span>
                  </div>
                ))}
              </div>
            </div>
            <div className="card p-3 border border-line2">
              <div className="font-mono text-[10px] text-text2 tracking-widest mb-2">BY SESSION</div>
              <div className="space-y-1 font-mono text-[10px] max-h-48 overflow-auto">
                {Object.entries(analytics.by_session || {}).map(([k, v]) => (
                  <div key={k} className="flex justify-between border-b border-line2 py-1">
                    <span className="text-text truncate mr-2">{k}</span>
                    <span className="text-cyan shrink-0">{v.win_rate}% · ${v.total_pnl_usd}</span>
                  </div>
                ))}
              </div>
            </div>
            <div className="card p-3 border border-line2">
              <div className="font-mono text-[10px] text-text2 tracking-widest mb-2">AI (BACKTEST)</div>
              <div className="font-mono text-[11px] text-text space-y-1">
                <div>Heuristic bucket trades: <span className="text-cyan">{(analytics.ai_buckets?.heuristic_pass) ?? 0}</span></div>
                <div>Win rate (heuristic): <span className="text-cyan">{fmtNum(analytics.ai_buckets?.win_rate_heuristic, 2)}%</span></div>
                <div className="text-text2 text-[9px] mt-2">Full LLM grading matches live scanner; batch backtest uses the same confluence stack without API calls.</div>
              </div>
            </div>
          </div>

          <div className="card p-4 border border-line2 mt-6 space-y-3">
            <div className="font-mono text-[10px] text-text2 tracking-widest">FILTERS</div>
            <div className="flex flex-wrap gap-2 items-center font-mono text-[10px]">
              <input placeholder="symbol contains" className="bg-bg border border-line2 rounded px-2 py-1 text-xs w-36" value={fSym} onChange={(e) => setFSym(e.target.value)} />
              <select className="bg-bg border border-line2 rounded px-2 py-1 text-xs" value={fSess} onChange={(e) => setFSess(e.target.value)}>
                {sessions.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              <select className="bg-bg border border-line2 rounded px-2 py-1 text-xs" value={fReg} onChange={(e) => setFReg(e.target.value)}>
                {regimes.map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              <select className="bg-bg border border-line2 rounded px-2 py-1 text-xs" value={fGrade} onChange={(e) => setFGrade(e.target.value)}>
                {['ALL', 'S', 'A+', 'A', 'B', 'IGNORE'].map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              <select className="bg-bg border border-line2 rounded px-2 py-1 text-xs" value={fWL} onChange={(e) => setFWL(e.target.value)}>
                {['ALL', 'W', 'L', 'BE'].map((s) => <option key={s} value={s}>{s === 'W' ? 'Wins' : s === 'L' ? 'Losses' : s === 'BE' ? 'Flat' : 'ALL'}</option>)}
              </select>
              <select className="bg-bg border border-line2 rounded px-2 py-1 text-xs" value={fDir} onChange={(e) => setFDir(e.target.value)}>
                {['ALL', 'LONG', 'SHORT'].map((s) => <option key={s} value={s}>{s}</option>)}
              </select>
              <label className="text-text2 flex items-center gap-1">
                min conf
                <input type="number" className="w-14 bg-bg border border-line2 rounded px-1 py-0.5 text-xs" value={fMinConf} onChange={(e) => setFMinConf(Number(e.target.value))} />
              </label>
              <span className="text-text2">rows: {filtered.length}</span>
            </div>
          </div>

          <div className="mt-4 overflow-x-auto border border-line2 rounded">
            <table className="min-w-[2400px] w-full text-left font-mono text-[10px]">
              <thead className="bg-bg1 text-text2 sticky top-0 z-[1]">
                <tr>
                  {[
                    'ID', 'Symbol', 'Dir', 'Exch', 'Entry', 'Exit', 'SL', 'TP1', 'TP2', 'RR', 'Lev', 'Margin$', 'Size', 'Conf', 'Grade',
                    'Regime', 'Session', 'Opened', 'Closed', 'Dur', 'Status', 'PnL%', 'PnL$', 'Fees', 'Slip', 'XQ', 'AI', 'Strat', 'Entry reason',
                  ].map((h) => (
                    <th key={h} className="px-2 py-2 border-b border-line2 whitespace-nowrap">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {filtered.map((t) => (
                  <tr key={t.id} className={`cursor-pointer border-b border-line2/60 hover:brightness-125 ${rowTone(t)}`} onClick={() => setDetail(t)}>
                    <td className="px-2 py-1 max-w-[72px] truncate">{t.id?.slice(0, 8)}</td>
                    <td className="px-2 py-1">{t.symbol}</td>
                    <td className="px-2 py-1">{t.direction}</td>
                    <td className="px-2 py-1">{t.exchange}</td>
                    <td className="px-2 py-1">{fmtNum(t.entry, 6)}</td>
                    <td className="px-2 py-1">{t.exit_price != null ? fmtNum(t.exit_price, 6) : '—'}</td>
                    <td className="px-2 py-1">{fmtNum(t.stop_loss, 6)}</td>
                    <td className="px-2 py-1">{fmtNum(t.take_profit_1, 6)}</td>
                    <td className="px-2 py-1">{fmtNum(t.take_profit_2, 6)}</td>
                    <td className="px-2 py-1">{fmtNum(t.rr, 2)}</td>
                    <td className="px-2 py-1">{fmtNum(t.leverage_assumed, 1)}</td>
                    <td className="px-2 py-1">{fmtNum(t.margin_used_usd, 0)}</td>
                    <td className="px-2 py-1">{fmtNum(t.position_size, 4)}</td>
                    <td className="px-2 py-1">{fmtNum(t.confidence, 1)}</td>
                    <td className="px-2 py-1">{t.setup_grade}</td>
                    <td className="px-2 py-1 max-w-[100px] truncate">{t.market_regime}</td>
                    <td className="px-2 py-1 max-w-[90px] truncate">{t.session_type}</td>
                    <td className="px-2 py-1 whitespace-nowrap">{t.opened_at?.slice(0, 19)}</td>
                    <td className="px-2 py-1 whitespace-nowrap">{t.closed_at?.slice(0, 19) || '—'}</td>
                    <td className="px-2 py-1">{fmtDur(t.duration_seconds)}</td>
                    <td className="px-2 py-1">{t.trade_status}</td>
                    <td className="px-2 py-1">{t.pnl_pct != null ? `${fmtNum(t.pnl_pct, 3)}%` : '—'}</td>
                    <td className="px-2 py-1">{t.pnl_usd != null ? fmtNum(t.pnl_usd, 2) : '—'}</td>
                    <td className="px-2 py-1">{fmtNum(t.fees_usd, 2)}</td>
                    <td className="px-2 py-1">{fmtNum(t.slippage_usd, 2)}</td>
                    <td className="px-2 py-1">{t.execution_quality_score ?? '—'}</td>
                    <td className="px-2 py-1 max-w-[120px] truncate" title={t.ai_validation_result}>{t.ai_validation_result}</td>
                    <td className="px-2 py-1">{t.strategy_type}</td>
                    <td className="px-2 py-1 max-w-[200px] truncate" title={t.reason_for_entry}>{t.reason_for_entry}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}

      {detail && <TradeDetailModal trade={detail} onClose={() => setDetail(null)} />}
    </div>
  );
}
