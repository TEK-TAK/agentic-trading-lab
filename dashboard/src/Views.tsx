import { lazy, Suspense } from 'react'
import { ArrowRight, CircleAlert, Clock3, Info } from 'lucide-react'
import type { BookPoint, ImpactDirection, Summary } from './receipts'

const Coverage = lazy(() => import('./Coverage'))
const MarketChartPanel = lazy(() => import('./MarketCharts'))
const inr = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR' })
const ist = new Intl.DateTimeFormat('en-IN', {
  timeZone: 'Asia/Kolkata', day: 'numeric', month: 'short', year: 'numeric',
  hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
})
export const stamp = (iso: string) => `${ist.format(new Date(iso))} IST`
const money = (amount: string | null) => amount === null ? 'Not priced' : inr.format(Number(amount))
const company = (data: Summary, code: string) =>
  data.ai_research?.companies.find(c => c.code === code)?.issuer ?? code

function Pnl({ value }: { value: string | null }) {
  if (value === null) return <>Not priced</>
  const direction = Number(value) > 0 ? 'Gain' : Number(value) < 0 ? 'Loss' : 'Flat'
  return <span className={direction.toLowerCase()}>{direction} {inr.format(Math.abs(Number(value)))}</span>
}

function Metrics({ point }: { point: BookPoint }) {
  return <>
    {point.pricing === 'missing' && <p role="status" className="note warning">
      <CircleAlert size={18} />An opening price is missing. Equity, open profit or loss and drawdown cannot be valued.
    </p>}
    {point.pricing === 'pending' && <p className="note">
      <Clock3 size={18} />Waiting for the opening price. Yesterday’s price is not used to value today’s holdings.
    </p>}
    <div className="metrics">
      <div><span>Portfolio value</span><strong>{money(point.equity)}</strong></div>
      <div><span>Net profit or loss</span><strong><Pnl value={point.net_pnl} /></strong></div>
      <div><span>Settled cash</span><strong>{money(point.settled_cash)}</strong></div>
      <div><span>Below peak</span><strong>{money(point.drawdown)}</strong></div>
    </div>
  </>
}

function Benchmark({ data }: { data: Summary }) {
  const b = data.benchmark
  return <p className={`note ${b ? '' : 'warning'}`}>
    {b ? `Market reference for ${b.end_session}: ${money(b.change_inr)} per ${inr.format(b.notional)}.
      This prior-session move is not a same-period portfolio comparison.`
      : `Market reference missing for ${data.previous_session}. No benchmark comparison is available.`}
  </p>
}

function Checks({ data }: { data: Summary }) {
  if (!data.readiness.length) return <p>No scenario checks were recorded for this run.</p>
  return <ul className="checks">{data.readiness.map(check =>
    <li key={check.source}>
      <strong>{check.source} · {check.required ? 'Required' : 'Optional'} · {check.status}</strong>
      <p>Last valid receipt: {check.last_receipt ? stamp(check.last_receipt) : 'Not recorded'}
        {check.max_age_seconds !== null && ` · Expires after ${check.max_age_seconds} seconds`}</p>
      {check.blocks_entry && <p className="risk">New entries blocked for affected companies.</p>}
    </li>)}</ul>
}

export function Home({ data }: { data: Summary }) {
  const point = data.history.at(-1)
  const issues = data.readiness.filter(r => r.status !== 'verified')
  return <div className="stack">
    {issues.length > 0 && <p role="status" className="note warning">
      <CircleAlert size={18} />{issues.map(r => `${r.source}: ${r.status}`).join(' · ')}.
      {issues.some(r => r.blocks_entry) && ' New entries restricted.'}
      <span className="inline-links">
        <a href="#markets">Explore market impact <ArrowRight size={16} /></a>
        <a href="#advanced">Review checks</a>
      </span>
    </p>}
    {point ? <Metrics point={point} /> : <p className="note">Research saved. No portfolio checkpoint for this run.</p>}
    <Coverage eligible={data.coverage.eligible} total={data.coverage.securities}>
      <section className="card activity">
        <header><h2>Session activity</h2><p>Research {data.research} · {stamp(data.cutoff)}</p></header>
        {point && <>
          <p><b>{point.positions.length}</b> open {point.positions.length === 1 ? 'holding' : 'holdings'}
            {' · '}{money(point.unsettled)} unsettled</p>
          {point.fills.length ? <ul className="checks">{point.fills.map((fill, i) =>
            <li key={i}><strong>{company(data, fill.code)} · {fill.venue}</strong>
              <p>{fill.action} · {fill.quantity} shares{fill.price !== null && ` at ${money(fill.price)}`}</p>
            </li>)}</ul> : <p>No fills at this checkpoint.</p>}
        </>}
        <a href="#portfolio">View portfolio <ArrowRight size={17} /></a>
      </section>
    </Coverage>
    <Benchmark data={data} />
  </div>
}

