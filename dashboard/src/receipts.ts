export type Scope = { experiment_id: string; book_id: string }
export type Selection = Scope & { run_id: string; as_of: string }
type Position = { code: string; venue: string; shares: number; basis_inr: string; mark: string | null }
type Fill = { code: string; venue: string; action: string; quantity: number; price: string | null; charges: string }
export type BookPoint = {
  step: number
  as_of: string
  cash: string
  settled_cash: string
  unsettled: string
  fees: string
  equity: string | null
  net_pnl: string | null
  realized_pnl: string
  unrealized_pnl: string | null
  drawdown: string | null
  pricing: 'pending' | 'flat' | 'marked' | 'missing'
  positions: Position[]
  fills: Fill[]
}
type Check = {
  source: string; status: string; required: boolean; blocks_entry: boolean
  last_receipt: string | null; max_age_seconds: number | null
}
export type ImpactDirection = 'headwind' | 'tailwind' | 'mixed_competing' | 'neutral'
export type BreadthView = {
  universe_size: number; eligible: number; advancing: number
  declining: number; unchanged: number; unpriced: number
  advancing_pct: string | null
}
export type MoverRow = {
  code: string; issuer: string; industry: string; venue: string | null
  direction: 'up' | 'down' | 'flat' | 'unpriced'
  last_pct: string | null; momentum_5_pct: string | null
  sector_excess_5_pp: string | null; note: string | null
}
export type PricePoint = { session: string; price_inr: string | null }
export type PriceHistorySeries = { code: string; issuer: string; points: PricePoint[] }
export type SectorCell = {
  industry: string; securities_count: number; eligible_count: number
  direction: 'up' | 'down' | 'flat' | 'unknown'
  return_5_pct: string | null; excess_vs_market_pp: string | null
}
export type TimelineEvent = {
  event_id: string; category: 'macro' | 'filing' | 'challenge' | 'advisory'
  subject: string; published_at: string; available_from: string
  direction: ImpactDirection; headline: string; source_ref: string
}
export type MarketsView = {
  regime: 'rising' | 'declining' | 'sideways' | 'volatile' | 'unknown'
  breadth: BreadthView; movers: MoverRow[]; price_series: PriceHistorySeries[]
  sectors: SectorCell[]; events: TimelineEvent[]
}
export type SourceCitationView = {
  ref: string; kind: string; available_from: string; summary: string
}
export type AffectedHoldingView = {
  code: string; issuer: string; venue: 'NSE' | 'BSE'; shares: number
  mark: string | null; direction: ImpactDirection; exposure_note: string
}
export type CompanyResearchView = {
  code: string; issuer: string; industry: string; venue: string | null
  status: 'eligible' | 'excluded'; direction: ImpactDirection
  observed_movement: string; possible_causes: string[]
  contrary_evidence: string[]; missing_inputs: string[]
  what_would_change: string[]; sources: SourceCitationView[]
}
export type ResearchView = {
  affected_holdings: AffectedHoldingView[]
  companies: CompanyResearchView[]
  critic_disagreements: string[]
}
export type EventAffectedCompanyView = {
  code: string; issuer: string; sector: string
  direction: ImpactDirection; prior_direction: ImpactDirection | null
  direction_reversed: boolean; evidence_refs: string[]; unknowns: string[]
}
export type EventRevisionView = {
  window: number; cutoff: string
  stage: 'reserved' | 'journal_published' | 'plan_frozen' | 'published' | 'blocked'
  source_id: string; source_event_id: string
  revision: number | null; supersedes_revision: number | null
  change_pct: string | null; sector_direction: ImpactDirection | null
  outlook_reversed: boolean; assessment_id: string | null
  supersedes_assessment_id: string | null; blocked_reason: string | null
}
export type EventResearchView = {
  event_scenario_id: string
  reader_label: 'Offline mock reader (fictional)'
  policy_status: 'shadow_advisory_only'
  canonical_decision_id: string
  morning_cutoff: string
  selected_window: number
  stage: 'reserved' | 'journal_published' | 'plan_frozen' | 'published' | 'blocked'
  critic_outcome: 'passed' | 'passed_after_recheck' | 'blocked' | 'pending'
  rechecks_used: number
  windows: EventRevisionView[]
  affected_companies: EventAffectedCompanyView[]
  unknowns: string[]
  disagreements: string[]
}
export type CalibrationBandView = {
  lower: string; upper: string; count: number; minimum_count: number
  predicted_pct: string | null; observed_pct: string | null
  status: 'measured' | 'insufficient'
}
export type ForecastMissView = {
  session: string; code: string; issuer: string
  action: 'CONSIDER' | 'SKIP'; probability_pct: string
  rose: boolean; miss_kind: 'skipped_winner' | 'considered_loser' | 'directional_miss'
}
export type UnresolvedOutcomeView = {
  session: string; code: string; issuer: string
  action: 'CONSIDER' | 'SKIP'; probability_pct: string
  reason: 'pending_next_open' | 'unpriced' | 'excluded'
}
export type LessonStatusView = {
  item_id: string; kind: 'drift_draft' | 'lesson_document'; subject: string
  status: 'approved' | 'draft' | 'quarantined_demo' | 'quarantined_unverified' | 'rejected' | 'rolled_back'
  trusted_for_retrieval: boolean; recorded_at: string; summary: string
}
export type BookTrackingRow = {
  step: number; run_id: string; session: string
  status: 'pending' | 'confirmed' | 'conflict'
}
export type LearningView = {
  verdict: 'engineering only'
  judgement: 'inconclusive' | 'review_required'
  paired_count: number; minimum_pairs: number
  skipped_scored_count: number; unresolved_count: number; settled_sessions: number
  model_version: string
  mean_brier: string | null; reference_brier: string | null; brier_gain_vs_reference: string | null
  gain_ci_95: [string, string] | null
  uncertainty_note: string
  calibration_bands: CalibrationBandView[]
  misses: ForecastMissView[]
  unresolved: UnresolvedOutcomeView[]
  lessons: LessonStatusView[]
  book_tracking: BookTrackingRow[]
}
export type Summary = Selection & {
  data_class: 'fictional' | 'historical'
  currency: 'INR'
  cutoff: string
  recorded_at: string
  market: string
  research: string
  coverage: { listings: number; issuers: number; securities: number; eligible: number; excluded: number }
  families: Record<string, string>
  findings: { status: string }[]
  history: BookPoint[]
  tracking: { status: string; step: number }[]
  readiness: Check[]
  previous_session: string
  benchmark: { end_session: string; known_at: string; notional: number; change_inr: string } | null
  markets?: MarketsView | null
  ai_research?: ResearchView | null
  learning?: LearningView | null
  event_research?: EventResearchView | null
  model_calls: number
  latency_ms: number | null
  tokens: number | null
}

