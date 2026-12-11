// A copy of MeshFu's web/src/lib/sorting.svelte.ts for plugin pages (each plugin bundles its own; keep the two the same).
// Any list sorted by any of its columns, either way: every list can be sorted by every column it shows.
// One sorter per list, kept in this browser under the list's name. Tables use <SortTh> for their headings; lists of
// cards or rows without headings use <SortPick>, a "Sort" menu offering every column both ways.
//
//   const s = sorter('radios', {
//     name: { label: 'Name', get: (r) => r.label },
//     state: { label: 'Connected', get: (r) => r.connected, kind: 'flag' },
//     heard: { label: 'Last heard', get: (r) => r.last_heard, kind: 'time' },
//   }, 'name')
//   {#each s.sort(list) as r}   <SortTh {s} key="name" />   <SortPick {s} />
//
// kind decides the words for the two ways and which way a first click takes: text (A to Z), number (lowest first),
// time (newest first) and flag (the yes ones first, or at the end). A list whose order means something (a draw order, slots, a
// route's stops) names that order as a column too, kind 'order', so it can always be put back.
export type Kind = 'text' | 'number' | 'time' | 'flag' | 'order'
export type Col<T> = { label: string; get: (x: T) => unknown; kind?: Kind }
export type Sorter<T> = {
  readonly key: string
  readonly dir: 'asc' | 'desc'
  readonly cols: Record<string, Col<T>>
  sort: (list: readonly T[]) => T[]
  by: (key: string) => void
  set: (key: string, dir: 'asc' | 'desc') => void
  aria: (key: string) => 'ascending' | 'descending' | undefined
  options: () => [string, string][]
  natural: () => boolean
}

const firstWay = (kind?: Kind): 'asc' | 'desc' => (kind === 'time' || kind === 'flag' ? 'desc' : 'asc')

/** Two values in a sensible order: empty ones last, numbers as numbers, text with numbers in it as people read it. */
export function compare(a: unknown, b: unknown): number {
  const none = (v: unknown) => v == null || v === '' || (typeof v === 'number' && Number.isNaN(v))
  if (none(a) || none(b)) return none(a) && none(b) ? 0 : none(a) ? 1 : -1
  if (typeof a === 'boolean' || typeof b === 'boolean') return +!!a - +!!b
  if (typeof a === 'number' && typeof b === 'number') return a - b
  return String(a).localeCompare(String(b), undefined, { numeric: true, sensitivity: 'base' })
}

/** The words for one column one way, for a Sort menu: "Name, A to Z", "Battery, highest first", "Unread first". */
export function wayLabel(col: { label: string; kind?: Kind }, dir: 'asc' | 'desc'): string {
  const k = col.kind || 'text'
  if (k === 'flag') return dir === 'desc' ? `${col.label} first` : `${col.label} at the end`
  if (k === 'order') return dir === 'asc' ? `${col.label}` : `${col.label}, reversed`
  const w = k === 'number' ? (dir === 'asc' ? 'lowest first' : 'highest first') : k === 'time' ? (dir === 'asc' ? 'oldest first' : 'newest first') : dir === 'asc' ? 'A to Z' : 'Z to A'
  return `${col.label}, ${w}`
}

export function sorter<T>(id: string, cols: Record<string, Col<T>>, first: string, firstDir?: 'asc' | 'desc'): Sorter<T> {
  const store = 'meshfu-sort:' + id
  let saved: any = null
  try { saved = JSON.parse(localStorage.getItem(store) || 'null') } catch { /* start fresh */ }
  const start = saved && saved.key in cols ? saved.key : first
  const st = $state({ key: start, dir: (saved && saved.key in cols && (saved.dir === 'asc' || saved.dir === 'desc') ? saved.dir : firstDir || firstWay(cols[start]?.kind)) as 'asc' | 'desc' })
  const keep = () => { try { localStorage.setItem(store, JSON.stringify({ key: st.key, dir: st.dir })) } catch { /* private window: not kept */ } }
  return {
    get key() { return st.key },
    get dir() { return st.dir },
    cols,
    sort(list) {
      const col = cols[st.key] || cols[first]
      if (!col) return [...list]
      const sign = st.dir === 'desc' ? -1 : 1
      // ties keep the order the list came in (Array.prototype.sort is stable)
      return [...list].sort((a, b) => {
        const x = col.get(a), y = col.get(b)
        const none = (v: unknown) => v == null || v === ''
        if (none(x) || none(y)) return compare(x, y)                 // empty ones last either way
        return sign * compare(x, y)
      })
    },
    by(key) {
      if (!(key in cols)) return
      st.dir = st.key === key ? (st.dir === 'asc' ? 'desc' : 'asc') : firstWay(cols[key].kind)
      st.key = key
      keep()
    },
    set(key, dir) { if (key in cols) { st.key = key; st.dir = dir; keep() } },
    aria(key) { return st.key === key ? (st.dir === 'asc' ? 'ascending' : 'descending') : undefined },
    options() {
      return Object.entries(cols).flatMap(([k, c]) => {
        const ways: ('asc' | 'desc')[] = firstWay(c.kind) === 'desc' ? ['desc', 'asc'] : ['asc', 'desc']
        return ways.map((d) => [k + ':' + d, wayLabel(c, d)] as [string, string])
      })
    },
    natural() { return cols[st.key]?.kind === 'order' && st.dir === 'asc' },
  }
}
