import { useEffect, useRef } from 'react';
import { createChart } from 'lightweight-charts';
import { api } from '../lib/api.js';

function dirColor(d) {
  return d === 'LONG' ? 'text-green' : 'text-red';
}

/** Enough decimals so ENTRY/SL/TP axis labels differ on sub-$10 assets (e.g. FIL ~1.045). */
function candlestickPriceFormat(refPrice) {
  const p = Math.abs(Number(refPrice)) || 1;
  if (p >= 1000) return { type: 'price', precision: 2, minMove: 0.01 };
  if (p >= 100) return { type: 'price', precision: 2, minMove: 0.01 };
  if (p >= 10) return { type: 'price', precision: 3, minMove: 0.001 };
  if (p >= 1) return { type: 'price', precision: 4, minMove: 0.0001 };
  if (p >= 0.01) return { type: 'price', precision: 6, minMove: 0.000001 };
  return { type: 'price', precision: 8, minMove: 1e-8 };
}

function ChartView({ symbol, timeframe, entry, sl, tp1, tp2 }) {
  const ref = useRef(null);
  useEffect(() => {
    let chart;
    let series;
    let ro;
    let mounted = true;
    const refPx = Math.max(
      Math.abs(Number(entry)) || 0,
      Math.abs(Number(sl)) || 0,
      Math.abs(Number(tp1)) || 0,
      Math.abs(Number(tp2)) || 0,
      1e-12,
    );
    const priceFormat = candlestickPriceFormat(refPx);
    api.ohlcv(symbol, timeframe, 200).then((rows) => {
      if (!mounted || !ref.current) return;
      chart = createChart(ref.current, {
        width: ref.current.clientWidth,
        height: 360,
        layout: { background: { color: '#060d14' }, textColor: '#b4c9d9' },
        grid: { vertLines: { color: '#1a2d42' }, horzLines: { color: '#1a2d42' } },
        rightPriceScale: { borderColor: '#243a52' },
        timeScale: { borderColor: '#243a52', timeVisible: true, secondsVisible: false },
        crosshair: { mode: 1 },
      });
      series = chart.addCandlestickSeries({
        upColor: '#00e676', downColor: '#ff1744',
        borderUpColor: '#00e676', borderDownColor: '#ff1744',
        wickUpColor: '#00e676', wickDownColor: '#ff1744',
        priceFormat,
      });
      series.setData(rows);
      series.createPriceLine({ price: entry, color: '#00d4ff', lineStyle: 0, lineWidth: 1, axisLabelVisible: true, title: 'ENTRY' });
      series.createPriceLine({ price: sl,    color: '#ff1744', lineStyle: 2, lineWidth: 1, axisLabelVisible: true, title: 'SL' });
      series.createPriceLine({ price: tp1,   color: '#00e676', lineStyle: 1, lineWidth: 1, axisLabelVisible: true, title: 'TP1' });
      series.createPriceLine({ price: tp2,   color: '#00e676', lineStyle: 1, lineWidth: 1, axisLabelVisible: true, title: 'TP2' });
      chart.timeScale().fitContent();
      ro = new ResizeObserver(() => {
        if (ref.current && chart) chart.applyOptions({ width: ref.current.clientWidth });
      });
      ro.observe(ref.current);
    }).catch(() => {});
    return () => {
      mounted = false;
      ro?.disconnect();
      chart?.remove();
    };
  }, [symbol, timeframe, entry, sl, tp1, tp2]);

  return <div ref={ref} className="w-full" />;
}

