import { useEffect, useRef } from 'react'
import { init, use } from 'echarts/core'
import { PieChart } from 'echarts/charts'
import { SVGRenderer } from 'echarts/renderers'
import { Info } from 'lucide-react'
import { companies, listingCount } from './fixtures'

use([PieChart, SVGRenderer])

function ScreeningChart({ eligible, total }: { eligible: number; total: number }) {
  const container = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const node = container.current
    if (!node) return
    const chart = init(node, undefined, { renderer: 'svg' })
    chart.setOption({
      animation: false,
      color: ['#087f70', '#b5c5da'],
      series: [{
        type: 'pie', radius: ['71%', '98%'], silent: true, label: { show: false },
        itemStyle: { borderRadius: 6, borderColor: '#fff', borderWidth: 4 },
        data: [{ name: 'Eligible', value: eligible }, { name: 'Excluded', value: total - eligible }],
      }],
    })
    const observer = new ResizeObserver(() => chart.resize())
    observer.observe(node)
    return () => {
      observer.disconnect()
      chart.dispose()
    }
  }, [eligible, total])
  return (
    <div className="donut" aria-hidden="true">
      <div className="plot" ref={container} />
      <strong>{total}</strong><span>Securities</span>
    </div>
  )
}

export default function Coverage({ eligible, total = companies.length, children }: {
  eligible: number; total?: number; children?: React.ReactNode
}) {
  return (
    <div className="cards">
      <section className="card screening">
        <header>
          <h2>Screening results</h2>
          <p>At the 09:00 IST decision cutoff</p>
        </header>
        {total === 0 ? <p>No securities in this screen.</p> : <div className="breakdown">
          <ScreeningChart eligible={eligible} total={total} />
          <table className="counts">
            <caption className="sr-only">Securities by screening outcome</caption>
            <thead className="sr-only"><tr><th>Outcome</th><th>Count</th><th>Share</th></tr></thead>
            <tbody>
              {([['Eligible', eligible], ['Excluded', total - eligible]] as const).map(([label, count]) =>
                <tr key={label}>
                  <th scope="row"><span className="swatch" />{label}</th>
                  <td>{count}</td><td>{Math.round(count / total * 100)}%</td>
                </tr>)}
            </tbody>
          </table>
        </div>}
        <p className="note"><Info size={17} />Eligible means a security passed the initial checks, not that it was bought.</p>
      </section>
      {children ?? <section className="card universe">
        <header>
          <h2>Sample companies</h2>
          <p>{listingCount} listings across NSE and BSE</p>
        </header>
        <table>
          <caption className="sr-only">Fictional companies and their exchanges</caption>
          <thead className="sr-only"><tr><th>Company</th><th>Exchanges</th></tr></thead>
          <tbody>
            {companies.map(company =>
              <tr key={company.name}>
                <th scope="row">{company.name}</th>
                <td>{company.venues.map(venue => <span className="venue" key={venue}>{venue}</span>)}</td>
              </tr>)}
          </tbody>
        </table>
      </section>}
    </div>
  )
}
