function statusColor(row) {
  if (row?.status === 'WAITING' || (row?.status === 'ACTIVE' && !row?.entry_filled)) return 'chip-gold';
  switch (row?.status) {
    case 'IN_TRADE':
    case 'ACTIVE':  return 'chip-cyan';
    case 'HIT_TP1':
    case 'HIT_TP2': return 'chip-green';
    case 'HIT_SL':  return 'chip-red';
    case 'EXPIRED':
    case 'CANCELLED': return 'chip-mute';
    default:        return 'chip-mute';
  }
}

function statusLabel(s) {
  if (s.status === 'WAITING' || (s.status === 'ACTIVE' && !s.entry_filled)) return 'WAIT';
  if (s.status === 'IN_TRADE' || s.status === 'ACTIVE') return 'LIVE';
  if (!s.status) return '—';
  return s.status.replace('HIT_', '');
}

function gradeChip(g) {
  const up = (g || '').toUpperCase();
  switch (up) {
    case 'S':       return 'chip-green';
    case 'A+':      return 'chip-cyan';
    case 'A':       return 'chip-cyan';
    case 'B':       return 'chip-gold';
    case 'IGNORE':  return 'chip-mute';
    default:        return 'chip-mute';
  }
}

function dirColor(d) {
  return d === 'LONG' ? 'text-green' : 'text-red';
}

function fmtPrice(v) {
  if (v == null) return '—';
  const n = Number(v);
  if (n > 1000) return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (n > 10)   return n.toFixed(3);
  if (n > 0.1)  return n.toFixed(4);
  return n.toFixed(6);
}

