// A card opened with the phone's camera lands on this MeshFu at "/?join=<code>#plugin:household". The code is taken
// out of the address at once (so it does not stay in the browser's history or a bookmark) and kept for this tab until
// the pane asks for it; the pane then asks the person before using it.
const KEY = 'meshfu-household-join'

export function catchCode(): boolean {
  try {
    const q = new URLSearchParams(location.search)
    const code = q.get('join')
    if (!code) return false
    sessionStorage.setItem(KEY, code)
    q.delete('join')
    const rest = q.toString()
    history.replaceState(history.state, '', location.pathname + (rest ? '?' + rest : '') + '#plugin:household')
    window.dispatchEvent(new Event(KEY))                 // a pane already open takes it at once
    return true
  } catch { return false }
}

export function takeCode(): string {
  try { const c = sessionStorage.getItem(KEY) || ''; sessionStorage.removeItem(KEY); return c } catch { return '' }
}

// a pane already open hears of a code caught after it opened
export function onCode(fn: (code: string) => void): () => void {
  const h = () => { const c = takeCode(); if (c) fn(c) }
  window.addEventListener(KEY, h)
  return () => window.removeEventListener(KEY, h)
}
