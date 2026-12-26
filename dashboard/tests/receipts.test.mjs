import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { getRuns, getSummary, scopeKey, validateSummary } from '../src/receipts.ts'

const rows = JSON.parse(readFileSync(new URL('./receipts.json', import.meta.url), 'utf8'))

test('viewer rejects sample runs and sample summaries, including a changed source after selection', async t => {
  const [row] = rows
  const scope = { experiment_id: row.experiment_id, book_id: row.book_id }
  const signal = new AbortController().signal
  t.mock.method(globalThis, 'fetch', async url => Response.json(url.includes('/runs?')
    ? { ...scope, data_class: 'fictional', runs: [] } : row))
  await assert.rejects(getRuns(scope, signal), /Unexpected book/)
  assert.deepEqual(await getRuns(scope, signal, 'fictional'), [])
  await assert.rejects(getSummary(row, signal), /Unexpected data source/)
})

test('invalid scope, unavailable service and empty books never load local examples', async t => {
  const scope = { experiment_id: 'test', book_id: 'empty' }
  const signal = new AbortController().signal
  const fetch = t.mock.method(globalThis, 'fetch', async () => new Response(null, { status: 503 }))
  await assert.rejects(getRuns({ ...scope, book_id: ' ' }, signal), /Invalid book scope/)
  assert.equal(fetch.mock.callCount(), 0)
  await assert.rejects(getRuns(scope, signal), /503/)
  fetch.mock.mockImplementation(async () => Response.json({ ...scope, data_class: 'historical', runs: [] }))
  assert.deepEqual(await getRuns(scope, signal), [])
})

test('checkpoint cash, realized and open results reconcile to the saved equity, including gaps', () => {
  const paise = value => Math.round(Number(value) * 100)
  for (const row of rows) {
    validateSummary(row, row)
    const p = row.history.at(-1)
    if (!p) {
      assert.ok(row.event_research, `expected event_research when history is empty on ${row.run_id}`)
      continue
    }
    assert.equal(paise(p.cash), paise(p.settled_cash) + paise(p.unsettled))
    if (p.equity === null) {
      assert.ok(p.positions.some(position => position.mark === null))
      assert.deepEqual([p.net_pnl, p.unrealized_pnl, p.drawdown], [null, null, null])
    } else {
      assert.equal(paise(p.net_pnl), paise(p.realized_pnl) + paise(p.unrealized_pnl) - paise(p.fees))
      assert.equal(paise(p.equity), paise(p.cash) +
        p.positions.reduce((total, position) => total + position.shares * paise(position.mark), 0))
    }
  }
  const stale = rows.find(row => row.readiness.some(check => check.status === 'stale'))
  assert.equal(stale.benchmark, null)
  assert.ok(stale.readiness.some(check => check.blocks_entry))
})

test('a delayed response cannot replace the current checkpoint even if transport ignores cancellation', async t => {
  const [earlier, later] = rows
  const delayed = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', async url => {
    const query = new URL(url, 'http://localhost').searchParams
    assert.deepEqual([...query.keys()], ['experiment_id', 'book_id', 'run_id', 'as_of'])
    return query.get('as_of') === earlier.as_of ? delayed.promise : Response.json(later)
  })
  const controller = new AbortController()
  const pending = getSummary(earlier, controller.signal, 'fictional')
  controller.abort()
  const current = await getSummary(later, new AbortController().signal, 'fictional')
  delayed.resolve(Response.json(earlier))
  await assert.rejects(pending, { name: 'AbortError' })
  assert.equal(scopeKey(current), scopeKey(later))
})

test('reject changed scope, future points, and false zero values for unpriced positions', () => {
  const [plan, opening] = rows
  assert.throws(() => validateSummary(opening, plan))
  assert.throws(() => validateSummary({ ...plan, history: opening.history }, plan))
  assert.throws(() => validateSummary({ ...plan, book_id: 'other' }, plan))
  const gap = structuredClone(rows.find(row => row.history.at(-1).pricing === 'missing'))
  gap.history.at(-1).equity = '0'
  assert.throws(() => validateSummary(gap, gap))
})

