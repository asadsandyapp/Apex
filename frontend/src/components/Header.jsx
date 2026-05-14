import { useEffect, useState } from 'react';

function timeAgo(ts) {
  if (!ts) return '—';
  const diff = Math.max(0, (Date.now() - ts) / 1000);
  if (diff < 60) return `${Math.floor(diff)}s ago`;
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  return `${Math.floor(diff / 3600)}h ago`;
}

export default function Header({ connected, lastEventAt, config, scanner, view, onViewChange }) {
  const [, force] = useState(0);
  useEffect(() => {
    const t = setInterval(() => force((x) => x + 1), 1000);
    return () => clearInterval(t);
  }, []);

  return (
    <header className="flex items-center justify-between pb-5 border-b border-line">
      <div className="flex items-center gap-3">
        <div className="w-11 h-11 flex items-center justify-center font-display text-xl text-black"
             style={{
               clipPath: 'polygon(50% 0%, 100% 25%, 100% 75%, 50% 100%, 0% 75%, 0% 25%)',
               background: 'linear-gradient(135deg, #00d4ff, #0090cc)',
             }}>
          AX
        </div>
        <div>
          <div className="font-display text-3xl tracking-[0.25em] text-cyan leading-none">APEX</div>
          <div className="font-mono text-[10px] text-text2 tracking-[0.25em] mt-1">SIGNAL ENGINE · v0.1</div>
        </div>
      </div>

      <div className="flex items-center gap-3 flex-wrap">
        {typeof onViewChange === 'function' && (
          <div className="flex rounded border border-line2 overflow-hidden font-mono text-[10px]">
            <button
              type="button"
              onClick={() => onViewChange('live')}
              className={`px-3 py-1.5 tracking-widest ${view === 'live' ? 'bg-cyan text-black' : 'text-text2 hover:text-text'}`}
            >
              LIVE
            </button>
            <button
              type="button"
              onClick={() => onViewChange('backtest')}
              className={`px-3 py-1.5 tracking-widest ${view === 'backtest' ? 'bg-cyan text-black' : 'text-text2 hover:text-text'}`}
            >
              BACKTEST
            </button>
          </div>
        )}
        <div className="chip-mute">
          <span className="font-mono">{config?.primary_exchange?.toUpperCase() || '...'}</span>
          <span className="text-text2 mx-1">+</span>
          <span>{(config?.extra_exchanges || []).length} more</span>
        </div>
        <div className="chip-mute">
          <span>RR ≥ 1:{config?.min_rr ?? 3}</span>
          <span className="text-text2 mx-1">·</span>
          <span>Conf ≥ {config?.min_confidence ?? 85}%</span>
        </div>
        <div className="chip-mute">
          AI: {config?.ai_configured ? <span className="text-green ml-1">ON</span> : <span className="text-text2 ml-1">heuristic</span>}
        </div>
        <div className={`chip ${connected ? 'chip-green' : 'chip-red'}`}>
          <span className={`w-1.5 h-1.5 rounded-full ${connected ? 'bg-green animate-pulse' : 'bg-red'}`} />
          {connected ? 'LIVE' : 'OFFLINE'}
        </div>
        <div className="chip-mute">tick: {timeAgo(scanner?.last_tick ? scanner.last_tick * 1000 : null)}</div>
      </div>
    </header>
  );
}