export function Portfolio({ data }: { data: Summary }) {
  const point = data.history.at(-1)
  if (!point) return <section className="card"><h2>No portfolio checkpoint</h2>
    <p>Research was saved without a book step. Balances are unknown, not zero.</p></section>
  const fills = data.history.flatMap(row => row.fills.map(fill => ({ ...fill, at: row.as_of })))
  return <div className="stack">
    <Metrics point={point} />
    <div className="cards">
      <section className="card">
        <h2>Profit and loss</h2>
        <table><caption>Since the book started</caption><tbody>
          <tr><th scope="row">Realized · sold shares</th><td><Pnl value={point.realized_pnl} /></td></tr>
          <tr><th scope="row">Unrealized · open shares</th><td><Pnl value={point.unrealized_pnl} /></td></tr>
          <tr><th scope="row">Fees paid</th><td>{money(point.fees)}</td></tr>
          <tr><th scope="row">Net after fees</th><td><Pnl value={point.net_pnl} /></td></tr>
        </tbody></table>
      </section>
      <section className="card">
        <h2>Cash breakdown</h2>
        <table><caption>Virtual INR at this checkpoint</caption><tbody>
          <tr><th scope="row">Settled</th><td>{money(point.settled_cash)}</td></tr>
          <tr><th scope="row">Awaiting settlement</th><td>{money(point.unsettled)}</td></tr>
          <tr><th scope="row">Total cash</th><td>{money(point.cash)}</td></tr>
        </tbody></table>
        <p className="hint">Unsettled sale proceeds are already in total cash. They cannot fund another entry yet.</p>
      </section>
    </div>
    <section className="card">
      <h2>Holdings</h2>
      {point.positions.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Holdings table">
        <table><caption>Recorded basis and latest comparable price per share</caption>
          <thead><tr><th>Company</th><th>Venue</th><th>Shares</th><th>Total basis</th><th>Price</th></tr></thead>
          <tbody>{point.positions.map(p =>
            <tr key={`${p.code}:${p.venue}`}><th scope="row">{company(data, p.code)}</th><td>{p.venue}</td>
              <td>{p.shares}</td><td>{money(p.basis_inr)}</td><td>{money(p.mark)}</td></tr>)}</tbody>
        </table>
      </div> : <p>No shares held at this checkpoint.</p>}
    </section>
    <section className="card">
      <h2>Simulated fills</h2>
      {fills.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Simulated fills table">
        <table><caption>This run through the selected checkpoint</caption>
          <thead><tr><th>Company</th><th>Venue</th><th>Action</th><th>Shares</th><th>Price</th><th>Fees</th></tr></thead>
          <tbody>{fills.map((f, i) =>
            <tr key={i}><th scope="row">{company(data, f.code)}<small>{stamp(f.at)}</small></th><td>{f.venue}</td>
              <td>{f.action}</td><td>{f.quantity}</td><td>{money(f.price)}</td><td>{money(f.charges)}</td></tr>)}</tbody>
        </table>
      </div> : <p>No simulated fills recorded in this run.</p>}
    </section>
    <Benchmark data={data} />
  </div>
}

export function Advanced({ data }: { data: Summary }) {
  return <div className="stack">
    <section className="card">
      <header><h2>Frozen evidence checks</h2><p>As checked at {stamp(data.cutoff)}, not current feed health.</p></header>
      <Checks data={data} />
    </section>
    <div className="cards">
      <section className="card">
        <h2>Evidence coverage</h2>
        <table><caption>Recorded evidence, by family</caption>
          <tbody>{Object.entries(data.families).map(([key, level]) =>
            <tr key={key}><th scope="row">{key}</th><td>{level}</td></tr>)}</tbody>
        </table>
      </section>
      <section className="card">
        <h2>Research activity</h2>
        <table><caption>Saved {stamp(data.recorded_at)}</caption>
          <tbody>
            <tr><th scope="row">Findings</th><td>{data.findings.length}</td></tr>
            <tr><th scope="row">Model call receipts</th><td>{data.model_calls}</td></tr>
            <tr><th scope="row">Total latency</th><td>{data.latency_ms === null ? 'Not recorded' : `${data.latency_ms} ms`}</td></tr>
            <tr><th scope="row">Tokens</th><td>{data.tokens ?? 'Not recorded'}</td></tr>
          </tbody>
        </table>
      </section>
    </div>
    <section className="card">
      <h2>Tracking receipts</h2>
      {data.tracking.length ? data.tracking.map(item =>
        <p key={item.step}>Book step {item.step} · Export {item.status}</p>) : <p>No export queued by these steps.</p>}
      <p className="hint">A review may cover an earlier forecast. Export status is separate from portfolio performance.</p>
    </section>
    <Benchmark data={data} />
  </div>
}

