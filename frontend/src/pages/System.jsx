import { useState, useEffect } from 'react'
import { useStore } from '../store'
import { size } from '../lib/size'
import { Page, PageHead } from '../components/Page'
import { LineChart, Line, XAxis, YAxis, CartesianGrid, Tooltip, ResponsiveContainer } from 'recharts'

// `pair`: two figures that matter equally (used and free), shown big side by
// side under the ring instead of one of them hiding in the small print.
function CircularGauge({ value, max, label, sublabel, unit, pair, color = 'var(--tertiary)', size = 140 }) {
  const radius = (size - 20) / 2
  const stroke = 6
  const circ = 2 * Math.PI * radius
  const pct = max > 0 ? Math.min((value / max) * 100, 100) : 0
  const offset = circ - (pct / 100) * circ
  const displayVal = typeof value === 'number' ? (Number.isInteger(value) ? value : value.toFixed(1)) : value

  return (
    <div className="bg-surface rounded-2xl p-6 card-hover flex flex-col items-center">
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`}>
        <circle
          cx={size / 2} cy={size / 2} r={radius}
          fill="none" stroke="var(--outline-dim)" strokeWidth={stroke}
        />
        <circle
          cx={size / 2} cy={size / 2} r={radius}
          fill="none" stroke={color} strokeWidth={stroke}
          strokeDasharray={circ} strokeDashoffset={offset}
          strokeLinecap="round"
          transform={`rotate(-90 ${size / 2} ${size / 2})`}
          className="gauge-ring"
        />
        <text x={size / 2} y={size / 2 - 6} textAnchor="middle" dominantBaseline="middle"
          fill="var(--text)" fontSize="26" fontFamily="Sora" fontWeight="700">
          {displayVal}
        </text>
        <text x={size / 2} y={size / 2 + 16} textAnchor="middle" dominantBaseline="middle"
          fill="var(--text-dim)" fontSize="11" fontFamily="Space Grotesk">
          {unit}
        </text>
      </svg>
      <div className="mt-3 text-center">
        <div className="text-sm font-semibold font-display text-text">{label}</div>
        {sublabel && <div className="text-[11px] text-text-dim font-label mt-0.5">{sublabel}</div>}
      </div>
      {pair && (
        <div className="mt-3 flex w-full flex-col gap-1.5">
          {pair.map((p) => (
            <div key={p.label} className="flex items-baseline justify-center gap-1.5 rounded-xl bg-surface-high px-2 py-1.5">
              <span className="whitespace-nowrap text-lg min-[400px]:text-xl font-bold font-display tabular-nums" style={{ color: p.color }}>{p.value}</span>
              <span className="whitespace-nowrap text-xs font-label text-text-dim">{p.label}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

export default function System() {
  const metrics = useStore((s) => s.metrics)
  const theme = useStore((s) => s.theme)
  const [history, setHistory] = useState([])

  useEffect(() => {
    if (!metrics) return
    setHistory((prev) => {
      const next = [
        ...prev,
        {
          time: new Date().toLocaleTimeString([], { minute: '2-digit', second: '2-digit' }),
          gpu: metrics.gpu_utilization,
          temp: metrics.gpu_temperature,
        },
      ]
      return next.slice(-60)
    })
  }, [metrics])

  if (!metrics) {
    return (
      <div className="p-6 text-center text-text-dim py-20 animate-fadeIn">
        <div className="text-sm">Reading the Spark…</div>
      </div>
    )
  }

  const ramPct = metrics.ram_total_gb > 0 ? (metrics.ram_used_gb / metrics.ram_total_gb) * 100 : 0
  const gridColor = theme === 'light' ? 'rgba(0,0,0,0.06)' : 'rgba(255,255,255,0.04)'
  const axisColor = theme === 'light' ? '#8a8a9a' : '#6E6C7A'
  const tooltipBg = theme === 'light' ? '#ffffff' : '#161625'
  const tooltipBorder = theme === 'light' ? 'rgba(0,0,0,0.08)' : 'rgba(255,255,255,0.08)'
  // How far the GPU is from slowing down is the headroom nvidia-smi reports
  // (T.Limit), measured where the GPU itself measures it -- not a fixed
  // number of degrees: under load it throttled at 83 °C with 3 °C left, so
  // the ring fills toward that margin running out, not toward 100 °C.
  const headroom = metrics.gpu_temp_headroom
  const gpuLimit = headroom != null ? metrics.gpu_temperature + Math.max(headroom, 0) : null
  const tempColor = metrics.gpu_thermal_slowdown || (headroom != null && headroom < 5)
    ? 'var(--error)'
    : headroom != null && headroom < 15 ? 'var(--warning)' : 'var(--tertiary)'
  const ramFree = metrics.ram_total_gb - metrics.ram_used_gb
  const disk = (gb) => size(gb * 1024 ** 3)
  const freeColor = (free, total) => (free / total <= 0.1 ? 'var(--error)' : free / total <= 0.25 ? 'var(--warning)' : 'var(--primary)')

  return (
    <Page>
      <PageHead title="System" about="How hard this Spark is working right now." note={metrics.gpu_name} />

      {/* Circular Gauges */}
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4">
        <CircularGauge
          value={metrics.gpu_utilization} max={100}
          label="GPU" sublabel={metrics.gpu_name || 'Blackwell'}
          unit="%" color="var(--tertiary)"
        />
        {/* Every ring shows what is used, like the sidebar's clocks. What is
            free is the big text under it, never a ring. */}
        <CircularGauge
          value={Math.round(ramPct)} max={100}
          label="Memory" sublabel={`${Math.round(metrics.ram_total_gb)} GB shared by CPU and GPU`}
          unit="% used" color="var(--tertiary)"
          pair={[
            { value: `${Math.round(metrics.ram_used_gb)} GB`, label: 'used' },
            { value: `${Math.round(ramFree)} GB`, label: 'free', color: freeColor(ramFree, metrics.ram_total_gb) },
          ]}
        />
        <CircularGauge
          value={Math.round((metrics.disk_used_gb / metrics.disk_total_gb) * 100)} max={100}
          label="Disk" sublabel={disk(metrics.disk_total_gb)}
          unit="% used" color="var(--primary)"
          pair={[
            { value: disk(metrics.disk_used_gb), label: 'used' },
            { value: disk(metrics.disk_free_gb), label: 'free', color: freeColor(metrics.disk_free_gb, metrics.disk_total_gb) },
          ]}
        />
        <CircularGauge
          value={metrics.gpu_temperature} max={gpuLimit || 100}
          label="Temperature"
          sublabel={metrics.gpu_thermal_slowdown
            ? 'GPU slowing down: too hot'
            : metrics.soc_critical ? `The chip powers off at ${metrics.soc_critical} °C` : null}
          unit="°C GPU" color={tempColor}
          pair={[
            { value: headroom != null ? `${headroom} °C` : '—', label: 'to limit', color: tempColor },
            ...(metrics.soc_temperature != null
              ? [{ value: `${metrics.soc_temperature} °C`, label: 'chip' }]
              : []),
          ]}
        />
      </div>

      {/* Performance Chart */}
      {history.length > 2 && (
        <div className="bg-surface rounded-2xl p-5 card-hover">
          <div className="flex items-center justify-between mb-4">
            <div>
              <h3 className="text-sm font-semibold font-display text-text m-0">The last minute</h3>
            </div>
            <div className="flex items-center gap-3">
              <span className="flex items-center gap-1.5 text-[11px] font-label text-tertiary">
                <span className="w-3 h-0.5 bg-tertiary rounded" /> GPU %
              </span>
              <span className="flex items-center gap-1.5 text-[11px] font-label text-warning">
                <span className="w-3 h-0.5 bg-warning rounded" /> Temp °C
              </span>
            </div>
          </div>
          <ResponsiveContainer width="100%" height={220}>
            <LineChart data={history}>
              <CartesianGrid strokeDasharray="3 3" stroke={gridColor} />
              <XAxis dataKey="time" stroke={axisColor} tick={{ fontSize: 9, fontFamily: 'Space Grotesk' }} />
              <YAxis stroke={axisColor} tick={{ fontSize: 9, fontFamily: 'Space Grotesk' }} />
              <Tooltip
                contentStyle={{
                  background: tooltipBg,
                  border: `1px solid ${tooltipBorder}`,
                  borderRadius: 12,
                  fontFamily: 'Space Grotesk',
                  fontSize: 12,
                }}
                labelStyle={{ color: axisColor }}
              />
              <Line type="monotone" dataKey="gpu" stroke="var(--tertiary)" strokeWidth={2} dot={false} name="GPU %" />
              <Line type="monotone" dataKey="temp" stroke="#FBBF24" strokeWidth={2} dot={false} name="Temp °C" />
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </Page>
  )
}