export function scopeKey(s: Selection) {
  return [s.experiment_id, s.book_id, s.run_id, s.as_of].join('|')
}

const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === 'object' && !Array.isArray(value)
const money = (v: unknown) => typeof v === 'string' && /^-?\d+(\.\d+)?$/.test(v) && Number.isFinite(Number(v))
const instant = (v: unknown): v is string =>
  typeof v === 'string' && /(?:Z|[+-]\d\d:\d\d)$/.test(v) && Number.isFinite(Date.parse(v))
const count = (v: unknown): v is number => typeof v === 'number' && Number.isSafeInteger(v) && v >= 0
const identifier = (v: unknown): v is string => typeof v === 'string' && /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/.test(v)

function validPoint(p: unknown): p is BookPoint {
  if (!record(p) || !count(p.step) || !instant(p.as_of) ||
      ![p.cash, p.settled_cash, p.unsettled, p.fees, p.realized_pnl].every(money) ||
      !Array.isArray(p.positions) || !Array.isArray(p.fills)) return false
  const gap = p.pricing === 'missing' || p.pricing === 'pending'
  return (gap || p.pricing === 'marked' || p.pricing === 'flat') &&
    (p.pricing === 'flat') === (p.positions.length === 0) &&
    [p.equity, p.net_pnl, p.unrealized_pnl, p.drawdown].every(v => gap ? v === null : money(v)) &&
    p.positions.every((v: unknown) => record(v) && identifier(v.code) && identifier(v.venue) &&
      count(v.shares) && money(v.basis_inr) && (money(v.mark) || (gap && v.mark === null))) &&
    p.fills.every((v: unknown) => record(v) && identifier(v.code) && identifier(v.venue) &&
      typeof v.action === 'string' && count(v.quantity) && money(v.charges) &&
      (money(v.price) || (v.quantity === 0 && v.price === null)))
}

function validHistory(
  rows: unknown, cutoff: string, selected: string, eventWindows?: unknown,
): rows is BookPoint[] {
  if (!Array.isArray(rows)) return false
  let last = -Infinity
  for (const row of rows) {
    if (!validPoint(row)) return false
    const time = Date.parse(row.as_of)
    if (time < Date.parse(cutoff) || time <= last || time > Date.parse(selected)) return false
    last = time
  }
  const hasEventWindowAtSelected = Array.isArray(eventWindows) && eventWindows.some(
    w => record(w) && instant(w.cutoff) && w.cutoff === selected,
  )
  return (rows.at(-1)?.as_of ?? cutoff) === selected || hasEventWindowAtSelected
}

