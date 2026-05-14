import { useCallback, useEffect, useMemo, useState } from 'react';
import { api } from './lib/api.js';
import { findSignalBySymbol } from './lib/symbols.js';
import { useWebSocket } from './hooks/useWebSocket.js';
import Header from './components/Header.jsx';
import StatsBar from './components/StatsBar.jsx';
import SignalTable from './components/SignalTable.jsx';
import SignalDetail from './components/SignalDetail.jsx';
import MarketOverview from './components/MarketOverview.jsx';
import SentimentPanel from './components/SentimentPanel.jsx';
import AnalyzePanel from './components/AnalyzePanel.jsx';
import HeatmapPanel from './components/HeatmapPanel.jsx';

const TF_OPTIONS = ['ALL', '5m', '15m', '1h', '4h', '1d'];
const STATUS_OPTIONS = ['ALL', 'WAITING', 'IN_TRADE', 'HIT_TP1', 'HIT_TP2', 'HIT_SL', 'EXPIRED', 'CANCELLED'];
const GRADE_OPTIONS = ['ALL', 'S', 'A+', 'A', 'B'];

export default function App() {
  const [stats, setStats] = useState(null);
  const [signals, setSignals] = useState([]); // unified list (active first, then recent)
  const [scanner, setScanner] = useState(null);
  const [overview, setOverview] = useState(null);
  const [selected, setSelected] = useState(null);
  const [analyzeJump, setAnalyzeJump] = useState({ id: 0, sym: null });
  const [filterTf, setFilterTf] = useState('ALL');
  const [filterStatus, setFilterStatus] = useState('ALL');
  const [filterSide, setFilterSide] = useState('ALL'); // ALL | LONG | SHORT
  const [filterGrade, setFilterGrade] = useState('ALL');
  const [config, setConfig] = useState(null);

  // ----- WS handlers -----
  const onEvent = useCallback((msg) => {
    const { event, data } = msg || {};
    if (!event) return;
    switch (event) {
      case 'snapshot':
        setStats(data.stats);
        setScanner(data.scanner);
        if (data.scanner?.market_overview) setOverview(data.scanner.market_overview);
        // hydrate from active + recent in one call
        api.recentSignals(100).then((rows) => setSignals(rows)).catch(() => {});
        break;
      case 'signal.created':
        setSignals((prev) => [data, ...prev].slice(0, 250));
        break;
      case 'signal.update':
        setSignals((prev) => prev.map((s) => s.id === data.id ? { ...s, ...data } : s));
        break;
      case 'signal.closed':
        setSignals((prev) => prev.map((s) => s.id === data.id ? { ...s, ...data } : s));
        break;
      case 'stats':
        setStats(data);
        break;
      case 'market_overview':
        setOverview(data);
        break;
      default:
        break;
    }
  }, []);

  const { connected, lastEventAt } = useWebSocket(onEvent);

  // Initial load fallback (in case WS connects late)
  useEffect(() => {
    api.config().then(setConfig).catch(() => {});
    api.stats().then(setStats).catch(() => {});
    api.status().then((s) => { setScanner(s); if (s?.market_overview) setOverview(s.market_overview); }).catch(() => {});
    api.recentSignals(100).then(setSignals).catch(() => {});
  }, []);

  const filtered = useMemo(() => {
    return signals.filter((s) => {
      if (filterTf !== 'ALL' && s.timeframe !== filterTf) return false;
      if (filterStatus !== 'ALL') {
        if (filterStatus === 'WAITING') {
          if (!(s.status === 'WAITING' || (s.status === 'ACTIVE' && !s.entry_filled))) return false;
        } else if (filterStatus === 'IN_TRADE') {
          if (!(s.status === 'IN_TRADE' || (s.status === 'ACTIVE' && s.entry_filled))) return false;
        } else if (s.status !== filterStatus) {
          return false;
        }
      }
      if (filterSide !== 'ALL' && s.direction !== filterSide) return false;
      if (filterGrade !== 'ALL' && (s.setup_grade || '').toUpperCase() !== filterGrade) return false;
      return true;
    });
  }, [signals, filterTf, filterStatus, filterSide, filterGrade]);

  const handleMarketPick = useCallback(
    (sym) => {
      if (!sym) return;
      const found = findSignalBySymbol(signals, sym);
      if (found) {
        setSelected(found);
        return;
      }
      setAnalyzeJump((j) => ({ id: j.id + 1, sym }));
      setTimeout(() => {
        document.getElementById('apex-analyze-panel')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      }, 50);
      setTimeout(() => setAnalyzeJump((j) => ({ ...j, sym: null })), 800);
    },
    [signals],
  );

  return (
    <div className="min-h-screen relative">
      {/* Decorative orbs */}
      <div className="orb fixed -top-32 -left-32 w-[600px] h-[600px] rounded-full pointer-events-none"
           style={{ background: 'radial-gradient(circle, rgba(0,212,255,0.05) 0%, transparent 60%)', filter: 'blur(80px)' }} />
      <div className="orb fixed -bottom-32 -right-32 w-[500px] h-[500px] rounded-full pointer-events-none"
           style={{ background: 'radial-gradient(circle, rgba(0,230,118,0.04) 0%, transparent 60%)', filter: 'blur(80px)' }} />

      <div className="relative z-10 max-w-[1700px] mx-auto px-6 py-6">
        <Header connected={connected} lastEventAt={lastEventAt} config={config} scanner={scanner} />

        <StatsBar stats={stats} scanner={scanner} />

        <div className="grid grid-cols-12 gap-5 mt-5">
          <div className="col-span-12 xl:col-span-8 flex flex-col gap-5">
            <SignalTable
              signals={filtered}
              filterTf={filterTf}
              setFilterTf={setFilterTf}
              filterStatus={filterStatus}
              setFilterStatus={setFilterStatus}
              filterSide={filterSide}
              setFilterSide={setFilterSide}
              filterGrade={filterGrade}
              setFilterGrade={setFilterGrade}
              tfOptions={TF_OPTIONS}
              statusOptions={STATUS_OPTIONS}
              gradeOptions={GRADE_OPTIONS}
              onSelect={setSelected}
              selectedId={selected?.id}
            />
            <AnalyzePanel analyzeJump={analyzeJump} />
          </div>

          <div className="col-span-12 xl:col-span-4 flex flex-col gap-5">
            <SentimentPanel overview={overview} />
            <MarketOverview overview={overview} onPick={handleMarketPick} />
            <HeatmapPanel signals={signals} />
          </div>
        </div>

        {selected && (
          <SignalDetail signal={selected} onClose={() => setSelected(null)} />
        )}

        <footer className="mt-8 text-center font-mono text-[10px] text-text2 tracking-widest">
          APEX SIGNAL ENGINE · INSTITUTIONAL GRADE · {config?.primary_exchange?.toUpperCase()} + {config?.extra_exchanges?.join(' / ').toUpperCase()}
        </footer>
      </div>
    </div>
  );
}
