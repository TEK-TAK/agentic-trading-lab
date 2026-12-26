import { scopeKey, type Selection, type Summary } from './receipts'

export type Choice = Selection & Pick<Summary, 'cutoff' | 'data_class'>

function keyFor(s: Choice) {
  return `trading-lab:viewer:${s.data_class}:${s.experiment_id}|${s.book_id}`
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
    return { selection: saved ?? first, notice: key && !saved ? 'Previous checkpoint unavailable. Showing the first session.' : '' }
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