test('markets and AI research preserve oil, currency, benchmark-gap, and price-gap invariants', () => {
  for (const row of rows) {
    assert.ok(row.markets, `missing markets on ${row.run_id}`)
    assert.ok(row.ai_research, `missing ai_research on ${row.run_id}`)
    assert.equal(
      row.markets.breadth.eligible + row.markets.breadth.unpriced,
      row.markets.breadth.universe_size,
    )
    assert.equal(
      row.markets.breadth.advancing + row.markets.breadth.declining + row.markets.breadth.unchanged,
      row.markets.breadth.eligible,
    )
    for (const c of row.ai_research.companies) {
      assert.ok(c.observed_movement.length > 0)
      assert.ok(c.possible_causes.length > 0)
      assert.ok(c.what_would_change.length > 0)
    }
  }

  // Oil scenario & intraday reversal on candidate-17
  const oilPlan = rows.find(r => r.run_id === 'candidate-17' && r.as_of.includes('T09:00:'))
  const oilOpen = rows.find(r => r.run_id === 'candidate-17' && r.as_of.includes('T09:16:'))
  assert.ok(oilPlan.markets.events.some(e => e.headline.toLowerCase().includes('fuel') || e.direction === 'headwind'))
  assert.ok(!oilPlan.markets.events.some(e => e.headline.includes('reversed prior outlook')))
  assert.ok(oilOpen.markets.events.some(e => e.headline.includes('reversed prior outlook')))
  assert.ok(oilOpen.ai_research.critic_disagreements.some(d => d.includes('reversed')))
  // Pre-open 09:00 must keep 2026-12-17 opening price null (unconnected gap), never 0
  assert.ok(oilPlan.markets.price_series.every(s => s.points.at(-1).price_inr === null))

  // Currency scenario on candidate-18
  const fxOpen = rows.find(r => r.run_id === 'candidate-18' && r.as_of.includes('T09:16:'))
  const baywing = fxOpen.ai_research.companies.find(c => c.code === 'B')
  assert.ok(baywing.contrary_evidence.some(x => x.toLowerCase().includes('rupee') || x.toLowerCase().includes('lease')))
  assert.ok(baywing.missing_inputs.some(x => x.toLowerCase().includes('currency')))

  // Missing benchmark on delayed fuel scenario -> unknown regime and null market excess
  const delayed = rows.find(r => r.book_id === 'delayed' && r.as_of.includes('T09:16:'))
  assert.equal(delayed.benchmark, null)
  assert.equal(delayed.markets.regime, 'unknown')
  assert.ok(delayed.markets.sectors.every(s => s.excess_vs_market_pp === null))

  // Unpriced exit day (2026-12-22) keeps price_inr and holding mark null, and rejects false zero
  const exitGap = rows.find(r => r.run_id === 'candidate-21' && r.as_of.startsWith('2026-12-22'))
  assert.ok(exitGap.markets.price_series.every(s => s.points.at(-1).price_inr === null))
  assert.equal(exitGap.ai_research.affected_holdings[0].mark, null)

  const badZeroPrice = structuredClone(exitGap)
  badZeroPrice.markets.price_series[0].points.at(-1).price_inr = '0'
  assert.throws(() => validateSummary(badZeroPrice, badZeroPrice))

  const badFutureEvent = structuredClone(oilPlan)
  badFutureEvent.markets.events[0].available_from = '2026-12-17T09:10:00+05:30'
  assert.throws(() => validateSummary(badFutureEvent, badFutureEvent))
})

test('learning centre tracks sparse sample counts, calibration, misses, unresolved outcomes, and approved vs draft lessons', () => {
  for (const row of rows) {
    assert.ok(row.learning, `missing learning on ${row.run_id}`)
    assert.equal(row.learning.verdict, 'engineering only')
    assert.equal(row.learning.judgement, 'inconclusive')
    assert.ok(row.learning.paired_count < row.learning.minimum_pairs)
    assert.equal(
      row.learning.calibration_bands.reduce((sum, b) => sum + b.count, 0),
      row.learning.paired_count,
    )
  }

  // 17 Dec: 0 settled pairs, 3 pending unresolved outcomes, no bootstrap CI yet
  const d17 = rows.find(r => r.run_id === 'candidate-17' && r.as_of.includes('T09:00:'))
  assert.equal(d17.learning.paired_count, 0)
  assert.equal(d17.learning.unresolved_count, 3)
  assert.equal(d17.learning.gain_ci_95, null)

  // 18 Dec 09:16: 3 settled pairs, 4 pending unresolved, 1 draft + 1 quarantined demo (neither trusted!)
  const d18 = rows.find(r => r.run_id === 'candidate-18' && r.as_of.includes('T09:16:'))
  assert.equal(d18.learning.paired_count, 3)
  assert.equal(d18.learning.unresolved_count, 4)
  assert.ok(d18.learning.lessons.some(x => x.status === 'draft' && x.trusted_for_retrieval === false))
  assert.ok(d18.learning.lessons.some(x => x.status === 'quarantined_demo' && x.trusted_for_retrieval === false))

  // 21 Dec 09:16 & 22 Dec 09:16: 7/30 pairs -> inconclusive, 95% CI populated, approved human lesson vs draft
  const d22 = rows.find(r => r.run_id === 'candidate-21' && r.as_of.startsWith('2026-12-22T09:16:'))
  assert.equal(d22.learning.paired_count, 7)
  assert.ok(Array.isArray(d22.learning.gain_ci_95))
  assert.ok(d22.learning.misses.length > 0)
  assert.ok(d22.learning.lessons.some(x => x.status === 'approved' && x.trusted_for_retrieval === true))
  assert.ok(d22.learning.lessons.some(x => x.status === 'draft' && x.trusted_for_retrieval === false))
  assert.equal(d22.learning.book_tracking.length, 2)

  // Reject trusting an unapproved draft or claiming non-inconclusive on <30 pairs
  const badDraftTrust = structuredClone(d18)
  badDraftTrust.learning.lessons[0].trusted_for_retrieval = true
  assert.throws(() => validateSummary(badDraftTrust, badDraftTrust))

  const badJudgement = structuredClone(d22)
  badJudgement.learning.judgement = 'review_required'
  assert.throws(() => validateSummary(badJudgement, badJudgement))
})