export function validateSummary(value: unknown, wanted: Selection): asserts value is Summary {
  if (!record(value) || (value.data_class !== 'fictional' && value.data_class !== 'historical') ||
      value.currency !== 'INR' ||
      value.experiment_id !== wanted.experiment_id || value.book_id !== wanted.book_id ||
      value.run_id !== wanted.run_id || value.as_of !== wanted.as_of ||
      !instant(value.cutoff) || !instant(value.recorded_at) || !instant(value.as_of)) {
    throw new Error('The response does not match this selection.')
  }
  const start = Date.parse(value.cutoff)
  const end = Date.parse(value.as_of)
  const c = value.coverage
  const b = value.benchmark
  if (start > end || !record(c) || !count(c.issuers) || !count(c.listings) || !count(c.securities) ||
      !count(c.eligible) || !count(c.excluded) || c.eligible + c.excluded !== c.securities ||
      typeof value.market !== 'string' || typeof value.research !== 'string' || !record(value.families) ||
      !Object.values(value.families).every(v => typeof v === 'string') ||
      !Array.isArray(value.findings) || !value.findings.every((f: unknown) => record(f) && typeof f.status === 'string') ||
      !validHistory(value.history, value.cutoff, value.as_of, record(value.event_research) ? value.event_research.windows : undefined) ||
      !Array.isArray(value.tracking) || !value.tracking.every((t: unknown) => record(t) && count(t.step) && identifier(t.status)) ||
      !Array.isArray(value.readiness) || !value.readiness.every((r: unknown) => record(r) && identifier(r.source) &&
        identifier(r.status) && typeof r.required === 'boolean' && typeof r.blocks_entry === 'boolean' &&
        (r.last_receipt === null || instant(r.last_receipt)) && (r.max_age_seconds === null || count(r.max_age_seconds))) ||
      !count(value.model_calls) || !(value.tokens === null || count(value.tokens)) ||
      !(value.latency_ms === null || count(value.latency_ms)) || typeof value.previous_session !== 'string' ||
      !(b === null || (record(b) && b.end_session === value.previous_session && instant(b.known_at) &&
        Date.parse(b.known_at) < start && count(b.notional) && money(b.change_inr)))) {
    throw new Error('Incomplete or inconsistent checkpoint.')
  }
  if (value.markets !== undefined && value.markets !== null) {
    const m = value.markets
    if (!record(m) || !record(m.breadth) || !Array.isArray(m.movers) ||
        !Array.isArray(m.price_series) || !Array.isArray(m.sectors) || !Array.isArray(m.events)) {
      throw new Error('Invalid markets projection.')
    }
    const selectedDay = value.as_of.slice(0, 10)
    for (const ev of m.events) {
      if (!record(ev) || !instant(ev.available_from) || Date.parse(ev.available_from) > end)
        throw new Error('Future market event in checkpoint.')
    }
    for (const series of m.price_series) {
      if (!record(series) || !Array.isArray(series.points)) throw new Error('Invalid price series.')
      for (const pt of series.points) {
        if (!record(pt) || typeof pt.session !== 'string' || pt.session > selectedDay ||
            !(pt.price_inr === null || (money(pt.price_inr) && Number(pt.price_inr) > 0))) {
          throw new Error('Missing price must remain null and never zero or future.')
        }
      }
    }
  }
  if (value.ai_research !== undefined && value.ai_research !== null) {
    const r = value.ai_research
    if (!record(r) || !Array.isArray(r.affected_holdings) || !Array.isArray(r.companies) ||
        !Array.isArray(r.critic_disagreements)) {
      throw new Error('Invalid research projection.')
    }
    for (const h of r.affected_holdings) {
      if (!record(h) || !(h.mark === null || (money(h.mark) && Number(h.mark) > 0)))
        throw new Error('Unpriced holding mark must remain null, never zero.')
    }
    for (const comp of r.companies) {
      if (!record(comp) || !Array.isArray(comp.sources)) throw new Error('Invalid company research.')
      for (const src of comp.sources) {
        if (!record(src) || !instant(src.available_from) || Date.parse(src.available_from) > start)
          throw new Error('Research citation exceeds frozen cutoff.')
      }
    }
  }
  if (value.learning !== undefined && value.learning !== null) {
    const l = value.learning
    if (!record(l) || l.verdict !== 'engineering only' || !count(l.paired_count) || !count(l.minimum_pairs) ||
        !Array.isArray(l.calibration_bands) || !Array.isArray(l.misses) ||
        !Array.isArray(l.unresolved) || !Array.isArray(l.lessons) || !Array.isArray(l.book_tracking)) {
      throw new Error('Invalid learning projection.')
    }
    if (l.paired_count < l.minimum_pairs && l.judgement !== 'inconclusive') {
      throw new Error('Sparse forecast sample must remain inconclusive.')
    }
    for (const item of l.lessons) {
      if (!record(item) || !instant(item.recorded_at) || Date.parse(item.recorded_at) > end)
        throw new Error('Future lesson or draft in checkpoint.')
      if (item.status !== 'approved' && item.trusted_for_retrieval !== false)
        throw new Error('Unapproved or quarantined lesson cannot be trusted for retrieval.')
    }
  }
  if (value.event_research !== undefined && value.event_research !== null) {
    const er = value.event_research
    if (!record(er) || !identifier(er.event_scenario_id) ||
        value.data_class !== 'fictional' || er.reader_label !== 'Offline mock reader (fictional)' ||
        er.policy_status !== 'shadow_advisory_only' ||
        typeof er.canonical_decision_id !== 'string' ||
        !instant(er.morning_cutoff) || !count(er.selected_window) ||
        typeof er.stage !== 'string' || typeof er.critic_outcome !== 'string' ||
        !count(er.rechecks_used) || !Array.isArray(er.windows) || !er.windows.length ||
        !Array.isArray(er.affected_companies) || !Array.isArray(er.unknowns) || !Array.isArray(er.disagreements)) {
      throw new Error('Invalid connected event-research projection.')
    }
    for (const w of er.windows) {
      if (!record(w) || !count(w.window) || !instant(w.cutoff) ||
          Date.parse(w.cutoff) < start || Date.parse(w.cutoff) > end ||
          !identifier(w.source_id) || !identifier(w.source_event_id) ||
          !(w.revision === null || count(w.revision)) ||
          !(w.supersedes_revision === null || count(w.supersedes_revision)) ||
          !(w.change_pct === null || money(w.change_pct)) ||
          typeof w.outlook_reversed !== 'boolean') {
        throw new Error('Invalid or future connected event revision window.')
      }
    }
    for (const comp of er.affected_companies) {
      if (!record(comp) || !identifier(comp.code) || typeof comp.issuer !== 'string' ||
          typeof comp.sector !== 'string' || !Array.isArray(comp.evidence_refs) || !Array.isArray(comp.unknowns)) {
        throw new Error('Invalid connected event affected company.')
      }
    }
  }
}