const pctLabel = (val: string | null, suffix = '%') => {
  if (val === null) return 'Unavailable'
  const n = Number(val)
  const dir = n > 0 ? 'Up' : n < 0 ? 'Down' : 'Flat'
  const sign = n > 0 ? '+' : ''
  return `${dir} ${sign}${n.toFixed(2)}${suffix}`
}

const moveTagLabel = (dir: 'up' | 'down' | 'flat' | 'unpriced' | 'unknown') =>
  dir === 'up' ? 'Up' : dir === 'down' ? 'Down' : dir === 'flat' ? 'Flat'
    : dir === 'unpriced' ? 'Not priced' : 'Unknown'

const impactLabel = (dir: ImpactDirection) =>
  dir === 'headwind' ? 'Headwind' : dir === 'tailwind' ? 'Tailwind'
    : dir === 'mixed_competing' ? 'Mixed / competing' : 'Neutral'

export function Markets({ data }: { data: Summary }) {
  const m = data.markets
  if (!m) return <section className="card"><h2>No market view saved</h2>
    <p>This checkpoint has no market breadth, price history, or sector breakdown.</p></section>
  const sessionHeaders = m.price_series[0]?.points.map(p => p.session) ?? []
  const hasPriceGap = m.price_series.some(s => s.points.some(p => p.price_inr === null))

  return <div className="stack">
    <div className="metrics">
      <div>
        <span>Market regime · descriptive</span>
        <strong className="cap">{m.regime}</strong>
      </div>
      <div>
        <span>Market breadth ({m.breadth.eligible}/{m.breadth.universe_size} priced)</span>
        <strong>{m.breadth.advancing_pct === null ? 'Unavailable' : `${m.breadth.advancing_pct}% advancing`}</strong>
      </div>
      <div>
        <span>Advancing · declining · unpriced</span>
        <strong>{m.breadth.advancing} up · {m.breadth.declining} down · {m.breadth.unpriced} unpriced</strong>
      </div>
      <div>
        <span>Market benchmark ({data.previous_session})</span>
        <strong>{data.benchmark ? money(data.benchmark.change_inr) : 'No benchmark'}</strong>
      </div>
    </div>

    <p className="note">
      <Info size={17} />
      <span>
        Cutoff fixed at <strong>{stamp(data.cutoff)}</strong> · Observation <strong>{stamp(data.as_of)}</strong>.
        Regime and sector indicators are descriptive only and do not trigger automatic trades.
      </span>
      <a className="trail-link" href="#research">Inspect AI Research <ArrowRight size={17} /></a>
    </p>

    <section className="card">
      <header>
        <h2>Comparable opening price history</h2>
        <p>Settled opening quotes through {stamp(data.as_of)} · Missing openings stay blank and unconnected</p>
      </header>
      {hasPriceGap && <p role="status" className="note warning">
        <CircleAlert size={18} />One or more session openings are not yet priced at this checkpoint. Missing points are shown as “Not priced” and left unconnected rather than set to zero or carried forward.
      </p>}
      {!sessionHeaders.length ? <p role="status">No verified opening prices available.</p> :
      <Suspense fallback={<p role="status">Loading price chart…</p>}>
        <MarketChartPanel kind="prices" series={m.price_series} />
      </Suspense>}
      {sessionHeaders.length > 0 && <div className="scroll" tabIndex={0} role="region" aria-label="Comparable security opening prices">
        <table>
          <caption>Opening prices in INR per share (table alternative to the price chart)</caption>
          <thead>
            <tr>
              <th>Company</th>
              {sessionHeaders.map(day => <th key={day}>{day}</th>)}
            </tr>
          </thead>
          <tbody>
            {m.price_series.map(s => (
              <tr key={s.code}>
                <th scope="row">{s.issuer} ({s.code})</th>
                {s.points.map(pt => (
                  <td key={pt.session}>{pt.price_inr === null ? 'Not priced' : money(pt.price_inr)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>}
    </section>

    <section className="card">
      <header>
        <h2>Sector heatmap and relative strength</h2>
        <p>Equal-weight 5-session return across eligible securities ending {data.previous_session}</p>
      </header>
      {!data.benchmark && <p role="status" className="note warning">
        <CircleAlert size={18} />Market benchmark is missing for {data.previous_session}. Excess return versus market is reported as Unavailable rather than zero.
      </p>}
      <Suspense fallback={<p role="status">Loading sector heatmap…</p>}>
        <MarketChartPanel kind="sectors" sectors={m.sectors} />
      </Suspense>
      <div className="scroll" tabIndex={0} role="region" aria-label="Sector heatmap and relative strength">
        <table>
          <caption>Sector 5-session performance and market comparison (table alternative to the heatmap)</caption>
          <thead>
            <tr>
              <th>Sector</th>
              <th>Securities (priced / total)</th>
              <th>Direction</th>
              <th>5-session return</th>
              <th>Vs market (pp)</th>
            </tr>
          </thead>
          <tbody>
            {m.sectors.map(sec => (
              <tr key={sec.industry}>
                <th scope="row">{sec.industry}</th>
                <td>{sec.eligible_count} / {sec.securities_count}</td>
                <td><span className={`pill dir-${sec.direction}`}>{moveTagLabel(sec.direction)}</span></td>
                <td>{pctLabel(sec.return_5_pct, '%')}</td>
                <td>{sec.excess_vs_market_pp === null ? 'Unavailable' : pctLabel(sec.excess_vs_market_pp, ' pp')}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>

    <section className="card">
      <header>
        <h2>Gainers, decliners and exclusions</h2>
        <p>{m.breadth.eligible} priced of {m.breadth.universe_size} companies ({data.coverage.listings} listings)</p>
      </header>
      <div className="scroll" tabIndex={0} role="region" aria-label="Movers and exclusions">
        <table>
          <caption>Prior-session and 5-session moves with explicit direction labels</caption>
          <thead>
            <tr>
              <th>Company</th>
              <th>Venue</th>
              <th>Direction</th>
              <th>Prior session</th>
              <th>5-session</th>
              <th>Vs sector (pp)</th>
              <th>Screening note</th>
            </tr>
          </thead>
          <tbody>
            {m.movers.map(row => (
              <tr key={row.code}>
                <th scope="row">{row.issuer} ({row.code})<small>{row.industry}</small></th>
                <td>{row.venue ?? 'Excluded'}</td>
                <td><span className={`pill dir-${row.direction}`}>{moveTagLabel(row.direction)}</span></td>
                <td>{row.last_pct === null ? 'Not priced' : pctLabel(row.last_pct, '%')}</td>
                <td>{row.momentum_5_pct === null ? 'Not priced' : pctLabel(row.momentum_5_pct, '%')}</td>
                <td>{row.sector_excess_5_pp === null ? 'Unavailable' : pctLabel(row.sector_excess_5_pp, ' pp')}</td>
                <td>{row.note ?? 'Eligible'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>

    <section className="card">
      <header>
        <h2>Dated event timeline</h2>
        <p>Macro releases, issuer filings, critic challenges and shadow advisories available through {stamp(data.as_of)}</p>
      </header>
      {m.events.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Dated event timeline">
        <table>
          <caption>Chronological oil, currency, filing and shadow advisory records</caption>
          <thead>
            <tr>
              <th>Available (IST)</th>
              <th>Category</th>
              <th>Subject</th>
              <th>Direction</th>
              <th>Summary & source</th>
            </tr>
          </thead>
          <tbody>
            {m.events.map(ev => (
              <tr key={ev.event_id}>
                <th scope="row">{stamp(ev.available_from)}</th>
                <td className="cap">{ev.category}</td>
                <td>{ev.subject}</td>
                <td><span className={`pill impact-${ev.direction}`}>{impactLabel(ev.direction)}</span></td>
                <td>{ev.headline}<small>{ev.source_ref}</small></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div> : <p>No dated events recorded for this checkpoint.</p>}
    </section>
    <Benchmark data={data} />
  </div>
}

const criticOutcomeLabel = (outcome: 'passed' | 'passed_after_recheck' | 'blocked' | 'pending') =>
  outcome === 'passed' ? 'Passed'
    : outcome === 'passed_after_recheck' ? 'Passed after 1 recheck'
    : outcome === 'blocked' ? 'Blocked'
    : 'Pending'

export function Research({ data }: { data: Summary }) {
  const r = data.ai_research
  const ev = data.event_research
  if (!r && !ev) return <section className="card"><h2>No AI Research view saved</h2>
    <p>Detailed company explanations and critic objections are not available for this checkpoint.</p></section>

  return <div className="stack">
    <p className="note">
      <Info size={17} />
      <span>
        Research status: <strong className="cap">{data.research}</strong> · Frozen cutoff <strong>{stamp(data.cutoff)}</strong> · Viewing <strong>{stamp(data.as_of)}</strong>
        {ev ? <> · Reader: <strong>{ev.reader_label}</strong></> : null}.
        Observed price movements are separated below from structural hypotheses, contrary evidence, missing inputs and conditions that would change the view.
      </span>
    </p>

    {ev && <section className="card" aria-labelledby="connected-event-heading">
      <header>
        <h2 id="connected-event-heading">Connected event investigation ({ev.event_scenario_id})</h2>
        <p>
          {ev.reader_label} · Shadow advisory only (no portfolio execution) · Morning plan cutoff {stamp(ev.morning_cutoff)} · Decision ref {ev.canonical_decision_id.slice(0, 12)}
        </p>
      </header>
      <div className="metrics">
        <div><span>Saved stage</span><strong className="cap">{ev.stage}</strong></div>
        <div><span>Critic outcome</span><strong>{criticOutcomeLabel(ev.critic_outcome)} ({ev.rechecks_used}/1 rechecks)</strong></div>
        <div><span>Selected window</span><strong>Window #{ev.selected_window} ({stamp(data.as_of)})</strong></div>
        <div><span>Visible revisions</span><strong>{ev.windows.length} through {stamp(data.as_of)}</strong></div>
      </div>

      <div className="scroll" tabIndex={0} role="region" aria-label="Connected event revision and correction history">
        <table>
          <caption>Source, revision lineage and shadow outlook progression in IST</caption>
          <thead>
            <tr>
              <th>Window (IST)</th>
              <th>Stage</th>
              <th>Source &amp; stream</th>
              <th>Revision lineage</th>
              <th>Derived move</th>
              <th>Sector outlook</th>
            </tr>
          </thead>
          <tbody>
            {ev.windows.map(w => (
              <tr key={w.window}>
                <th scope="row">#{w.window} · {stamp(w.cutoff)}</th>
                <td className="cap">{w.stage}</td>
                <td>{w.source_id}<small>{w.source_event_id}</small></td>
                <td>
                  {w.revision === null ? 'Pending' : `Rev ${w.revision}`}
                  {w.supersedes_revision !== null ? ` (replaces Rev ${w.supersedes_revision})` : ''}
                </td>
                <td>{w.change_pct === null ? 'Unavailable' : pctLabel(w.change_pct, '%')}</td>
                <td>
                  {w.sector_direction
                    ? <span className={`pill impact-${w.sector_direction}`}>
                        {impactLabel(w.sector_direction)}{w.outlook_reversed ? ' · Reversed' : ''}
                      </span>
                    : (w.blocked_reason ?? 'Pending')}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {ev.affected_companies.length > 0 && <div className="scroll" tabIndex={0} role="region" aria-label="Connected event affected companies">
        <table>
          <caption>Affected companies, dated evidence references and missing inputs as of {stamp(data.as_of)}</caption>
          <thead>
            <tr>
              <th>Company</th>
              <th>Sector</th>
              <th>Outlook</th>
              <th>Evidence references</th>
              <th>Unknowns &amp; missing inputs</th>
            </tr>
          </thead>
          <tbody>
            {ev.affected_companies.map(c => (
              <tr key={c.code}>
                <th scope="row">{c.issuer} ({c.code})</th>
                <td>{c.sector}</td>
                <td>
                  <span className={`pill impact-${c.direction}`}>
                    {impactLabel(c.direction)}
                    {c.direction_reversed && c.prior_direction ? ` (was ${impactLabel(c.prior_direction)})` : ''}
                  </span>
                </td>
                <td>{c.evidence_refs.length ? c.evidence_refs.join(', ') : 'None'}</td>
                <td>{c.unknowns.length ? c.unknowns.join('; ') : 'None flagged'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>}

      {ev.unknowns.length > 0 && <div>
        <h3>Investigation unknowns</h3>
        <ul>{ev.unknowns.map((item, idx) => <li key={idx}>{item}</li>)}</ul>
      </div>}
    </section>}

    {r && <>
    <section className="card">
      <header>
        <h2>Affected holdings</h2>
        <p>Open positions at {stamp(data.as_of)} and their fuel or currency exposure</p>
      </header>
      {r.affected_holdings.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Affected holdings">
        <table>
          <caption>Current simulated holdings and structural exposure direction</caption>
          <thead>
            <tr>
              <th>Company</th>
              <th>Venue</th>
              <th>Shares</th>
              <th>Latest mark</th>
              <th>Direction</th>
              <th>Exposure note</th>
            </tr>
          </thead>
          <tbody>
            {r.affected_holdings.map(h => (
              <tr key={`${h.code}:${h.venue}`}>
                <th scope="row">{h.issuer} ({h.code})</th>
                <td>{h.venue}</td>
                <td>{h.shares}</td>
                <td>{money(h.mark)}</td>
                <td><span className={`pill impact-${h.direction}`}>{impactLabel(h.direction)}</span></td>
                <td>{h.exposure_note}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div> : <p>No open holdings at this checkpoint. Candidate exposures are detailed below.</p>}
    </section>

    <section className="card">
      <header>
        <h2>Critic disagreements and shadow alerts</h2>
        <p>Unresolved objections, forecast model splits, readiness blocks and post-cutoff outlook reversals</p>
      </header>
      {r.critic_disagreements.length ? <ul className="checks">
        {r.critic_disagreements.map((item, idx) => <li key={idx}><p className="plain-item">{item}</p></li>)}
      </ul> : <p>No critic disagreements or readiness blocks recorded for this checkpoint.</p>}
    </section>

    <section className="card">
      <header>
        <h2>Peer comparison summary</h2>
        <p>Keyboard-accessible comparison across all {r.companies.length} companies at {stamp(data.cutoff)}</p>
      </header>
      <div className="scroll" tabIndex={0} role="region" aria-label="Peer comparison summary">
        <table>
          <caption>Screening status, direction, observed prior movement and citation count by company</caption>
          <thead>
            <tr>
              <th>Company</th>
              <th>Venue</th>
              <th>Screening</th>
              <th>Direction</th>
              <th>Observed prior movement</th>
              <th>Dated sources</th>
            </tr>
          </thead>
          <tbody>
            {r.companies.map(c => (
              <tr key={c.code}>
                <th scope="row">{c.issuer} ({c.code})<small>{c.industry}</small></th>
                <td>{c.venue ?? 'Excluded'}</td>
                <td className="cap">{c.status}</td>
                <td><span className={`pill impact-${c.direction}`}>{impactLabel(c.direction)}</span></td>
                <td>{c.observed_movement}</td>
                <td>{c.sources.length}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>

    {r.companies.map(c => (
      <section className="card research-card" key={c.code} aria-labelledby={`company-${c.code}`}>
        <header className="company-head">
          <div>
            <h2 id={`company-${c.code}`}>{c.issuer} ({c.code})</h2>
            <p>{c.industry} · {c.venue ? `Primary venue ${c.venue}` : 'Excluded before ranking'} · <span className="cap">{c.status}</span></p>
          </div>
          <span className={`pill impact-${c.direction}`}>{impactLabel(c.direction)}</span>
        </header>
        <div className="evidence-grid">
          <div>
            <h3>Observed price movement</h3>
            <p>{c.observed_movement}</p>
          </div>
          <div>
            <h3>Possible causes (hypotheses)</h3>
            <ul>{c.possible_causes.map((item, i) => <li key={i}>{item}</li>)}</ul>
          </div>
          <div>
            <h3>Contrary evidence & objections</h3>
            {c.contrary_evidence.length
              ? <ul>{c.contrary_evidence.map((item, i) => <li key={i}>{item}</li>)}</ul>
              : <p>No contrary evidence recorded in this frozen packet.</p>}
          </div>
          <div>
            <h3>Missing inputs & unknowns</h3>
            {c.missing_inputs.length
              ? <ul>{c.missing_inputs.map((item, i) => <li key={i}>{item}</li>)}</ul>
              : <p>No missing mandatory inputs flagged.</p>}
          </div>
          <div className="full-span">
            <h3>What would change the assessment</h3>
            <ul>{c.what_would_change.map((item, i) => <li key={i}>{item}</li>)}</ul>
          </div>
        </div>
        {c.sources.length > 0 && <div className="scroll" tabIndex={0} role="region" aria-label={`Dated sources for ${c.issuer}`}>
          <table>
            <caption>Frozen citations admitted strictly before {stamp(data.cutoff)}</caption>
            <thead>
              <tr><th>Reference</th><th>Type</th><th>Available (IST)</th><th>Summary</th></tr>
            </thead>
            <tbody>
              {c.sources.map(src => (
                <tr key={src.ref}>
                  <th scope="row">{src.ref}</th>
                  <td className="cap">{src.kind}</td>
                  <td>{stamp(src.available_from)}</td>
                  <td>{src.summary}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>}
      </section>
    ))}
    </>}
    <Benchmark data={data} />
  </div>
}

const missKindLabel = (kind: 'skipped_winner' | 'considered_loser' | 'directional_miss') =>
  kind === 'skipped_winner' ? 'Missed opportunity · skipped rise'
    : kind === 'considered_loser' ? 'Considered decline' : 'Directional miss'

const unresolvedReasonLabel = (reason: 'pending_next_open' | 'unpriced' | 'excluded') =>
  reason === 'pending_next_open' ? 'Awaiting next opening quote'
    : reason === 'unpriced' ? 'Unpriced opening · excluded from score' : 'Excluded before scoring'

const lessonBadgeLabel = (status: 'approved' | 'draft' | 'quarantined_demo' | 'quarantined_unverified' | 'rejected' | 'rolled_back') =>
  status === 'approved' ? 'Approved · Human review'
    : status === 'draft' ? 'Draft · Proposal only'
    : status === 'quarantined_demo' ? 'Quarantined · Demo label'
    : status === 'quarantined_unverified' ? 'Quarantined · Unverified'
    : status === 'rejected' ? 'Rejected' : 'Rolled back'

export function Learning({ data }: { data: Summary }) {
  const l = data.learning
  if (!l) return <section className="card"><h2>No learning view saved</h2>
    <p>Scored outcomes, calibration bands and reviewed lessons are not available for this checkpoint.</p></section>

  const judgementLabel = l.judgement === 'review_required' ? 'Review required' : 'Inconclusive'

  return <div className="stack">
    <div className="metrics">
      <div>
        <span>Verdict · judgement</span>
        <strong className="cap">{l.verdict} · {judgementLabel}</strong>
      </div>
      <div>
        <span>Matched settled pairs (min {l.minimum_pairs})</span>
        <strong>{l.paired_count} / {l.minimum_pairs} ({l.skipped_scored_count} skips)</strong>
      </div>
      <div>
        <span>Forecast Brier error ({l.model_version})</span>
        <strong>{l.mean_brier ?? 'No settled pairs'}</strong>
      </div>
      <div>
        <span>95% paired gain vs 0.50 ref</span>
        <strong>{l.gain_ci_95 ? `[${l.gain_ci_95[0]}, ${l.gain_ci_95[1]}]` : 'Insufficient sessions'}</strong>
      </div>
    </div>

    <p className="note">
      <Info size={17} />
      <span>
        <strong>{l.uncertainty_note}</strong> Read-only viewer: this dashboard cannot approve a draft, trigger a replay or change any active strategy. Human reviews require the separate offline <code>r2p_review</code> socket.
      </span>
    </p>

    <section className="card">
      <header>
        <h2>Probability calibration across bands</h2>
        <p>Settled outcomes through {stamp(data.as_of)} · Bands below {l.calibration_bands[0]?.minimum_count ?? 5} cases stay insufficient, never perfect</p>
      </header>
      <Suspense fallback={<p role="status">Loading calibration chart…</p>}>
        <MarketChartPanel kind="calibration" bands={l.calibration_bands} />
      </Suspense>
      <div className="scroll" tabIndex={0} role="region" aria-label="Probability calibration bands">
        <table>
          <caption>Predicted versus observed next-session rise rate by probability band</caption>
          <thead>
            <tr>
              <th>Probability band</th>
              <th>Sample (count / min)</th>
              <th>Status</th>
              <th>Mean predicted rise</th>
              <th>Observed rise rate</th>
            </tr>
          </thead>
          <tbody>
            {l.calibration_bands.map(b => (
              <tr key={`${b.lower}-${b.upper}`}>
                <th scope="row">{Math.round(Number(b.lower) * 100)}% – {Math.round(Number(b.upper) * 100)}%</th>
                <td>{b.count} / {b.minimum_count}</td>
                <td>
                  <span className={`pill ${b.status === 'measured' ? 'dir-up' : 'dir-unknown'}`}>
                    {b.status === 'measured' ? 'Measured' : 'Insufficient sample'}
                  </span>
                </td>
                <td>{b.predicted_pct === null ? 'Empty band' : `${b.predicted_pct}%`}</td>
                <td>{b.observed_pct === null ? 'Empty band' : `${b.observed_pct}%`}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>

    <div className="cards">
      <section className="card">
        <header>
          <h2>Missed opportunities and forecast misses</h2>
          <p>Settled skipped winners, considered declines and directional errors</p>
        </header>
        {l.misses.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Forecast misses">
          <table>
            <caption>Settled diagnostic misses through {stamp(data.as_of)}</caption>
            <thead>
              <tr><th>Session</th><th>Company</th><th>Action</th><th>Forecast</th><th>Outcome</th><th>Diagnostic</th></tr>
            </thead>
            <tbody>
              {l.misses.map((m, idx) => (
                <tr key={`${m.session}:${m.code}:${idx}`}>
                  <th scope="row">{m.session}</th>
                  <td>{m.issuer} ({m.code})</td>
                  <td>{m.action}</td>
                  <td>{m.probability_pct}%</td>
                  <td>{m.rose ? 'Rose' : 'Fell or flat'}</td>
                  <td><span className="pill impact-headwind">{missKindLabel(m.miss_kind)}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div> : <p>No settled forecast misses recorded through this checkpoint.</p>}
      </section>

      <section className="card">
        <header>
          <h2>Unresolved outcomes</h2>
          <p>{l.unresolved_count} forecasts awaiting settlement or missing opening prices</p>
        </header>
        {l.unresolved.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Unresolved outcomes">
          <table>
            <caption>Forecasts excluded from settled Brier scores at {stamp(data.as_of)}</caption>
            <thead>
              <tr><th>Session</th><th>Company</th><th>Action</th><th>Forecast</th><th>Status</th></tr>
            </thead>
            <tbody>
              {l.unresolved.map((u, idx) => (
                <tr key={`${u.session}:${u.code}:${idx}`}>
                  <th scope="row">{u.session}</th>
                  <td>{u.issuer} ({u.code})</td>
                  <td>{u.action}</td>
                  <td>{u.probability_pct}%</td>
                  <td><span className="pill dir-unpriced">{unresolvedReasonLabel(u.reason)}</span></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div> : <p>All ranked forecasts in this book are settled at this checkpoint.</p>}
      </section>
    </div>

    <section className="card">
      <header>
        <h2>Approved lessons versus draft and quarantined proposals</h2>
        <p>Only human-reviewed lessons via r2p_review enter trusted future retrieval; drafts and demo labels stay quarantined</p>
      </header>
      {l.lessons.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Lessons and draft hypotheses">
        <table>
          <caption>Governance status of drift drafts and lesson documents through {stamp(data.as_of)}</caption>
          <thead>
            <tr>
              <th>Item</th>
              <th>Subject</th>
              <th>Review status</th>
              <th>Trusted context</th>
              <th>Recorded (IST)</th>
              <th>Summary</th>
            </tr>
          </thead>
          <tbody>
            {l.lessons.map(item => (
              <tr key={item.item_id}>
                <th scope="row">{item.item_id}</th>
                <td>{item.subject}</td>
                <td>
                  <span className={`pill lesson-${item.status}`}>{lessonBadgeLabel(item.status)}</span>
                </td>
                <td>{item.trusted_for_retrieval ? 'Trusted after cutoff' : 'Excluded'}</td>
                <td>{stamp(item.recorded_at)}</td>
                <td>{item.summary}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div> : <p>No drift drafts or reviewed lessons recorded in this book through {stamp(data.as_of)}.</p>}
    </section>

    <section className="card">
      <header>
        <h2>Tracking export status</h2>
        <p>MLflow outbox reconciliation across book steps through {stamp(data.as_of)}</p>
      </header>
      {l.book_tracking.length ? <div className="scroll" tabIndex={0} role="region" aria-label="Book tracking status">
        <table>
          <caption>Saved export receipts separate from simulated portfolio returns</caption>
          <thead>
            <tr><th>Book step</th><th>Forecast session</th><th>Revealing run</th><th>Outbox status</th></tr>
          </thead>
          <tbody>
            {l.book_tracking.map(row => (
              <tr key={row.step}>
                <th scope="row">Step {row.step}</th>
                <td>{row.session}</td>
                <td>{row.run_id}</td>
                <td><span className={`pill ${row.status === 'confirmed' ? 'dir-up' : 'dir-unknown'}`}>{row.status}</span></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div> : <p>No MLflow exports have been queued by this book up to {stamp(data.as_of)}.</p>}
    </section>
    <Benchmark data={data} />
  </div>
}
