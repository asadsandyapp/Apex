/**
 * Confidence heatmap — last 20 signals grouped by symbol.
 * Colour intensity ∝ confidence; outline shows direction.
 */
export default function HeatmapPanel({ signals }) {
  const recent = (signals || []).slice(0, 30);
  return (
    <div className="card p-4">
      <div className="flex items-center justify-between mb-2">
        <div className="font-mono text-[10px] tracking-widest text-text2">AI CONFIDENCE HEATMAP</div>
        <div className="font-mono text-[10px] text-text2">{recent.length} recent</div>
      </div>
      {recent.length === 0 ? (
        <p className="text-text2 text-[11px] font-mono">No signals yet.</p>
      ) : (
        <div className="grid grid-cols-4 sm:grid-cols-5 gap-1.5">
          {recent.map((s) => {
            const conf = s.confidence || 0;
            const intensity = Math.max(0.15, Math.min(1, conf / 100));
            const isLong = s.direction === 'LONG';
            const bg = isLong
              ? `rgba(0, 230, 118, ${intensity * 0.55})`
              : `rgba(255, 23, 68, ${intensity * 0.55})`;
            const border = isLong ? '#00e676' : '#ff1744';
            return (
              <div key={s.id}
                   title={`${s.symbol} ${s.direction} ${conf.toFixed(1)}% · ${s.status}`}
                   style={{ background: bg, borderColor: border }}
                   className="rounded border px-1 py-1.5 text-[10px] font-mono">
                <div className="text-text truncate">{s.symbol.split('/')[0]}</div>
                <div className={isLong ? 'text-green' : 'text-red'}>{conf.toFixed(0)}%</div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
