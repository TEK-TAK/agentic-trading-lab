import { scopeKey, validateSummary, type Selection, type Summary } from './receipts'

export const companies = [
  { code: 'A', name: 'Aster Air', venues: ['NSE', 'BSE'] },
  { code: 'B', name: 'Baywing', venues: ['NSE', 'BSE'] },
  { code: 'C', name: 'Cloud Finch', venues: ['NSE'] },
  { code: 'D', name: 'Dawn Skies', venues: ['BSE'] },
  { code: 'E', name: 'Elm Freight', venues: ['NSE'] },
  { code: 'F', name: 'Fern Cargo', venues: ['BSE'] },
]

export const listingCount = companies.reduce((sum, company) => sum + company.venues.length, 0)

export type Choice = Selection & { cutoff: string; name: string } & (
  { mode: 'saved'; summary: Summary } | { mode: 'viewer' } | { mode: 'coverage'; eligible: number }
)

const labels = new Map([
  ['book-five-branch-v2', 'Five analysts'],
  ['pair', 'Multiple holdings'],
  ['delayed', 'Delayed fuel data'],
  ['event-research', 'Connected event research'],
])

export async function loadSamples(): Promise<Choice[]> {
  const { default: receipts } = await import('./receipts.json')
  const items: Choice[] = receipts.map(row => {
    const { experiment_id, book_id, run_id, cutoff, as_of } = row
    const scope = { experiment_id, book_id, run_id, as_of }
    validateSummary(row, scope)
    return { ...scope, cutoff, name: labels.get(book_id) ?? book_id, mode: 'saved', summary: row }
  })
  // The older three-role example has coverage but no V2 book receipts.
  for (const day of ['17', '18', '21']) {
    for (const time of ['09:00', '09:16']) {
      items.push({
        mode: 'coverage', name: 'Three analysts', eligible: day === '17' ? 3 : 4,
        experiment_id: 'trial-predecision-v1', book_id: 'book-predecision-v1', run_id: `original-${day}`,
        cutoff: `2026-12-${day}T09:00:00+05:30`, as_of: `2026-12-${day}T${time}:00+05:30`,
      })
    }
  }
  return items
}

const storageKey = 'trading-lab:fixture-scope:v1'

function keyFor(s: Choice) {
  return s.mode === 'viewer' ? `trading-lab:viewer:${s.experiment_id}|${s.book_id}` : storageKey
}

function storageBlocked(error: unknown) {
  if (!(error instanceof DOMException)) throw error
  return 'Browser storage is unavailable. Your selection will only last until you reload.'
}

export function restoreSelection(selections: Choice[]) {
  const first = selections[0]
  if (!first) throw new Error('No saved selections')
  try {
    const key = localStorage.getItem(keyFor(first))
    const saved = selections.find(s => scopeKey(s) === key)
    return { selection: saved ?? first, notice: key && !saved ? 'Previous sample unavailable. Showing the first session.' : '' }
  } catch (error) {
    return { selection: first, notice: storageBlocked(error) }
  }
}

export function saveSelection(selection: Choice) {
  try {
    localStorage.setItem(keyFor(selection), scopeKey(selection))
    return { selection, notice: '' }
  } catch (error) {
    return { selection, notice: storageBlocked(error) }
  }
}
