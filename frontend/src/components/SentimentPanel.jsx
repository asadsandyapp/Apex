export default function SentimentPanel({ overview }) {
  const fng = overview?.fear_and_greed;
  const trending = overview?.trending || [];
  const value = fng?.value;
  const color = value == null ? '#8aa8bd' :
    value <= 24 ? '#ff1744' :
    value <= 44 ? '#ffc400' :
    value <= 55 ? '#b4c9d9' :
    value <= 75 ? '#00e676' :
                  '#00d4ff';

  return (
    <div className="card p-4">
      <div className="font-mono text-[10px] tracking-widest text-text2 mb-3">SENTIMENT</div>
      <div className="flex items-center gap-4">
        <div className="relative w-24 h-24">
          <svg viewBox="0 0 36 36" className="w-full h-full">
            <path d="M18 2.0845 a 15.9155 15.9155 0 0 1 0 31.831 a 15.9155 15.9155 0 0 1 0 -31.831"
                  fill="none" stroke="#243a52" strokeWidth="2.5" />
            <path d="M18 2.0845 a 15.9155 15.9155 0 0 1 0 31.831 a 15.9155 15.9155 0 0 1 0 -31.831"
                  fill="none"
                  stroke={color}
                  strokeWidth="2.5"
                  strokeDasharray={`${value ?? 0}, 100`}
                  strokeLinecap="round" />
          </svg>
          <div className="absolute inset-0 flex flex-col items-center justify-center">
            <div className="font-display text-2xl" style={{ color }}>{value ?? '—'}</div>
            <div className="font-mono text-[8px] tracking-widest text-text2">F&amp;G</div>
          </div>
        </div>
        <div className="flex-1">
          <div className="font-display text-lg tracking-widest" style={{ color }}>{fng?.label || 'unknown'}</div>
          <div className="font-mono text-[10px] text-text2 tracking-widest mt-1">FEAR &amp; GREED · alternative.me</div>
        </div>
      </div>

      {trending.length > 0 && (
        <div className="mt-4">
          <div className="font-mono text-[9px] tracking-widest text-text2 mb-1.5">TRENDING (CoinGecko)</div>
          <div className="flex flex-wrap gap-1.5">
            {trending.map((t, i) => (
              <span key={i} className="chip-mute">{t}</span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
