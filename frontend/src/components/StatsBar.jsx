function Stat({ label, value, accent = 'cyan' }) {
  const color =
    accent === 'green' ? 'text-green' :
    accent === 'red'   ? 'text-red'   :
    accent === 'gold'  ? 'text-gold'  :
                         'text-cyan';
  return (
    <div className="card px-4 py-3 flex flex-col gap-1.5 min-w-[120px]">
      <div className="stat-label">{label}</div>
      <div className={`font-display text-3xl tracking-wider leading-none ${color}`}>{value}</div>
    </div>
  );
}

export default function StatsBar({ stats, scanner }) {
  const pnl = stats?.total_realized_pnl_usd;
  const pnlStr = pnl == null ? '—' : `${pnl >= 0 ? '+' : ''}${Number(pnl).toLocaleString(undefined, { maximumFractionDigits: 0 })}`;
  const pnlAccent = pnl == null ? 'cyan' : pnl >= 0 ? 'green' : 'red';
  const byGrade = stats?.by_grade || {};
  const sCount = byGrade.S ?? 0;
  const aPlusCount = byGrade['A+'] ?? 0;
  return (
    <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-12 gap-3 mt-5">
      <Stat label="Total Signals"   value={stats?.total ?? '—'} />
      <Stat label="Waiting"         value={stats?.waiting ?? '—'} accent="gold" />
      <Stat label="In Trade"        value={stats?.in_trade ?? '—'} accent="cyan" />
      <Stat label="TP Hits"         value={(stats?.hit_tp1 ?? 0) + (stats?.hit_tp2 ?? 0)} accent="green" />
      <Stat label="SL Hits"         value={stats?.hit_sl ?? '—'} accent="red" />
      <Stat label="S / A+"          value={`${sCount} / ${aPlusCount}`} accent="green" />
      <Stat label="Win Rate"        value={stats?.win_rate != null ? `${stats.win_rate}%` : '—'} accent="green" />
      <Stat label="Σ Realized $"    value={pnlStr} accent={pnlAccent} />
      <Stat label="Realized trades" value={stats?.realized_trades ?? '—'} />
      <Stat label="Avg Confidence"  value={stats?.avg_confidence != null ? `${stats.avg_confidence}%` : '—'} />
      <Stat label="Avg RR"          value={stats?.avg_rr ? `1:${stats.avg_rr}` : '—'} />
      <Stat label="Scanned"         value={scanner?.market_overview?.scanned ?? scanner?.scanned_symbols?.length ?? '—'} />
    </div>
  );
}
