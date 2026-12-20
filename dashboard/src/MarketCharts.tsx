import { useEffect, useRef } from 'react'
import { init, use } from 'echarts/core'
import { BarChart, HeatmapChart, LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, VisualMapComponent } from 'echarts/components'
import { SVGRenderer } from 'echarts/renderers'
import type { CalibrationBandView, PriceHistorySeries, SectorCell } from './receipts'

use([BarChart, LineChart, HeatmapChart, GridComponent, LegendComponent, VisualMapComponent, SVGRenderer])

const PALETTE = ['#087568', '#1b5e91', '#8a5311', '#6c3b7d']
const SYMBOLS = ['circle', 'rect', 'triangle', 'diamond'] as const
const DASHES = ['solid', 'dashed', 'dotted', [6, 3, 2, 3]] as const

export function PriceHistoryChart({ series }: { series: PriceHistorySeries[] }) {
  const container = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const node = container.current
    if (!node || !series.length) return
    const sessions = series[0]?.points.map(p => p.session.slice(5)) ?? []
    const chart = init(node, undefined, { renderer: 'svg' })
    chart.setOption({
      animation: false,
      color: PALETTE,
      legend: { top: 0, left: 0, textStyle: { color: '#142e32', fontSize: 12 } },
      grid: { top: 38, left: 48, right: 18, bottom: 28 },
      xAxis: {
        type: 'category',
        data: sessions,
        axisLabel: { color: '#566b71', fontSize: 12 },
        axisLine: { lineStyle: { color: '#dfe7e7' } },
      },
      yAxis: {
        type: 'value',
        scale: true,
        axisLabel: { color: '#566b71', fontSize: 12, formatter: '₹{value}' },
        splitLine: { lineStyle: { color: '#eaf0ef' } },
      },
      series: series.map((item, idx) => ({
        name: `${item.issuer} (${item.code})`,
        type: 'line',
        silent: true,
        connectNulls: false,
        symbol: SYMBOLS[idx % SYMBOLS.length],
        symbolSize: 8,
        lineStyle: { width: 2.5, type: DASHES[idx % DASHES.length] },
        data: item.points.map(p => (p.price_inr === null ? null : Number(p.price_inr))),
      })),
    })
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(node)
    return () => {
      observer.disconnect()
      chart.dispose()
    }
  }, [series])
  return <div className="chart-box" ref={container} aria-hidden="true" />
}

export function SectorHeatmapChart({ sectors }: { sectors: SectorCell[] }) {
  const container = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const node = container.current
    if (!node || !sectors.length) return
    const chart = init(node, undefined, { renderer: 'svg' })
    const cols = ['5-session return', 'Vs market (pp)']
    const rows = sectors.map(s => s.industry)
    const cells: [number, number, number | '-'][] = []
    sectors.forEach((sec, rowIdx) => {
      cells.push([0, rowIdx, sec.return_5_pct === null ? '-' : Number(sec.return_5_pct)])
      cells.push([1, rowIdx, sec.excess_vs_market_pp === null ? '-' : Number(sec.excess_vs_market_pp)])
    })
    chart.setOption({
      animation: false,
      grid: { top: 28, left: 140, right: 18, bottom: 28 },
      xAxis: {
        type: 'category',
        data: cols,
        splitArea: { show: true },
        axisLabel: { color: '#142e32', fontSize: 12, fontWeight: 600 },
      },
      yAxis: {
        type: 'category',
        data: rows,
        axisLabel: { color: '#142e32', fontSize: 12 },
      },
      visualMap: {
        min: -3,
        max: 3,
        show: false,
        inRange: { color: ['#ead2cf', '#f3f6f6', '#cdebe3'] },
      },
      series: [{
        type: 'heatmap',
        silent: true,
        data: cells,
        itemStyle: { borderColor: '#fff', borderWidth: 3, borderRadius: 6 },
        label: {
          show: true,
          color: '#142e32',
          fontWeight: 650,
          fontSize: 12,
          formatter: (params: { value: [number, number, number | '-'] }) => {
            const val = params.value[2]
            if (val === '-') return 'Unavailable'
            const sign = val > 0 ? '+' : ''
            const dir = val > 0 ? 'Up' : val < 0 ? 'Down' : 'Flat'
            return `${sign}${val.toFixed(2)} · ${dir}`
          },
        },
      }],
    })
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(node)
    return () => {
      observer.disconnect()
      chart.dispose()
    }
  }, [sectors])
  return <div className="heatmap-box" ref={container} aria-hidden="true" />
}

export function CalibrationChart({ bands }: { bands: CalibrationBandView[] }) {
  const container = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const node = container.current
    if (!node || !bands.length) return
    const chart = init(node, undefined, { renderer: 'svg' })
    const labels = bands.map(b => `${Math.round(Number(b.lower) * 100)}–${Math.round(Number(b.upper) * 100)}% (n=${b.count})`)
    chart.setOption({
      animation: false,
      color: ['#1b5e91', '#087568'],
      legend: { top: 0, left: 0, textStyle: { color: '#142e32', fontSize: 12 } },
      grid: { top: 38, left: 48, right: 18, bottom: 28 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { color: '#566b71', fontSize: 12 },
        axisLine: { lineStyle: { color: '#dfe7e7' } },
      },
      yAxis: {
        type: 'value',
        min: 0,
        max: 100,
        axisLabel: { color: '#566b71', fontSize: 12, formatter: '{value}%' },
        splitLine: { lineStyle: { color: '#eaf0ef' } },
      },
      series: [
        {
          name: 'Predicted rise %',
          type: 'bar',
          silent: true,
          barMaxWidth: 28,
          data: bands.map(b => (b.predicted_pct === null ? null : Number(b.predicted_pct))),
        },
        {
          name: 'Observed rise %',
          type: 'bar',
          silent: true,
          barMaxWidth: 28,
          data: bands.map(b => (b.observed_pct === null ? null : Number(b.observed_pct))),
        },
      ],
    })
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(node)
    return () => {
      observer.disconnect()
      chart.dispose()
    }
  }, [bands])
  return <div className="heatmap-box" ref={container} aria-hidden="true" />
}

export default function MarketChartPanel({ kind, series, sectors, bands }: {
  kind: 'prices' | 'sectors' | 'calibration'
  series?: PriceHistorySeries[]
  sectors?: SectorCell[]
  bands?: CalibrationBandView[]
}) {
  if (kind === 'prices') return <PriceHistoryChart series={series ?? []} />
  if (kind === 'calibration') return <CalibrationChart bands={bands ?? []} />
  return <SectorHeatmapChart sectors={sectors ?? []} />
}