function fmtTime(iso) {
  if (!iso) return '—';
  const d = new Date(iso);
  return d.toLocaleString(undefined, { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit' });
}

function fmtHoldHours(s) {
  if (s.hold_duration_hours != null) {
    const h = Number(s.hold_duration_hours);
    if (!Number.isNaN(h)) return `${h.toFixed(2)}h`;
  }
  if (s.hold_duration_seconds != null) {
    const sec = Number(s.hold_duration_seconds);
    if (!Number.isNaN(sec)) return `${(sec / 3600).toFixed(2)}h`;
  }
  return '—';
}

function fmtUsd(v) {
  if (v == null || v === '') return '—';
  const n = Number(v);
  if (Number.isNaN(n)) return '—';
  const sign = n >= 0 ? '+' : '';
  return `${sign}$${Math.abs(n).toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
}

function entryLabel(s) {
  const open = s.status === 'WAITING' || s.status === 'ACTIVE' || s.status === 'IN_TRADE';
  if (!open) return s.entry_filled ? '✓' : '—';
  return s.entry_filled ? '✓' : '…';
}

export default function SignalTable({
  signals,
  filterTf, setFilterTf,
  filterStatus, setFilterStatus,
  filterSide, setFilterSide,
  filterGrade, setFilterGrade,
  tfOptions, statusOptions, gradeOptions,
  onSelect, selectedId,
}) {
  return (
    <div className="card overflow-hidden">
      <div className="flex items-center justify-between px-4 py-3 border-b border-line2">
        <div className="flex items-center gap-2">
          <span className="font-display text-xl tracking-widest text-cyan">SIGNALS</span>
          <span className="font-mono text-[10px] text-text2 tracking-widest">· {signals.length} shown</span>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          <FilterGroup label="TF" options={tfOptions} value={filterTf} setValue={setFilterTf} />
          <FilterGroup label="SIDE" options={['ALL', 'LONG', 'SHORT']} value={filterSide} setValue={setFilterSide} />
          {gradeOptions && <FilterGroup label="GRADE" options={gradeOptions} value={filterGrade} setValue={setFilterGrade} />}
          <FilterGroup label="STATUS" options={statusOptions} value={filterStatus} setValue={setFilterStatus} />
        </div>
      </div>
      <div className="max-h-[560px] overflow-auto scrollbar-thin">
        <table className="w-full text-[12px] font-mono">
          <thead className="text-text2 text-[10px] tracking-widest sticky top-0 bg-bg1 z-10">
            <tr className="border-b border-line2">
              <th className="text-left px-3 py-2.5">TIME</th>
              <th className="text-left px-3 py-2.5">SYMBOL</th>
              <th className="text-center px-2 py-2.5">GRADE</th>
              <th className="text-left px-3 py-2.5">SIDE</th>
              <th className="text-left px-3 py-2.5">TF</th>
              <th className="text-center px-2 py-2.5">@ENTRY</th>
              <th className="text-right px-3 py-2.5">ENTRY</th>
              <th className="text-right px-3 py-2.5">SL</th>
              <th className="text-right px-3 py-2.5">TP1 / TP2</th>
              <th className="text-right px-3 py-2.5">RR</th>
              <th className="text-right px-3 py-2.5">CONF</th>
              <th className="text-left px-3 py-2.5">REGIME</th>
              <th className="text-left px-3 py-2.5">SESSION</th>
              <th className="text-right px-3 py-2.5">HOLD</th>
              <th className="text-right px-3 py-2.5">PNL $</th>
              <th className="text-right px-3 py-2.5">PNL %</th>
              <th className="text-right px-3 py-2.5">STATUS</th>
            </tr>
          </thead>
          <tbody>
            {signals.length === 0 && (
              <tr><td colSpan={17} className="text-center py-10 text-text2 font-mono text-[11px] tracking-widest">
                NO SIGNALS YET · waiting for high-confidence setups…
              </td></tr>
            )}
            {signals.map((s) => (
              <tr
                key={s.id}
                onClick={() => onSelect(s)}
                className={`border-b border-line/60 hover:bg-bg2 cursor-pointer transition-colors ${selectedId === s.id ? 'bg-bg2' : ''}`}
              >
                <td className="px-3 py-2.5 text-text3">{fmtTime(s.created_at)}</td>
                <td className="px-3 py-2.5 text-text font-semibold">{s.symbol}</td>
                <td className="px-2 py-2.5 text-center"><span className={gradeChip(s.setup_grade)}>{s.setup_grade || '—'}</span></td>
                <td className={`px-3 py-2.5 font-display tracking-widest ${dirColor(s.direction)}`}>{s.direction}</td>
                <td className="px-3 py-2.5 text-text2">{s.timeframe}</td>
                <td className="px-2 py-2.5 text-center font-mono text-[11px]" title={s.entry_filled_at || 'Not filled at signal entry yet'}>
                  <span className={s.entry_filled ? 'text-green' : (s.status === 'WAITING' || s.status === 'ACTIVE') ? 'text-gold' : 'text-text3'}>{entryLabel(s)}</span>
                </td>
                <td className="px-3 py-2.5 text-right">{fmtPrice(s.entry)}</td>
                <td className={`px-3 py-2.5 text-right text-red/90 ${s.breakeven_active ? 'underline decoration-dotted' : ''}`} title={s.breakeven_active ? 'Break-even active' : ''}>{fmtPrice(s.stop_loss)}</td>
                <td className="px-3 py-2.5 text-right text-green/90">{fmtPrice(s.take_profit_1)} <span className="text-text3">/</span> {fmtPrice(s.take_profit_2)}</td>
                <td className="px-3 py-2.5 text-right text-cyan">1:{(s.rr || 0).toFixed(2)}</td>
                <td className="px-3 py-2.5 text-right text-gold">{(s.confidence || 0).toFixed(1)}%</td>
                <td className="px-3 py-2.5 text-text2 truncate max-w-[100px]" title={s.market_regime}>{s.market_regime || '—'}</td>
                <td className="px-3 py-2.5 text-text2">{s.session || '—'}</td>
                <td className="px-3 py-2.5 text-right text-text2">{fmtHoldHours(s)}</td>
                <td className={`px-3 py-2.5 text-right font-mono ${
                  s.pnl_usd == null ? 'text-text3' : s.pnl_usd >= 0 ? 'text-green' : 'text-red'
                }`}>{fmtUsd(s.pnl_usd)}</td>
                <td className={`px-3 py-2.5 text-right ${s.pnl_pct >= 0 ? 'text-green' : 'text-red'}`}>{s.pnl_pct != null ? `${Number(s.pnl_pct).toFixed(2)}%` : '—'}</td>
                <td className="px-3 py-2.5 text-right">
                  <span className={statusColor(s)}>{statusLabel(s)}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function FilterGroup({ label, options, value, setValue }) {
  return (
    <div className="flex items-center gap-1">
      <span className="font-mono text-[9px] text-text2 tracking-widest pr-1">{label}</span>
      <div className="flex flex-wrap gap-1">
        {options.map((opt) => (
          <button
            key={opt}
            onClick={() => setValue(opt)}
            className={`font-mono text-[10px] px-2 py-1 rounded border tracking-widest transition-colors ${
              value === opt
                ? 'bg-cyan/10 border-cyan text-cyan'
                : 'bg-bg2 border-line2 text-text2 hover:text-text hover:border-line'
            }`}
          >{opt}</button>
        ))}
      </div>
    </div>
  );
}