async function get(path: 'runs' | 'summary', scope: Scope | Selection, signal: AbortSignal): Promise<unknown> {
  const response = await fetch(`/api/investor/${path}?${new URLSearchParams(scope)}`, {
    signal, cache: 'no-store', credentials: 'omit', redirect: 'error',
  })
  if (!response.ok) throw new Error(`Viewer request failed (${response.status}).`)
  return response.json()
}

export async function getRuns(scope: Scope, signal: AbortSignal, expected: Summary['data_class'] = 'historical') {
  if (!identifier(scope.experiment_id) || !identifier(scope.book_id)) throw new Error('Invalid book scope.')
  const result = await get('runs', scope, signal)
  signal.throwIfAborted()
  if (!record(result) || result.data_class !== expected || !Array.isArray(result.runs) ||
      scope.experiment_id !== result.experiment_id || scope.book_id !== result.book_id) {
    throw new Error('Unexpected book.')
  }
  return result.runs.flatMap((run: unknown) => {
    if (!record(run) || !identifier(run.run_id) || !instant(run.cutoff) ||
        !Array.isArray(run.checkpoints) || !run.checkpoints.every(instant)) throw new Error('Invalid checkpoint list.')
    const { run_id, cutoff, checkpoints } = run
    return checkpoints.map(as_of => ({ ...scope, run_id, cutoff, as_of, data_class: expected }))
  })
}

export async function getSummary(selection: Selection & { cutoff: string }, signal: AbortSignal,
                                 expected: Summary['data_class'] = 'historical') {
  const { experiment_id, book_id, run_id, as_of } = selection
  const response = await get('summary', { experiment_id, book_id, run_id, as_of }, signal)
  signal.throwIfAborted()
  validateSummary(response, selection)
  if (response.data_class !== expected) throw new Error('Unexpected data source.')
  if (response.cutoff !== selection.cutoff) throw new Error('The decision cutoff changed.')
  return response
}