test('connected event research renders 09:00, 09:01 and 11:31 IST without portfolio steps and discards stale responses', async t => {
  const connRows = rows.filter(r => r.book_id === 'event-research' && r.run_id === 'oil-event-17')
  assert.equal(connRows.length, 3)
  const [w0, w1, w2] = connRows

  for (const r of connRows) {
    assert.deepEqual(r.history, [])
    assert.ok(r.event_research)
    assert.equal(r.event_research.reader_label, 'Offline mock reader (fictional)')
    assert.equal(r.event_research.policy_status, 'shadow_advisory_only')
    assert.equal(r.event_research.critic_outcome, 'passed')
    assert.ok(r.as_of.endsWith('+05:30'))
    assert.ok(r.event_research.morning_cutoff.endsWith('+05:30'))
  }

  assert.deepEqual(w0.event_research.windows.map(w => w.window), [0])
  assert.equal(w0.event_research.windows[0].revision, 1)
  assert.equal(w0.event_research.windows[0].supersedes_revision, null)
  assert.equal(w0.event_research.windows[0].sector_direction, 'headwind')
  assert.equal(w0.event_research.windows[0].outlook_reversed, false)

  assert.deepEqual(w1.event_research.windows.map(w => w.window), [0, 1])
  assert.equal(w1.event_research.windows[1].revision, 2)
  assert.equal(w1.event_research.windows[1].supersedes_revision, 1)
  assert.equal(w1.event_research.windows[1].sector_direction, 'neutral')

  assert.deepEqual(w2.event_research.windows.map(w => w.window), [0, 1, 2])
  assert.equal(w2.event_research.windows[2].revision, 3)
  assert.equal(w2.event_research.windows[2].supersedes_revision, 2)
  assert.equal(w2.event_research.windows[2].sector_direction, 'tailwind')
  assert.equal(w2.event_research.windows[2].outlook_reversed, true)
  assert.ok(w2.event_research.affected_companies.length > 0)
  assert.ok(w2.event_research.unknowns.length > 0)

  // Reject future revision window in validateSummary
  const futureWin = structuredClone(w0)
  futureWin.event_research.windows[0].cutoff = '2026-12-17T11:31:00+05:30'
  assert.throws(() => validateSummary(futureWin, futureWin))

  // Stale 09:00 response is discarded when viewer switched to 11:31 IST correction
  const delayed0900 = Promise.withResolvers()
  t.mock.method(globalThis, 'fetch', async url => {
    const query = new URL(url, 'http://localhost').searchParams
    return query.get('as_of') === w0.as_of ? delayed0900.promise : Response.json(w2)
  })
  const staleCtrl = new AbortController()
  const stalePending = getSummary(w0, staleCtrl.signal, 'fictional')
  staleCtrl.abort()
  const fresh1131 = await getSummary(w2, new AbortController().signal, 'fictional')
  delayed0900.resolve(Response.json(w0))
  await assert.rejects(stalePending, { name: 'AbortError' })
  assert.equal(scopeKey(fresh1131), scopeKey(w2))
  assert.equal(fresh1131.event_research.selected_window, 2)
})
