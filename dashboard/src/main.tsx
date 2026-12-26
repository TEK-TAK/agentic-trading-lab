import { StrictMode, useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import {
  ArrowLeft, BrainCircuit, CalendarDays, ChartCandlestick, ChevronDown, CircleHelp,
  Clock3, Eye, GraduationCap, House, Layers, Menu, RefreshCw, SlidersHorizontal,
  WalletCards, X, type LucideIcon,
} from 'lucide-react'
import '@fontsource-variable/dm-sans'
import './style.css'
import { restoreSelection, saveSelection, type Choice } from './selection'
import { getRuns, getSummary, scopeKey, type Scope, type Summary } from './receipts'
import { Advanced, Home, Learning, Markets, Portfolio, Research, stamp } from './Views'

const pages = [
  { id: 'home', name: 'Home', icon: House, message: '' },
  { id: 'markets', name: 'Markets', icon: ChartCandlestick,
    message: 'This checkpoint has no price series or sector comparisons to display.' },
  { id: 'research', name: 'AI Research', icon: BrainCircuit,
    message: 'Detailed analyst explanations and source excerpts are not included in this preview.' },
  { id: 'portfolio', name: 'Portfolio', icon: WalletCards, message: 'This book has screening counts only.' },
  { id: 'learning', name: 'Learning Centre', icon: GraduationCap,
    message: 'No scored forecasts or reviewed lessons are loaded for this session.' },
  { id: 'advanced', name: 'Advanced', icon: SlidersHorizontal, message: 'This book has no saved diagnostics.' },
] as const

const dateFormat = new Intl.DateTimeFormat('en-IN', {
  day: 'numeric', month: 'short', year: 'numeric', timeZone: 'Asia/Kolkata',
})
const formatDate = (date: string) => dateFormat.format(new Date(date))
const currentPage = () => location.hash.slice(1) || 'home'

function Picker({ label, icon: Icon, value, options, onChange }: {
  label: string
  icon: LucideIcon
  value: string
  options: { value: string; label: string }[]
  onChange: (value: string) => void
}) {
  return (
    <label className="picker">
      <Icon size={20} />
      <span>{label}</span>
      <select aria-label={label} value={value} onChange={event => onChange(event.target.value)}>
        {options.map(item => <option key={item.value} value={item.value}>{item.label}</option>)}
      </select>
      <ChevronDown className="down" size={17} />
    </label>
  )
}

function Selectors({ choices, selection, change }: {
  choices: Choice[]; selection: Choice; change: (next: Choice) => void
}) {
  const currentBook = choices.filter(c => c.book_id === selection.book_id && c.experiment_id === selection.experiment_id)
  const books = new Map(choices.map(c => [c.book_id, c.book_id]))
  const runs = new Map(currentBook.map(c => [c.run_id, formatDate(c.cutoff)]))
  const times = currentBook.filter(c => c.run_id === selection.run_id)
  const choose = (options: Choice[]) => {
    const next = options.find(c => c.as_of === selection.as_of)
      ?? options.find(c => c.as_of.slice(11, 16) === selection.as_of.slice(11, 16)) ?? options[0]
    if (!next) throw new Error('Unknown checkpoint')
    change(next)
  }
  return (
    <section className="scope" aria-label="Investigation selection">
      <Picker label="Research book" icon={Layers} value={selection.book_id}
        options={Array.from(books, ([value, label]) => ({ value, label }))}
        onChange={id => choose(choices.filter(c => c.book_id === id))} />
      <Picker label="Session" icon={CalendarDays} value={selection.run_id}
        options={Array.from(runs, ([value, date]) => ({
          value, label: [...runs.values()].filter(d => d === date).length > 1 ? `${date} · ${value}` : date,
        }))}
        onChange={id => choose(currentBook.filter(c => c.run_id === id))} />
      <Picker label="Checkpoint (IST)" icon={Clock3} value={selection.as_of}
        options={times.map(c => ({ value: c.as_of, label: stamp(c.as_of) }))}
        onChange={time => choose(times.filter(c => c.as_of === time))} />
    </section>
  )
}

function ViewerBook({ scope }: { scope: Scope }) {
  const [choices, setChoices] = useState<Choice[]>()
  const [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    getRuns(scope, controller.signal, params.get('archive') === 'fictional' ? 'fictional' : 'historical').then(options => {
      if (!controller.signal.aborted) setChoices(options)
    }).catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [scope])
  if (error) return <main role="alert">Market data unavailable. Check the viewer connection and the book’s data source, then reload.</main>
  if (!choices) return <main role="status">Loading saved checkpoints…</main>
  if (!choices.length) return <main role="status">No saved research in this book.</main>
  return <Workspace choices={choices} />
}

function Workspace({ choices }: { choices: Choice[] }) {
  const [{ selection, notice }, setSelection] = useState(() => restoreSelection(choices))
  const [refresh, setRefresh] = useState(0)
  const [route, setRoute] = useState(currentPage)
  const [menuOpen, setMenuOpen] = useState(false)
  const menuButton = useRef<HTMLButtonElement>(null)
  const heading = useRef<HTMLHeadingElement>(null)
  const about = useRef<HTMLDialogElement>(null)
  const page = pages.find(item => item.id === route)
  const title = page?.name ?? 'Page not found'
  const Icon = page?.icon ?? CircleHelp

  function visit() {
    setRoute(currentPage())
    setMenuOpen(false)
    requestAnimationFrame(() => heading.current?.focus())
  }

  useEffect(() => {
    window.addEventListener('hashchange', visit)
    return () => window.removeEventListener('hashchange', visit)
  }, [])
  useEffect(() => { document.title = `${title} · Trading Lab` }, [title])

  return (
    <div className="shell">
      <button className="skip" onClick={() => heading.current?.focus()}>Skip to content</button>
      <aside onKeyDown={event => {
        if (event.key === 'Escape' && menuOpen) {
          setMenuOpen(false)
          menuButton.current?.focus()
        }
      }}>
        <div className="brand">
          <svg viewBox="0 0 36 36" width="36" height="36" aria-hidden="true">
            <rect width="36" height="36" rx="10" fill="#7be6bd" />
            <path d="M9 25V19 M17 25V14 M25 25V9" stroke="#10292b" strokeWidth="4" strokeLinecap="round" />
          </svg>
          Trading Lab
          <button className="menu" ref={menuButton} aria-label="Navigation menu"
            aria-expanded={menuOpen} aria-controls="sections" onClick={() => setMenuOpen(!menuOpen)}>
            {menuOpen ? <X /> : <Menu />}
          </button>
        </div>
        <nav id="sections" aria-label="Dashboard" className={menuOpen ? 'open' : ''}>
          <p>Workspace</p>
          {pages.map(({ id, name, icon: NavIcon }) =>
            <a key={id} href={`#${id}`} aria-current={route === id ? 'page' : undefined}
              onClick={() => { if (route === id) visit() }}>
              <NavIcon size={20} />{name}
            </a>)}
        </nav>
        <div className="sidebar-footer">
          <Eye size={18} />
          <div><strong>Read-only mode</strong><span>No live data or orders</span></div>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <span className="badge">{selection.data_class === 'fictional' ? 'Fictional archive' : 'Historical research'}</span>
          <button className="about" aria-label="Refresh checkpoint" onClick={() => setRefresh(v => v + 1)}>
            <RefreshCw size={18} /><span className="long-label">Refresh</span>
          </button>
          <button className="about" aria-label="About this preview" onClick={() => about.current?.showModal()}>
            <CircleHelp size={18} /><span>About<span className="long-label"> this preview</span></span>
          </button>
        </header>
        <main>
          <div className="intro">
            <div>
              <h1 ref={heading} tabIndex={-1}>{title}</h1>
              <p>Indian equities · Saved book</p>
            </div>
            <div className="observed" aria-live="polite" aria-atomic="true">
              <span>Last observation</span>
              <time dateTime={selection.as_of}>{stamp(selection.as_of)}</time>
            </div>
          </div>
          <Selectors choices={choices} selection={selection} change={next => setSelection(saveSelection(next))} />
          {notice && <p role="status">{notice}</p>}
          <SelectedView key={`${scopeKey(selection)}:${refresh}`} selection={selection} route={route}>
              <section className="card pending">
                <div className="symbol"><Icon size={34} /></div>
                <h2>{page ? 'Not in this preview' : 'Unknown section'}</h2>
                <p>{page?.message ?? 'Choose one of the six dashboard sections.'}</p>
                <a href="#home"><ArrowLeft size={17} />Back to Home</a>
              </section>
          </SelectedView>
          <footer>Local preview · Read only · No real money or orders</footer>
        </main>
      </div>
      <dialog ref={about} aria-labelledby="about-title" onKeyDown={event => {
        if (event.key === 'Escape') {
          event.preventDefault()
          event.currentTarget.close()
        }
      }}>
        <form method="dialog"><button aria-label="Close"><X size={20} /></button></form>
        <h2 id="about-title">About this preview</h2>
        <p>Screening counts are fixed at the decision cutoff. Paper fills are not real orders.</p>
        <p>This view reads a saved book through the local viewer. Your selection stays in this browser.</p>
        <dl>
          <dt>Experiment</dt><dd>{selection.experiment_id}</dd>
          <dt>Book</dt><dd>{selection.book_id}</dd>
          <dt>Run</dt><dd>{selection.run_id}</dd>
          <dt>As of</dt><dd>{stamp(selection.as_of)}</dd>
        </dl>
      </dialog>
    </div>
  )
}

function SelectedView({ selection, route, children }: {
  selection: Choice; route: string; children: React.ReactNode
}) {
  const [data, setData] = useState<Summary>()
  const [error, setError] = useState(false)
  useEffect(() => {
    setData(undefined)
    setError(false)
    const wanted = scopeKey(selection)
    const controller = new AbortController()
    getSummary(selection, controller.signal, selection.data_class).then(summary => {
      if (!controller.signal.aborted && scopeKey(summary) === wanted) setData(summary)
    }).catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [selection])

  if (error) return <p className="note warning" role="alert">Checkpoint unavailable or mismatched. Refresh to retry.</p>
  if (!data) return <p role="status">Reading the selected checkpoint…</p>
  return <>
    <p className="sample">{data.market === 'BOTH' ? 'NSE + BSE' : data.market} · {data.coverage.issuers} companies · {data.coverage.listings} listings</p>
    {route === 'home' ? <Home data={data} />
      : route === 'markets' ? <Markets data={data} />
      : route === 'research' ? <Research data={data} />
      : route === 'portfolio' ? <Portfolio data={data} />
      : route === 'learning' ? <Learning data={data} />
      : route === 'advanced' ? <Advanced data={data} /> : children}
  </>
}

function SelectBook() {
  return <main className="open-book">
    <section className="card">
      <h1>Open saved research</h1>
      <p>Enter the experiment and book identifiers from your research service.</p>
      <form method="get" className="scope">
        <label>Experiment ID <input name="experiment_id" required maxLength={128} /></label>
        <label>Book ID <input name="book_id" required maxLength={128} /></label>
        <button type="submit">Open book</button>
      </form>
    </section>
  </main>
}

const root = document.getElementById('root')
if (!root) throw new Error('Missing dashboard root')
const params = new URLSearchParams(location.search)
const experiment_id = params.get('experiment_id')
const book_id = params.get('book_id')
const app = experiment_id && book_id ? <ViewerBook scope={{ experiment_id, book_id }} /> : <SelectBook />
createRoot(root).render(<StrictMode>{app}</StrictMode>)