export default function SignalDetail({ signal, onClose }) {
  if (!signal) return null;
  const tfsMap = signal.timeframes || {};
  const aiPayload = signal.ai_payload || {};

  return (
    <div className="fixed inset-0 bg-bg/80 backdrop-blur-sm z-50 flex items-center justify-center p-4 overflow-auto" onClick={onClose}>
      <div className="card max-w-[1280px] w-full max-h-[92vh] overflow-auto scrollbar-thin" onClick={(e) => e.stopPropagation()}>
        <div className="flex items-center justify-between px-5 py-4 border-b border-line2 sticky top-0 bg-bg1 z-10">
          <div className="flex items-center gap-3 flex-wrap">
            <div className="font-display text-3xl tracking-widest text-cyan">{signal.symbol}</div>
            <span className={`font-display tracking-widest text-2xl ${dirColor(signal.direction)}`}>{signal.direction}</span>
            <span className="chip-mute">{signal.timeframe}</span>
            {signal.setup_grade && <span className="chip-green">{signal.setup_grade}</span>}
            <span className="chip-gold">{(signal.confidence ?? 0).toFixed(1)}%</span>
            <span className="chip-cyan">1:{(signal.rr || 0).toFixed(2)}</span>
            {signal.status === 'WAITING' || (signal.status === 'ACTIVE' && !signal.entry_filled) ? (
              <span className="chip-gold">WAITING ENTRY</span>
            ) : (
              <span className="chip-mute">{signal.status === 'ACTIVE' ? 'IN_TRADE' : signal.status}</span>
            )}
            {signal.breakeven_active && <span className="chip-cyan">BREAK-EVEN</span>}
            {signal.trailing_active && <span className="chip-cyan">TRAILING</span>}
          </div>
          <button onClick={onClose} className="font-mono text-text2 hover:text-text text-sm px-3 py-1 border border-line2 rounded">✕ CLOSE</button>
        </div>

        <div className="grid grid-cols-12 gap-4 p-5">
          <div className="col-span-12 lg:col-span-8 card overflow-hidden">
            <ChartView
              symbol={signal.symbol}
              timeframe={signal.timeframe}
              entry={signal.entry}
              sl={signal.stop_loss}
              tp1={signal.take_profit_1}
              tp2={signal.take_profit_2}
            />
          </div>

          <div className="col-span-12 lg:col-span-4 flex flex-col gap-4">
            <Block title="TRADE PLAN">
              <KV label="Entry"    value={signal.entry} accent="cyan" />
              <KV label="Stop"     value={signal.stop_loss} accent="red" />
              {signal.original_stop_loss != null && Number(signal.original_stop_loss) !== Number(signal.stop_loss) && (
                <KV label="Original Stop" value={signal.original_stop_loss} accent="" />
              )}
              <KV label="TP1"      value={signal.take_profit_1} accent="green" />
              <KV label="TP2"      value={signal.take_profit_2} accent="green" />
              <KV label="RR"       value={`1:${(signal.rr || 0).toFixed(2)}`} accent="cyan" />
              <KV label="Position" value={signal.position_size} />
              <KV label="Last"     value={signal.last_price} />
              <KV label="PnL %"    value={signal.pnl_pct != null ? `${Number(signal.pnl_pct).toFixed(2)}%` : '—'}
                  accent={signal.pnl_pct == null ? '' : signal.pnl_pct >= 0 ? 'green' : 'red'} />
            </Block>

            <Block title="INSTITUTIONAL CONTEXT">
              <KV label="Setup grade"  value={signal.setup_grade || '—'} accent="cyan" />
              <KV label="Market regime" value={signal.market_regime || '—'} />
              <KV label="Session"      value={signal.session || '—'} />
              <KV label="P/D location" value={signal.pd_location || '—'} />
              <KV label="BTC alignment" value={signal.btc_alignment || '—'} />
              <KV label="Fakeout risk" value={signal.fakeout_risk || '—'}
                  accent={signal.fakeout_risk === 'high' ? 'red' : signal.fakeout_risk === 'low' ? 'green' : ''} />
            </Block>

            <Block title="EXECUTION & RESULT">
              <KV label="Entry traded" value={signal.entry_filled ? 'Yes (wick touched signal entry)' : 'No — SL/TP only count after fill'} />
              <KV label="Entry filled at" value={signal.entry_filled_at ? new Date(signal.entry_filled_at).toLocaleString() : '—'} />
              <KV label="TP1 hit at" value={signal.tp1_hit_at ? new Date(signal.tp1_hit_at).toLocaleString() : '—'} />
              <KV label="Break-even active" value={signal.breakeven_active ? 'Yes (SL → entry)' : 'No'} />
              <KV label="Trailing active" value={signal.trailing_active ? 'Yes (ATR trail)' : 'No'} />
              <KV label="Exit price" value={signal.exit_price != null ? signal.exit_price : '—'} accent="cyan" />
              <KV
                label="Hold time"
                value={
                  signal.hold_duration_hours != null
                    ? `${Number(signal.hold_duration_hours).toFixed(3)} h`
                    : signal.hold_duration_seconds != null
                      ? `${(Number(signal.hold_duration_seconds) / 3600).toFixed(3)} h`
                      : '—'
                }
              />
              <KV
                label="Realized PnL (USD est.)"
                value={
                  signal.pnl_usd != null
                    ? `${Number(signal.pnl_usd) >= 0 ? '+' : ''}$${Math.abs(Number(signal.pnl_usd)).toLocaleString(undefined, { maximumFractionDigits: 2 })}`
                    : '—'
                }
                accent={signal.pnl_usd == null ? '' : Number(signal.pnl_usd) >= 0 ? 'green' : 'red'}
              />
              <KV label="Closed at" value={signal.closed_at ? new Date(signal.closed_at).toLocaleString() : '—'} />
            </Block>

            <Block title="AI ANALYST">
              {aiPayload.provider ? (
                <>
                  <KV label="Provider" value={aiPayload.provider} />
                  <KV label="Grade"    value={aiPayload.grade || '—'} accent="cyan" />
                  <KV label="Verdict"  value={aiPayload.verdict} />
                  <KV label="Fakeout"  value={aiPayload.fakeout_risk}
                      accent={aiPayload.fakeout_risk === 'high' ? 'red' : aiPayload.fakeout_risk === 'low' ? 'green' : ''} />
                  <KV label="Sentiment" value={aiPayload.sentiment} />
                  {aiPayload.summary && (
                    <p className="text-text2 text-[12px] mt-2 leading-relaxed border-t border-line/50 pt-2">
                      {aiPayload.summary}
                    </p>
                  )}
                  {aiPayload.invalidation && (
                    <p className="text-text2 text-[11px] mt-1"><span className="text-red">Invalidation:</span> {aiPayload.invalidation}</p>
                  )}
                </>
              ) : (
                <p className="text-text2 text-[11px] font-mono">No AI payload (heuristic mode).</p>
              )}
            </Block>
          </div>

          <div className="col-span-12 card p-4">
            <div className="font-mono text-[10px] tracking-widest text-text2 mb-2">CONFLUENCES</div>
            <div className="flex flex-wrap gap-2">
              {(signal.confluences || []).map((c, i) => (
                <span key={i} className="chip-cyan">{c}</span>
              ))}
            </div>
            {signal.setup_reason && (
              <p className="mt-3 text-text2 text-[12px] leading-relaxed">{signal.setup_reason}</p>
            )}
          </div>

          <div className="col-span-12 grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
            {Object.entries(tfsMap).map(([tf, ta]) => (
              <div key={tf} className="card p-3">
                <div className="flex items-center justify-between">
                  <div className="font-display text-lg tracking-widest text-cyan">{tf}</div>
                  <span className={`chip ${ta.directional_score > 0 ? 'chip-green' : ta.directional_score < 0 ? 'chip-red' : 'chip-mute'}`}>
                    {ta.directional_score >= 0 ? '+' : ''}{(ta.directional_score || 0).toFixed(2)}
                  </span>
                </div>
                <div className="font-mono text-[11px] text-text2 mt-2 space-y-0.5">
                  <div>Trend: <span className="text-text">{ta.smc?.trend}</span></div>
                  <div>Regime: <span className="text-text">{ta.regime?.label || '—'}</span></div>
                  <div>P/D: <span className="text-text">{ta.pd_zones?.location || '—'}</span></div>
                  <div>RSI: <span className="text-text">{ta.indicators?.rsi}</span> {ta.indicators?.rsi_div && <span className="text-gold">· {ta.indicators.rsi_div} div</span>}</div>
                  <div>EMA: <span className="text-text">{ta.indicators?.ema_trend}</span> {ta.indicators?.ema_cross && <span className="text-cyan">· {ta.indicators.ema_cross} X</span>}</div>
                  <div>MACD: <span className="text-text">{ta.indicators?.macd_cross || '—'}</span>{ta.divergences?.macd && <span className="text-gold"> · {ta.divergences.macd} div</span>}</div>
                  <div>BOS/CHOCH: <span className="text-text">{ta.smc?.last_structure ? `${ta.smc.last_structure.kind} ${ta.smc.last_structure.direction}` : '—'}</span></div>
                  <div>Sweep: <span className="text-text">{ta.smc?.liquidity_sweep || ta.liquidity?.engineered_sweep || '—'}</span></div>
                  <div>OF agg: <span className="text-text">{ta.order_flow?.aggression || '—'}</span>{ta.order_flow?.cvd_divergence && <span className="text-gold"> · CVD {ta.order_flow.cvd_divergence}</span>}</div>
                  <div>BSL/SSL: <span className="text-text">{ta.liquidity?.buy_side_pools?.length ?? 0} / {ta.liquidity?.sell_side_pools?.length ?? 0}</span></div>
                  <div>ATR%: <span className="text-text">{ta.indicators?.atr_pct}</span></div>
                  {ta.fake_breakout?.risk_score > 0 && (
                    <div>Fake risk: <span className={ta.fake_breakout.is_fake ? 'text-red' : 'text-text'}>{(ta.fake_breakout.risk_score * 100).toFixed(0)}%</span></div>
                  )}
                </div>
                {ta.patterns?.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-2">
                    {ta.patterns.map((p, i) => (
                      <span key={i} className={`text-[9px] font-mono px-1.5 py-0.5 rounded border ${
                        p.direction === 'bull' ? 'border-green/40 text-green' :
                        p.direction === 'bear' ? 'border-red/40 text-red' : 'border-line2 text-text2'
                      }`}>{p.name}</span>
                    ))}
                  </div>
                )}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

function Block({ title, children }) {
  return (
    <div className="card p-4">
      <div className="font-mono text-[10px] tracking-widest text-text2 mb-3 pb-2 border-b border-line/60">{title}</div>
      <div className="space-y-1.5">{children}</div>
    </div>
  );
}

function KV({ label, value, accent }) {
  const color =
    accent === 'green' ? 'text-green' :
    accent === 'red'   ? 'text-red'   :
    accent === 'cyan'  ? 'text-cyan'  :
    accent === ''      ? 'text-text'  :
                         'text-text';
  return (
    <div className="flex justify-between text-[12px] font-mono">
      <span className="text-text2">{label}</span>
      <span className={color}>{typeof value === 'number' ? Number(value).toLocaleString(undefined, { maximumFractionDigits: 8 }) : value ?? '—'}</span>
    </div>
  );
}
