<script lang="ts">
  // The Handheld radios plugin's pane, made to look and behave like CHIRP: a menu bar, a tab for each open list, the
  // memory grid (every slot, empty ones too) edited in place, the usual keys, and Read from radio / Write to radio.
  // It reaches MeshFu only through `meshfu`, the page interface (version 2).
  import { flushSync, onDestroy, onMount, tick } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()

  // ---- CHIRP's columns and value lists (chirp/chirp_common.py)
  const TONES = [67.0, 69.3, 71.9, 74.4, 77.0, 79.7, 82.5, 85.4, 88.5, 91.5, 94.8, 97.4, 100.0, 103.5, 107.2, 110.9, 114.8, 118.8, 123.0, 127.3,
    131.8, 136.5, 141.3, 146.2, 151.4, 156.7, 159.8, 162.2, 165.5, 167.9, 171.3, 173.8, 177.3, 179.9, 183.5, 186.2, 189.9, 192.8,
    196.6, 199.5, 203.5, 206.5, 210.7, 218.1, 225.7, 229.1, 233.6, 241.8, 250.3, 254.1].map((t) => t.toFixed(1))
  const DTCS = Array.from({ length: 512 }, (_, i) => i.toString(8).padStart(3, '0')).filter((c) => /^[0-7]{3}$/.test(c))
  type Col = { key: string; title: string; w: number; opts?: string[]; show?: (v: string) => string; hint?: string }
  const COLS: Col[] = [
    { key: 'Frequency', title: 'Frequency', w: 7.5, show: (v) => (v ? (+v).toFixed(6) : '') },
    { key: 'Name', title: 'Name', w: 7 },
    { key: 'Tone', title: 'Tone Mode', w: 6, opts: ['', 'Tone', 'TSQL', 'DTCS', 'DTCS-R', 'TSQL-R', 'Cross'] },
    { key: 'rToneFreq', title: 'Tone', w: 4.5, opts: TONES },
    { key: 'cToneFreq', title: 'ToneSql', w: 4.5, opts: TONES },
    { key: 'DtcsCode', title: 'DTCS Code', w: 4.5, opts: DTCS },
    { key: 'RxDtcsCode', title: 'DTCS Rx Code', w: 5, opts: DTCS },
    { key: 'DtcsPolarity', title: 'DTCS Pol', w: 4, opts: ['NN', 'NR', 'RN', 'RR'] },
    { key: 'CrossMode', title: 'Cross Mode', w: 6.5, opts: ['Tone->Tone', 'DTCS->', '->DTCS', 'Tone->DTCS', 'DTCS->Tone', '->Tone', 'DTCS->DTCS', 'Tone->'] },
    { key: 'Duplex', title: 'Duplex', w: 4, opts: ['', '+', '-', 'split', 'off'] },
    { key: 'Offset', title: 'Offset', w: 6, show: (v) => (v ? (+v).toFixed(6) : '') },
    { key: 'Mode', title: 'Mode', w: 4, opts: ['FM', 'NFM', 'AM', 'NAM', 'WFM', 'USB', 'LSB', 'CW', 'DV', 'DIG', 'DMR'] },
    { key: 'TStep', title: 'Tune Step', w: 4.5, opts: ['2.50', '5.00', '6.25', '10.00', '12.50', '15.00', '20.00', '25.00', '30.00', '50.00', '100.00'] },
    { key: 'Skip', title: 'Skip', w: 3, opts: ['', 'S', 'P'] },
    { key: 'Power', title: 'Power', w: 4, hint: 'empty = the radio\'s highest; or like 5W, 1W' },
    { key: 'Comment', title: 'Comment', w: 10 },
  ]
  const DEFAULTS: Record<string, string> = { Name: '', Frequency: '', Duplex: '', Offset: '0.000000', Tone: '', rToneFreq: '88.5', cToneFreq: '88.5', DtcsCode: '023',
    DtcsPolarity: 'NN', RxDtcsCode: '023', CrossMode: 'Tone->Tone', Mode: 'FM', TStep: '5.00', Skip: '', Power: '', Comment: '' }
  const FIELDS = ['Location', ...COLS.map((c) => c.key)]

  // ---- what MeshFu lends: its own routes and a few page helpers
  const api = (p: string, m = 'GET', b?: any) => meshfu.api(p, m, b)
  const me = meshfu.me()
  const admin = me.role === 'admin', staff = me.role === 'admin' || me.role === 'operator'
  let status = $state('Ready'), busyMsg = $state(''), progress = $state<number | null>(null)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { status = e?.message || String(e); meshfu.say(status); return null } }
  const stamp = (t: number) => meshfu.format.date(t) + ' ' + meshfu.format.time(t)

  // ---- server state
  let v: any = $state(null), models: any[] = $state([]), ports: any[] = $state([]), lib: any[] = $state([])
  async function load() { v = (await attempt(() => api('/api/handhelds'))) || v }

  // ---- tabs: each an open list, with its own undo history
  type Tab = { id: string; name: string; owner: string; rows: Record<number, any>; dirty: boolean; undo: string[]; redo: string[] }
  let tabs: Tab[] = $state([]), at = $state(0)
  const tab = $derived(tabs[at] as Tab | undefined)
  const canEdit = $derived(!!tab && (staff || tab.owner === me.name || !tab.id))
  function rowsOf(list: any[]) { const out: Record<number, any> = {}; for (const r of list || []) out[+r.Location] = { ...DEFAULTS, ...r }; return out }
  function openTab(d: any) {
    const i = tabs.findIndex((t) => t.id && t.id === d.id)
    const t: Tab = { id: d.id, name: d.name, owner: d.owner || me.name, rows: rowsOf(d.rows), dirty: false, undo: [], redo: [] }
    if (i >= 0) { tabs[i] = t; at = i } else { tabs = [...tabs, t]; at = tabs.length - 1 }
    sel = new Set(); cur = { row: 0, col: 0 }
  }
  async function openList(id: string) { const d = await attempt(() => api('/api/handhelds/lists/' + id)); if (d) openTab(d) }
  function closeTab(i = at) {
    if (tabs[i]?.dirty && !confirm(`Close "${tabs[i].name}" without saving the changes?`)) return
    tabs = tabs.filter((_, j) => j !== i); at = Math.max(0, Math.min(at, tabs.length - 1))
  }
  function remember() { if (!tab) return; tab.undo = [...tab.undo.slice(-49), JSON.stringify(tab.rows)]; tab.redo = []; tab.dirty = true }
  function undo() { if (!tab?.undo.length) return; tab.redo = [...tab.redo, JSON.stringify(tab.rows)]; tab.rows = JSON.parse(tab.undo.pop()!); tab.undo = [...tab.undo]; tab.dirty = true }
  function redo() { if (!tab?.redo.length) return; tab.undo = [...tab.undo, JSON.stringify(tab.rows)]; tab.rows = JSON.parse(tab.redo.pop()!); tab.redo = [...tab.redo]; tab.dirty = true }

  // ---- the grid: every memory slot from 0 to a little past the last used one (as CHIRP shows the radio's memories)
  let showEmpty = $state(localStorage.getItem('meshfu-hh-empty') !== '0'), big = $state(localStorage.getItem('meshfu-hh-big') === '1')
  let hidden = $state<string[]>(JSON.parse(localStorage.getItem('meshfu-hh-cols') || '["RxDtcsCode","CrossMode","TStep"]'))
  $effect(() => { localStorage.setItem('meshfu-hh-empty', showEmpty ? '1' : '0'); localStorage.setItem('meshfu-hh-big', big ? '1' : '0'); localStorage.setItem('meshfu-hh-cols', JSON.stringify(hidden)) })
  const cols = $derived(COLS.filter((c) => !hidden.includes(c.key)))
  // the grid sorts by any column, either way; its own order is the memory slots (Location), as CHIRP shows them.
  // Memories are edited and moved only in that order: elsewhere a row would jump away under the cursor.
  const NUMERIC = ['Frequency', 'Offset', 'rToneFreq', 'cToneFreq', 'TStep']
  const memSort = sorter<number>('handhelds-memories', {
    loc: { label: 'Location', get: (loc) => loc, kind: 'order' },
    ...Object.fromEntries(COLS.map((c) => [c.key, NUMERIC.includes(c.key)
      ? { label: c.title, get: (loc: number) => { const x = tab?.rows[loc]?.[c.key]; return x === undefined || x === '' ? null : +x }, kind: 'number' as const }
      : { label: c.title, get: (loc: number) => cell(loc, c) }])),
  }, 'loc')
  const inSlots = $derived(memSort.natural())
  const SLOTS_ONLY = 'Sort by Location to edit or move memories.'
  const slots = $derived.by(() => {
    if (!tab) return [] as number[]
    const used = Object.keys(tab.rows).map(Number).sort((a, b) => a - b)
    if (!showEmpty) return memSort.sort(used)
    const last = used.length ? used[used.length - 1] : 0
    return memSort.sort(Array.from({ length: Math.max(last + 25, 128) }, (_, i) => i))
  })
  let cur = $state({ row: 0, col: 0 }), sel = $state(new Set<number>()), anchor = 0
  let editing = $state<{ row: number; col: number; value: string } | null>(null)
  let gridEl = $state<HTMLDivElement>()
  const selected = $derived(sel.size ? [...sel].sort((a, b) => a - b) : slots.length ? [slots[cur.row]] : [])

  function pick(row: number, e?: MouseEvent | KeyboardEvent) {
    if (e?.shiftKey) { const a = Math.min(anchor, row), b = Math.max(anchor, row); sel = new Set(slots.slice(a, b + 1)) }
    else if (e && (e.ctrlKey || e.metaKey)) { const s = new Set(sel); const loc = slots[row]; s.has(loc) ? s.delete(loc) : s.add(loc); sel = s; anchor = row }
    else { sel = new Set([slots[row]]); anchor = row }
    cur.row = row
  }
  function focusCell() { tick().then(() => { if (editing) return; gridEl?.querySelector<HTMLElement>(`[data-r="${cur.row}"][data-c="${cur.col}"]`)?.scrollIntoView({ block: 'nearest', inline: 'nearest' }); gridEl?.focus({ preventScroll: true }) }) }

  function startEdit(first?: string) {
    if (!tab || !canEdit || !inSlots) return
    const loc = slots[cur.row], c = cols[cur.col], r = tab.rows[loc]
    const value = first !== undefined ? first : r ? String(r[c.key] ?? '') : ''
    // drawn at once and focused at once, so the keys typed right after the first one land in the cell, not on the grid
    flushSync(() => { editing = { row: cur.row, col: cur.col, value } })
    const el = gridEl?.querySelector<HTMLInputElement | HTMLSelectElement>('.ed')
    el?.focus()
    if (el instanceof HTMLInputElement) { if (first === undefined) el.select(); else el.setSelectionRange(el.value.length, el.value.length) }
  }
  function commit(move: 'down' | 'right' | 'none' = 'none') {
    if (!editing || !tab) return
    const loc = slots[editing.row], c = cols[editing.col]
    const old = tab.rows[loc]
    let val = editing.value.trim()
    if (c.key === 'Frequency' && val && !/^\d+(\.\d+)?$/.test(val)) { status = 'A frequency is in MHz, like 146.520.'; editing = null; focusCell(); return }
    if (c.key === 'Offset' && val && !/^\d+(\.\d+)?$/.test(val)) { status = 'An offset is in MHz, like 0.600.'; editing = null; focusCell(); return }
    if ((old ? String(old[c.key] ?? '') : '') !== val) {
      remember()
      if (!old) {
        if (c.key !== 'Frequency' || !val) { status = 'Type a frequency first: an empty memory starts with its frequency.'; editing = null; focusCell(); return }
        tab.rows[loc] = { ...DEFAULTS, Location: String(loc), Frequency: val }
      } else tab.rows[loc] = { ...old, [c.key]: val }
      status = `Memory ${loc} changed.`
    }
    editing = null
    if (move === 'down') cur.row = Math.min(slots.length - 1, cur.row + 1)
    if (move === 'right') cur.col = Math.min(cols.length - 1, cur.col + 1)
    sel = new Set([slots[cur.row]]); anchor = cur.row
    focusCell()
  }

  // ---- edit menu: copy, cut, paste, delete, insert, move
  let clip: any[] = []
  const CSV_HEAD = ['Location', 'Name', 'Frequency', 'Duplex', 'Offset', 'Tone', 'rToneFreq', 'cToneFreq', 'DtcsCode', 'DtcsPolarity', 'RxDtcsCode', 'CrossMode', 'Mode', 'TStep', 'Skip', 'Power', 'Comment']
  const toCsv = (rows: any[]) => [CSV_HEAD.join(','), ...rows.map((r) => CSV_HEAD.map((k) => { const x = String(r[k] ?? ''); return /[",\n]/.test(x) ? '"' + x.replace(/"/g, '""') + '"' : x }).join(','))].join('\n') + '\n'
  function copy() {
    if (!tab) return
    clip = selected.map((loc) => tab!.rows[loc]).filter(Boolean).map((r) => ({ ...r }))
    navigator.clipboard?.writeText(toCsv(clip)).catch(() => {})                         // CHIRP's CSV, for pasting elsewhere
    status = !clip.length ? 'Nothing to copy: the selected memories are empty.' : clip.length === 1 ? 'Copied 1 memory.' : `Copied ${clip.length} memories.`
  }
  function clear(locs: number[], cut = false) {
    if (!tab || !canEdit || !inSlots) return
    remember(); for (const l of locs) delete tab.rows[l]; tab.rows = { ...tab.rows }
    const n = locs.length
    status = cut ? (n === 1 ? 'Cut 1 memory.' : `Cut ${n} memories.`) : n === 1 ? 'Deleted 1 memory.' : `Deleted ${n} memories.`
  }
  function cut() { if (!inSlots) return; copy(); if (clip.length) clear(selected, true) }
  async function paste() {
    if (!tab || !canEdit || !inSlots) return
    let rows = clip
    try {                                                                                  // CHIRP CSV text on the clipboard works too
      const text = await navigator.clipboard?.readText?.()
      if (text && /^Location,/m.test(text)) rows = parseCsv(text)
    } catch { /* the browser keeps the clipboard to itself: the copy made here is used */ }
    if (!rows.length) { status = 'Nothing to paste.'; return }
    const start = slots[cur.row]
    const targets = rows.map((_, i) => start + i)
    if (targets.some((l) => tab!.rows[l]) && !confirm(rows.length === 1 ? `Paste 1 memory from ${start} on, over memories that are not empty?` : `Paste ${rows.length} memories from ${start} on, over memories that are not empty?`)) return
    remember()
    rows.forEach((r, i) => { tab!.rows[start + i] = { ...DEFAULTS, ...r, Location: String(start + i) } })
    tab.rows = { ...tab.rows }; sel = new Set(targets); status = rows.length === 1 ? `Pasted 1 memory at ${start}.` : `Pasted ${rows.length} memories at ${start}.`
  }
  function parseCsv(text: string) {
    const lines = text.replace(/\r/g, '').split('\n').filter((l) => l.trim())
    const split = (l: string) => { const out: string[] = []; let q = false, x = ''; for (const ch of l) { if (ch === '"') q = !q; else if (ch === ',' && !q) { out.push(x); x = '' } else x += ch } out.push(x); return out }
    const head = split(lines[0])
    return lines.slice(1).map((l) => Object.fromEntries(split(l).map((x, i) => [head[i], x]))).filter((r: any) => r.Frequency && +r.Frequency > 0)
  }
  // insert above and delete with shifting move the memories after it, as CHIRP's "Insert row above" and "Delete (and shift up)"
  function shift(from: number, by: number) {
    if (!tab) return
    const out: Record<number, any> = {}
    for (const [k, r] of Object.entries(tab.rows)) { const n = +k; const to = n >= from ? n + by : n; if (to >= 0) out[to] = { ...r, Location: String(to) } }
    tab.rows = out
  }
  function insertAbove() { if (!tab || !canEdit || !inSlots) return; remember(); shift(slots[cur.row], 1); status = `A free memory at ${slots[cur.row]}; the ones after it moved down.` }
  function deleteShift() {
    if (!tab || !canEdit || !inSlots) return
    remember()
    const locs = [...selected].sort((a, b) => b - a)
    for (const l of locs) { delete tab.rows[l]; shift(l + 1, -1) }
    sel = new Set(); status = `Deleted ${locs.length}; the memories after moved up.`
  }
  function move(by: number) {
    if (!tab || !canEdit || !inSlots) return
    const locs = [...selected].sort((a, b) => (by < 0 ? a - b : b - a))
    if (locs.some((l) => l + by < 0)) return
    remember()
    for (const l of locs) { const a = tab.rows[l], b = tab.rows[l + by]; if (a) tab.rows[l + by] = { ...a, Location: String(l + by) }; else delete tab.rows[l + by]; if (b) tab.rows[l] = { ...b, Location: String(l) }; else delete tab.rows[l] }
    tab.rows = { ...tab.rows }; sel = new Set(locs.map((l) => l + by)); cur.row = Math.max(0, Math.min(slots.length - 1, cur.row + by))
  }

  // ---- keys, as in CHIRP and spreadsheets
  function onKey(e: KeyboardEvent) {
    if (!tab) return
    if (editing) return
    const mod = e.ctrlKey || e.metaKey
    const k = e.key
    if (mod && k.toLowerCase() === 'c') { e.preventDefault(); copy() }
    else if (mod && k.toLowerCase() === 'x') { e.preventDefault(); cut() }
    else if (mod && k.toLowerCase() === 'v') { e.preventDefault(); paste() }
    else if (mod && k.toLowerCase() === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo() }
    else if (mod && k.toLowerCase() === 'y') { e.preventDefault(); redo() }
    else if (mod && k.toLowerCase() === 'a') { e.preventDefault(); sel = new Set(slots.filter((l) => tab!.rows[l])) }
    else if (mod && k === 'ArrowUp') { e.preventDefault(); move(-1) }
    else if (mod && k === 'ArrowDown') { e.preventDefault(); move(1) }
    else if (k === 'ArrowDown' || k === 'ArrowUp') { e.preventDefault(); const r = Math.max(0, Math.min(slots.length - 1, cur.row + (k === 'ArrowDown' ? 1 : -1))); pick(r, e); focusCell() }
    else if (k === 'PageDown' || k === 'PageUp') { e.preventDefault(); const r = Math.max(0, Math.min(slots.length - 1, cur.row + (k === 'PageDown' ? 20 : -20))); pick(r, e); focusCell() }
    else if (k === 'ArrowRight' || (k === 'Tab' && !e.shiftKey)) { e.preventDefault(); cur.col = Math.min(cols.length - 1, cur.col + 1); focusCell() }
    else if (k === 'ArrowLeft' || (k === 'Tab' && e.shiftKey)) { e.preventDefault(); cur.col = Math.max(0, cur.col - 1); focusCell() }
    else if (k === 'Home') { e.preventDefault(); cur.col = 0; focusCell() }
    else if (k === 'End') { e.preventDefault(); cur.col = cols.length - 1; focusCell() }
    else if (k === 'Enter' || k === 'F2') { e.preventDefault(); startEdit() }
    else if (k === 'Delete') { e.preventDefault(); e.shiftKey ? deleteShift() : clear(selected) }
    else if (k === 'Insert') { e.preventDefault(); insertAbove() }
    else if (k.length === 1 && !mod && !cols[cur.col].opts) { e.preventDefault(); startEdit(k) }
  }
  function onEditKey(e: KeyboardEvent) {
    e.stopPropagation()                                   // the grid must not act on the same key a second time
    if (e.key === 'Enter') { e.preventDefault(); commit('down') }
    else if (e.key === 'Tab') { e.preventDefault(); commit('right') }
    else if (e.key === 'Escape') { e.preventDefault(); editing = null; focusCell() }
  }
  function onGlobalKey(e: KeyboardEvent) {
    const mod = e.ctrlKey || e.metaKey
    if (mod && e.key.toLowerCase() === 's') { e.preventDefault(); save() }
    else if (mod && e.key.toLowerCase() === 'o') { e.preventDefault(); dialog = 'open' }
    else if (mod && e.key.toLowerCase() === 'n') { e.preventDefault(); newList() }
    else if (e.altKey && e.key.toLowerCase() === 'd') { e.preventDefault(); openClone('download') }
    else if (e.altKey && e.key.toLowerCase() === 'u') { e.preventDefault(); openClone('upload') }
    else if (e.key === 'Escape') { menu = ''; ctxMenu = null }
  }
  onMount(() => { load(); window.addEventListener('keydown', onGlobalKey); window.addEventListener('click', closeMenus) })
  onDestroy(() => { window.removeEventListener('keydown', onGlobalKey); window.removeEventListener('click', closeMenus); clearTimeout(pollTimer) })

  // ---- menus
  let menu = $state(''), ctxMenu = $state<{ x: number; y: number } | null>(null)
  function closeMenus(e: MouseEvent) { if (!(e.target as HTMLElement)?.closest?.('.menubar, .ctx')) { menu = ''; ctxMenu = null } }
  const run = (fn: () => void) => () => { menu = ''; ctxMenu = null; fn() }

  // ---- file
  let dialog = $state<'' | 'open' | 'saveas' | 'stock' | 'clone' | 'restore' | 'props' | 'copies' | 'drivers' | 'find'>('')
  let saveName = $state(''), findText = $state('')
  function newList() { tabs = [...tabs, { id: '', name: 'Untitled', owner: me.name, rows: {}, dirty: false, undo: [], redo: [] }]; at = tabs.length - 1; sel = new Set(); cur = { row: 0, col: 0 }; status = 'A new, empty list.' }
  async function save(asName?: string) {
    if (!tab) return
    if (!tab.id && !asName) { saveName = tab.name === 'Untitled' ? '' : tab.name; dialog = 'saveas'; return }
    const rows = Object.values(tab.rows).filter((r: any) => r.Frequency)
    const name = asName || tab.name
    const out: any = await attempt(() => (tab!.id && !asName ? api('/api/handhelds/lists/' + tab!.id, 'PUT', { name, rows }) : api('/api/handhelds/lists', 'POST', { name, rows })))
    if (out) { tab.id = out.id; tab.name = out.name; tab.rows = rowsOf(out.rows); tab.dirty = false; status = `Saved "${out.name}" (${out.rows.length} memories).`; load() }
  }
  let fileInput = $state<HTMLInputElement>()
  async function openFile(e: Event) {
    const f = (e.currentTarget as HTMLInputElement).files?.[0]; (e.currentTarget as HTMLInputElement).value = ''
    if (!f) return
    dialog = ''
    if (/\.img$/i.test(f.name)) {                                // a radio image, as CHIRP saves it: the model is read from the file
      const buf = new Uint8Array(await f.arrayBuffer()); let bin = ''
      for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000))
      const job = await attempt(() => api('/api/handhelds/open-image', 'POST', { name: f.name.replace(/\.img$/i, ''), data: btoa(bin) }))
      if (job) follow('Opening the image')
    } else {
      const out: any = await attempt(async () => api('/api/handhelds/lists', 'POST', { name: f.name.replace(/\.csv$/i, ''), csv: await f.text() }))
      if (out) { openTab(out); load(); status = `Opened "${out.name}": ${out.channels} memories.` }
    }
  }
  function exportCsv() { if (tab?.id) { const a = document.createElement('a'); a.href = `/api/handhelds/lists/${tab.id}.csv`; a.download = ''; a.click() } else status = 'Save the list first.' }
  async function deleteList() {
    if (!tab?.id || !confirm(`Delete the list "${tab.name}" from the server? Its last saved versions stay in the data folder.`)) return
    if (await attempt(() => api('/api/handhelds/lists/' + tab!.id, 'DELETE'))) { tabs = tabs.filter((t) => t !== tab); at = Math.max(0, at - 1); load() }
  }
  // stock configurations: the channel library (NOAA, FRS, GMRS, MURS, ...), added from the current memory on
  let stock = $state(''), stockPick = $state(new Set<number>())
  async function openStock() { if (!lib.length) { const out: any = await attempt(() => api('/api/handhelds/library')); if (out) lib = out.blocks } if (!stock && lib.length) pickStock(lib[0].id); dialog = 'stock' }
  const stockBlock = $derived(lib.find((b) => b.id === stock))
  function pickStock(id: string) { stock = id; const b = lib.find((x) => x.id === id); stockPick = new Set(b ? b.rows.map((_: any, i: number) => i) : []) }
  function addStock() {
    if (!tab || !stockBlock || !inSlots) return
    const add = stockBlock.rows.filter((_: any, i: number) => stockPick.has(i))
    let at0 = slots[cur.row]
    if (add.some((_: any, i: number) => tab!.rows[at0 + i]) && !confirm(`Put ${add.length} memories from ${at0} on, over memories that are not empty?`)) return
    remember()
    add.forEach((r: any, i: number) => { tab!.rows[at0 + i] = { ...DEFAULTS, ...r, Location: String(at0 + i) } })
    tab.rows = { ...tab.rows }; sel = new Set(add.map((_: any, i: number) => at0 + i)); dialog = ''; status = `Added ${add.length} memories from "${stockBlock.name}" at ${at0}.`
  }
  async function shareStock() {
    if (!tab?.id || tab.dirty) { status = 'Save the list first.'; return }
    const name = prompt('Name of the stock configuration (for example a county plan):', tab.name); if (!name) return
    const note = prompt('A note for users (where the frequencies come from, whether they may transmit):', '') ?? ''
    const out: any = await attempt(() => api('/api/handhelds/library', 'POST', { list: tab!.id, name, note })); if (out) { lib = out.blocks; status = 'Offered to everyone on this server as a stock configuration.' }
  }

  // ---- radio: download and upload, as CHIRP's clone dialog (port, vendor, model)
  let cloneKind = $state<'download' | 'upload'>('download'), vendor = $state(localStorage.getItem('meshfu-hh-vendor') || ''), model = $state(localStorage.getItem('meshfu-hh-model') || ''), port = $state('')
  const vendors = $derived([...new Set(models.map((m) => m.vendor))].sort())
  const vmodels = $derived(models.filter((m) => m.vendor === vendor))
  $effect(() => { localStorage.setItem('meshfu-hh-vendor', vendor); localStorage.setItem('meshfu-hh-model', model) })
  async function radioParts() {
    if (!models.length) { const m: any = await attempt(() => api('/api/handhelds/models')); if (m) models = m.models }
    ports = (await meshfu.get('ports').catch(() => [])) || []
    if (!port && ports.length) port = ports[0].device
  }
  async function openClone(kind: 'download' | 'upload') {
    if (!admin) { status = 'Reading and writing radios is for administrators.'; return }
    if (!v?.available) { status = 'CHIRP is not installed on this server, so radios cannot be read or written here.'; return }
    if (kind === 'upload' && (!tab?.id || tab.dirty)) { status = 'Save the list before writing it to a radio.'; return }
    cloneKind = kind; await radioParts(); dialog = 'clone'
  }
  async function clone() {
    dialog = ''
    if (cloneKind === 'download') {
      if (await attempt(() => api('/api/handhelds/read', 'POST', { model, port, name: '' }))) follow('Reading the radio')
    } else {
      if (!confirm(`Write "${tab!.name}" (${Object.keys(tab!.rows).length} memories) to the radio?\n\nThe radio is read first and that copy is kept, so it can be put back. Memories the list does not have are emptied on the radio.`)) return
      if (await attempt(() => api('/api/handhelds/write', 'POST', { list: tab!.id, model, port }))) follow('Writing to the radio')
    }
  }
  // the job: a progress bar in the status bar, as CHIRP's clone progress
  let pollTimer: ReturnType<typeof setTimeout>, lastJob: any = $state(null)
  function follow(what: string) { busyMsg = what; progress = 0; poll() }
  async function poll() {
    const j: any = await api('/api/handhelds/job').catch(() => null)
    if (j?.state === 'running') { progress = j.progress; status = `${busyMsg}: ${j.msg || ''}`; pollTimer = setTimeout(poll, 600); return }
    progress = null; lastJob = j; load()
    if (j?.state === 'failed') { status = `${busyMsg} did not finish: ${j.error}`; meshfu.say(status); return }
    if (j?.state !== 'done') return
    if (j.kind === 'read' && j.result?.list) { await openList(j.result.list); status = j.result.model ? `${busyMsg}: ${j.result.channels} memories (${j.result.model.replace(/_/g, ' ')}).` : `${busyMsg}: ${j.result.channels} memories.` }
    else if (j.kind === 'write' && j.result?.file) { const a = document.createElement('a'); a.href = '/api/handhelds/images/' + j.result.file; a.download = (tab?.name || 'radio') + '.img'; a.click(); status = 'Radio image saved.' }
    else if (j.kind === 'write') status = j.result.problems?.length ? `Wrote ${j.result.written} memories; ${j.result.problems.length} not taken by this radio (see Radio, Last write).` : `Wrote ${j.result.written} memories.`
    else if (j.kind === 'drivers') { models = []; status = j.result.updated ? `Radio drivers updated: CHIRP of ${j.result.date}.` : 'The radio drivers are already the newest published.' }
    else status = `${busyMsg}: done.`
  }
  // Write back asks for the port every time, with nothing chosen: a whole radio image must never go to a port the
  // person did not pick here (another USB device, a LoRa stick or a GPS, may be the first or last one used)
  let back: any = $state(null), backPort = $state('')
  async function restore(b: any) { await radioParts(); back = b; backPort = ''; dialog = 'restore' }
  async function doRestore() {
    const b = back, p = backPort
    if (!b || !p) return
    if (!confirm(`Write the saved copy from ${stamp(b.t)} back into the ${b.model.replace(/_/g, ' ')} on ${p}? Everything on the radio is replaced by it.`)) return
    if (await attempt(() => api('/api/handhelds/restore', 'POST', { backup: b.file, port: p }))) { dialog = ''; back = null; follow('Writing the saved copy back') }
  }
  async function saveImage(b: any) {
    if (!tab?.id || tab.dirty) { status = 'Save the list first.'; return }
    if (await attempt(() => api('/api/handhelds/save-image', 'POST', { list: tab!.id, backup: b.file }))) { dialog = ''; follow('Building the radio image') }
  }
  let check: any = $state(null)
  async function checkDrivers() { check = await attempt(() => api('/api/handhelds/drivers/check', 'POST')) }
  async function updateDrivers() { if (await attempt(() => api('/api/handhelds/drivers/update', 'POST'))) { dialog = ''; follow('Updating the radio drivers') } }
  async function undoDrivers() { if (confirm('Go back to the radio drivers used before the last update?') && await attempt(() => api('/api/handhelds/drivers/undo', 'POST'))) { models = []; load(); status = 'Back to the earlier radio drivers.' } }

  // ---- properties: every field of one memory, in a dialog (CHIRP's memory editor)
  let props = $state<any>(null), propsLoc = 0
  function openProps() { if (!tab) return; propsLoc = slots[cur.row]; props = { ...DEFAULTS, Location: String(propsLoc), ...(tab.rows[propsLoc] || {}) }; dialog = 'props' }
  function saveProps() {
    if (!tab || !canEdit || !inSlots) return
    if (!props.Frequency || !/^\d+(\.\d+)?$/.test(props.Frequency)) { status = 'A frequency is in MHz, like 146.520.'; return }
    remember(); tab.rows[propsLoc] = { ...props, Location: String(propsLoc) }; tab.rows = { ...tab.rows }; dialog = ''
  }
  function find() {
    if (!tab || !findText.trim()) return
    const q = findText.trim().toLowerCase()
    const start = cur.row + 1
    for (let i = 0; i < slots.length; i++) {
      const r = tab.rows[slots[(start + i) % slots.length]]
      if (r && (r.Name.toLowerCase().includes(q) || r.Frequency.startsWith(q) || (r.Comment || '').toLowerCase().includes(q))) { pick((start + i) % slots.length); focusCell(); status = `Found at memory ${slots[cur.row]}.`; return }
    }
    status = `"${findText}" is not in this list.`
  }
  const cell = (loc: number, c: Col) => { const r = tab?.rows[loc]; if (!r) return ''; const x = String(r[c.key] ?? ''); return c.show ? c.show(x) : c.key === 'Power' && !x ? 'Highest' : x }
  // the lists on this server (the start screen and the Open dialog: one list, one sort) and the saved copies of radios
  const listSort = sorter<any>('handhelds-lists', {
    order: { label: 'List order', get: (l) => (v?.lists || []).indexOf(l), kind: 'order' },
    name: { label: 'Name', get: (l) => l.name },
    channels: { label: 'Memories', get: (l) => l.channels, kind: 'number' },
    owner: { label: 'Owner', get: (l) => l.owner },
    updated: { label: 'Updated', get: (l) => l.updated, kind: 'time' },
  }, 'order')
  const copySort = sorter<any>('handhelds-copies', {
    model: { label: 'Model', get: (b) => b.model.replace(/_/g, ' ') },
    t: { label: 'Time', get: (b) => b.t, kind: 'time' },
    what: { label: 'What', get: (b) => b.what },
  }, 't')
  const driversText = (d: any) => (d.models
    ? (d.source === 'pack' ? `CHIRP of ${d.date || '?'}, ${d.models} models (updated here).` : `CHIRP of ${d.date || '?'}, ${d.models} models (built in).`)
    : (d.source === 'pack' ? `CHIRP of ${d.date || '?'} (updated here).` : `CHIRP of ${d.date || '?'} (built in).`))
  const isOff = (loc: number, c: Col) => { const r = tab?.rows[loc]; if (!r) return false
    return (c.key === 'rToneFreq' && !['Tone', 'Cross'].includes(r.Tone)) || (c.key === 'cToneFreq' && !['TSQL', 'TSQL-R', 'Cross'].includes(r.Tone)) ||
      (['DtcsCode', 'DtcsPolarity'].includes(c.key) && !['DTCS', 'DTCS-R', 'Cross'].includes(r.Tone)) || (c.key === 'Offset' && (!r.Duplex || r.Duplex === 'off')) }
</script>

<div class="chirp" class:big data-own-menu>
  <!-- menu bar -->
  <div class="menubar" role="menubar">
    {#each [['file', 'File'], ['edit', 'Edit'], ['view', 'View'], ['radio', 'Radio']] as [id, title]}
      <div class="mb">
        <button class:on={menu === id} onclick={() => (menu = menu === id ? '' : id)} onmouseenter={() => { if (menu) menu = id }}>{title}</button>
        {#if menu === id}
          <div class="dd" role="menu">
            {#if id === 'file'}
              <button onclick={run(newList)}>New <kbd>Ctrl+N</kbd></button>
              <button onclick={run(() => (dialog = 'open'))}>Open… <kbd>Ctrl+O</kbd></button>
              <button onclick={run(openStock)} disabled={!tab || !canEdit || !inSlots}>Import from stock config…</button>
              <hr />
              <button onclick={run(() => save())} disabled={!tab || !canEdit}>Save <kbd>Ctrl+S</kbd></button>
              <button onclick={run(() => { saveName = tab?.name || ''; dialog = 'saveas' })} disabled={!tab}>Save As…</button>
              <button onclick={run(exportCsv)} disabled={!tab?.id}>Export to CSV…</button>
              <button onclick={run(() => (dialog = 'copies'))} disabled={!tab?.id || !admin}>Save as radio image (.img)…</button>
              <hr />
              {#if staff}<button onclick={run(shareStock)} disabled={!tab?.id}>Offer as a stock config…</button>{/if}
              <button onclick={run(deleteList)} disabled={!tab?.id || !canEdit}>Delete from the server…</button>
              <button onclick={run(() => closeTab())} disabled={!tab}>Close</button>
            {:else if id === 'edit'}
              <button onclick={run(undo)} disabled={!tab?.undo.length}>Undo <kbd>Ctrl+Z</kbd></button>
              <button onclick={run(redo)} disabled={!tab?.redo.length}>Redo <kbd>Ctrl+Y</kbd></button>
              <hr />
              <button onclick={run(cut)} disabled={!canEdit || !inSlots}>Cut <kbd>Ctrl+X</kbd></button>
              <button onclick={run(copy)} disabled={!tab}>Copy <kbd>Ctrl+C</kbd></button>
              <button onclick={run(paste)} disabled={!canEdit || !inSlots}>Paste <kbd>Ctrl+V</kbd></button>
              <button onclick={run(() => clear(selected))} disabled={!canEdit || !inSlots}>Delete <kbd>Del</kbd></button>
              <button onclick={run(deleteShift)} disabled={!canEdit || !inSlots}>Delete (and shift up) <kbd>Shift+Del</kbd></button>
              <button onclick={run(insertAbove)} disabled={!canEdit || !inSlots}>Insert row above <kbd>Ins</kbd></button>
              <button onclick={run(() => move(-1))} disabled={!canEdit || !inSlots}>Move up <kbd>Ctrl+↑</kbd></button>
              <button onclick={run(() => move(1))} disabled={!canEdit || !inSlots}>Move down <kbd>Ctrl+↓</kbd></button>
              <hr />
              <button onclick={run(() => { if (tab) sel = new Set(slots.filter((l) => tab!.rows[l])) })} disabled={!tab}>Select all <kbd>Ctrl+A</kbd></button>
              <button onclick={run(() => (dialog = 'find'))} disabled={!tab}>Find…</button>
              <button onclick={run(openProps)} disabled={!tab}>Properties…</button>
            {:else if id === 'view'}
              <label><input type="checkbox" bind:checked={showEmpty} /> Show empty memories</label>
              <label><input type="checkbox" bind:checked={big} /> Larger text</label>
              <hr /><div class="sub">Columns</div>
              {#each COLS as c}<label><input type="checkbox" checked={!hidden.includes(c.key)} onchange={(e) => (hidden = e.currentTarget.checked ? hidden.filter((x) => x !== c.key) : [...hidden, c.key])} /> {c.title}</label>{/each}
            {:else}
              <button onclick={run(() => openClone('download'))}>Read from radio… <kbd>Alt+D</kbd></button>
              <button onclick={run(() => openClone('upload'))} disabled={!tab}>Write to radio… <kbd>Alt+U</kbd></button>
              <hr />
              <button onclick={run(() => (dialog = 'copies'))} disabled={!admin}>Saved copies of radios…</button>
              <button onclick={run(() => (dialog = 'drivers'))} disabled={!admin}>Radio drivers…</button>
              {#if lastJob?.kind === 'write' && lastJob.result?.problems?.length}<button onclick={run(() => alert(lastJob.result.problems.map((p: any) => `Memory ${p.channel} ${p.name}: ${p.problem}`).join('\n')))}>Last write: not taken…</button>{/if}
            {/if}
          </div>
        {/if}
      </div>
    {/each}
    <span class="grow"></span>
    <span class="hint">{v ? (v.available ? 'CHIRP drivers ready' : 'CHIRP not installed: lists only') : ''}</span>
  </div>

  <!-- tabs -->
  <div class="tabs" role="tablist">
    {#each tabs as t, i}
      <div class="tab" class:on={i === at} role="tab" aria-selected={i === at} tabindex="0" onclick={() => (at = i)} onkeydown={(e) => e.key === 'Enter' && (at = i)}>
        <span translate="no">{t.dirty ? '*' : ''}{t.name}</span><button class="x" aria-label="Close" onclick={(e) => { e.stopPropagation(); closeTab(i) }}>×</button>
      </div>
    {/each}
  </div>

  <!-- the memory grid -->
  {#if tab}
    <div class="grid" bind:this={gridEl} tabindex="0" role="grid" aria-label="Memories" onkeydown={onKey}>
      <table>
        <colgroup><col />{#each cols as c (c.key)}<col style="width:{c.w}em" />{/each}</colgroup>
        <thead><tr><SortTh s={memSort} key="loc" label="Loc" title="Location" />{#each cols as c (c.key)}<SortTh s={memSort} key={c.key} />{/each}</tr></thead>
        <tbody>
          {#each slots as loc, r (loc)}
            <tr class:sel={sel.has(loc)} class:empty={!tab.rows[loc]}>
              <th class="loc" onclick={(e) => { pick(r, e); focusCell() }} oncontextmenu={(e) => { e.preventDefault(); e.stopPropagation(); if (!sel.has(loc)) pick(r); ctxMenu = { x: e.clientX, y: e.clientY } }}>{loc}</th>
              {#each cols as c, ci}
                <td data-r={r} data-c={ci} class:cur={cur.row === r && cur.col === ci} class:off={isOff(loc, c)}
                    onclick={(e) => { pick(r, e); cur.col = ci; focusCell() }} ondblclick={() => { cur = { row: r, col: ci }; startEdit() }}
                    oncontextmenu={(e) => { e.preventDefault(); e.stopPropagation(); if (!sel.has(loc)) pick(r); cur.col = ci; ctxMenu = { x: e.clientX, y: e.clientY } }}>
                  {#if editing && editing.row === r && editing.col === ci}
                    {#if c.opts}
                      <select class="ed" bind:value={editing.value} onkeydown={onEditKey} onblur={() => commit()} onchange={() => commit()}>{#each c.opts as o}<option value={o}>{o || '(none)'}</option>{/each}</select>
                    {:else}
                      <input class="ed" bind:value={editing.value} onkeydown={onEditKey} onblur={() => commit()} title={c.hint || ''} />
                    {/if}
                  {:else}<span translate="no">{cell(loc, c)}</span>{/if}
                </td>
              {/each}
            </tr>
          {/each}
        </tbody>
      </table>
    </div>
  {:else}
    <div class="start">
      <h2>Handheld radios</h2>
      <p class="soft">Channel lists for analog handhelds, edited the way CHIRP edits them: they are CHIRP CSV files, so they open in CHIRP and CHIRP's exports open here. Programming a radio transmits nothing; using the channels is the license holder's part.</p>
      <div class="row"><button class="primary" onclick={() => (dialog = 'open')}>Open…</button><button onclick={newList}>New</button>{#if admin}<button onclick={() => openClone('download')}>Read from radio…</button>{/if}</div>
      {#if v?.lists?.length}<div class="row listhead"><h3 class="grow">On this server</h3><SortPick s={listSort} /></div>
        {#each listSort.sort(v.lists) as l (l.id)}<button class="plain item" onclick={() => openList(l.id)}><strong translate="no">{l.name}</strong> <span class="soft small">{`${l.channels === 1 ? '1 memory' : l.channels + ' memories'} · ${l.owner || '?'} · ${stamp(l.updated)}`}</span></button>{/each}{/if}
    </div>
  {/if}

  <!-- status bar -->
  <div class="statusbar"><span class="grow">{status}</span>{#if progress != null}<progress max="100" value={progress}></progress>{/if}
    {#if tab}{#if !inSlots}<span class="soft">{SLOTS_ONLY}</span>{/if}<span>{`${Object.keys(tab.rows).length} memories`}</span>{#if sel.size > 1}<span>{`${sel.size} selected`}</span>{/if}{#if !canEdit}<span>{`read only (${tab.owner}'s list)`}</span>{/if}{/if}</div>

  <!-- right-click menu -->
  {#if ctxMenu}
    <div class="ctx dd" style="left:{ctxMenu.x}px;top:{ctxMenu.y}px" role="menu">
      <button onclick={run(cut)} disabled={!canEdit || !inSlots}>Cut</button><button onclick={run(copy)}>Copy</button><button onclick={run(paste)} disabled={!canEdit || !inSlots}>Paste</button>
      <hr /><button onclick={run(() => clear(selected))} disabled={!canEdit || !inSlots}>Delete</button><button onclick={run(deleteShift)} disabled={!canEdit || !inSlots}>Delete (and shift up)</button>
      <button onclick={run(insertAbove)} disabled={!canEdit || !inSlots}>Insert row above</button><button onclick={run(() => move(-1))} disabled={!canEdit || !inSlots}>Move up</button><button onclick={run(() => move(1))} disabled={!canEdit || !inSlots}>Move down</button>
      {#if !inSlots}<div class="sub">{SLOTS_ONLY}</div>{/if}
      <hr /><button onclick={run(openProps)}>Properties…</button>
    </div>
  {/if}

  <!-- dialogs -->
  {#if dialog}
    <div class="veil" role="presentation" onclick={() => (dialog = '')}></div>
    <div class="dlg" role="dialog" aria-modal="true">
      {#if dialog === 'open'}
        <h3>Open</h3>
        <label class="button">From this computer (CHIRP .img or .csv)…<input type="file" accept=".img,.csv,text/csv" hidden bind:this={fileInput} onchange={openFile} /></label>
        <div class="row"><div class="sub grow">Saved on this server</div>{#if v?.lists?.length}<SortPick s={listSort} />{/if}</div>
        <div class="listbox">{#each listSort.sort(v?.lists || []) as l (l.id)}<button class="plain item" onclick={() => { dialog = ''; openList(l.id) }}><strong translate="no">{l.name}</strong> <span class="soft small">{`${l.channels === 1 ? '1 memory' : l.channels + ' memories'} · ${l.owner || '?'} · ${stamp(l.updated)}`}</span></button>{:else}<p class="soft">None yet.</p>{/each}</div>
        <div class="row end"><button onclick={() => (dialog = '')}>Cancel</button></div>
      {:else if dialog === 'saveas'}
        <h3>Save As</h3>
        <input bind:value={saveName} placeholder="Name of the list" />
        <div class="row end"><button onclick={() => (dialog = '')}>Cancel</button><button class="primary" disabled={!saveName.trim()} onclick={() => { dialog = ''; save(saveName.trim()) }}>Save</button></div>
      {:else if dialog === 'stock'}
        <h3>Import from stock config</h3>
        <select bind:value={stock} onchange={(e) => pickStock(e.currentTarget.value)}>{#each lib as b}<option value={b.id}>{b.custom ? `${b.name} (${b.rows.length}) · added on this server` : `${b.name} (${b.rows.length})`}</option>{/each}</select>
        {#if stockBlock}<p class="small soft">{stockBlock.note}</p>
          <div class="listbox">{#each stockBlock.rows as r, i}<label class="pick small"><input type="checkbox" checked={stockPick.has(i)} onchange={(e) => { const x = new Set(stockPick); e.currentTarget.checked ? x.add(i) : x.delete(i); stockPick = x }} /> <span translate="no">{r.Name}</span> <span class="soft">{r.Duplex === 'off' ? `${(+r.Frequency).toFixed(4)} · receive only` : (+r.Frequency).toFixed(4)}</span></label>{/each}</div>
          <p class="small soft">Added from memory {tab ? slots[cur.row] : 0} on (the selected memory).</p>{/if}
        <div class="row end"><button onclick={() => (dialog = '')}>Cancel</button><button class="primary" disabled={!stockPick.size} onclick={addStock}>Add {stockPick.size}</button></div>
      {:else if dialog === 'clone'}
        <h3>{cloneKind === 'download' ? 'Read from radio' : 'Write to radio'}</h3>
        <label>Port<select bind:value={port}>{#each ports as p}<option value={p.device}>{p.name}</option>{:else}<option value="">No programming cable found</option>{/each}</select></label>
        <label>Vendor<select bind:value={vendor} onchange={() => (model = '')}><option value="">Choose…</option>{#each vendors as x}<option value={x}>{x}</option>{/each}</select></label>
        <label>Model<select bind:value={model}><option value="">Choose…</option>{#each vmodels as m (m.id)}<option value={m.id}>{m.model}{m.variant ? ' ' + m.variant : ''}</option>{/each}</select></label>
        <p class="small soft">{cloneKind === 'upload' ? 'Plug the cable into the server and the radio, turn the radio on and the volume up. The radio is read first and that copy is kept, so it can be put back.' : 'Plug the cable into the server and the radio, turn the radio on and the volume up. Nothing on the radio changes.'}</p>
        <div class="row end"><button onclick={() => (dialog = '')}>Cancel</button><button class="primary" disabled={!model || !port} onclick={clone}>OK</button></div>
      {:else if dialog === 'restore' && back}
        <h3>Write back</h3>
        <p class="small">{`The saved copy from ${stamp(back.t)} of a ${back.model.replace(/_/g, ' ')}.`}</p>
        <label>Port<select bind:value={backPort}><option value="">Choose…</option>{#each ports as p}<option value={p.device}>{p.name}</option>{/each}</select></label>
        {#if !ports.length}<p class="small">No programming cable found.</p>{/if}
        <p class="small soft">Plug the cable into the server and the radio, turn the radio on and the volume up. Everything on the radio is replaced by the saved copy.</p>
        <div class="row end"><button onclick={() => (dialog = 'copies')}>Cancel</button><button class="primary" disabled={!backPort} onclick={doRestore}>Write back</button></div>
      {:else if dialog === 'props' && props}
        <h3>Memory {props.Location}</h3>
        <div class="form">{#each COLS as c}<label>{c.title}{#if c.opts}<select bind:value={props[c.key]} disabled={!canEdit || !inSlots}>{#each c.opts as o}<option value={o}>{o || '(none)'}</option>{/each}</select>{:else}<input bind:value={props[c.key]} disabled={!canEdit || !inSlots} placeholder={c.hint || ''} />{/if}</label>{/each}</div>
        {#if !inSlots}<p class="small soft">{SLOTS_ONLY}</p>{/if}
        <div class="row end"><button onclick={() => (dialog = '')}>Cancel</button><button class="primary" disabled={!canEdit || !inSlots} onclick={saveProps}>OK</button></div>
      {:else if dialog === 'find'}
        <h3>Find</h3>
        <input bind:value={findText} placeholder="A name, frequency or comment" onkeydown={(e) => e.key === 'Enter' && find()} />
        <div class="row end"><button onclick={() => (dialog = '')}>Close</button><button class="primary" onclick={find}>Find next</button></div>
      {:else if dialog === 'copies'}
        <div class="row"><h3 class="grow">Saved copies of radios</h3>{#if v?.backups?.length}<SortPick s={copySort} />{/if}</div>
        <p class="small soft">Taken every time a radio is read, or before it is written. The newest 60 are kept. "Save as image" writes the open list into a copy of that radio's image: a .img file CHIRP opens.</p>
        <div class="listbox">{#each copySort.sort(v?.backups || []) as b (b.file)}
          <div class="row line small"><div class="grow">{b.model.replace(/_/g, ' ')} · {stamp(b.t)}<div class="soft">{b.what}</div></div>
            <a class="button" href={`/api/handhelds/backups/${b.file}`} download>Download</a>
            <button disabled={!tab?.id} onclick={() => saveImage(b)}>Save as image</button>
            <button onclick={() => restore(b)}>Write back</button></div>
        {:else}<p class="soft">No saved copies yet.</p>{/each}</div>
        <div class="row end"><button onclick={() => (dialog = '')}>Close</button></div>
      {:else if dialog === 'drivers'}
        <h3>Radio drivers</h3>
        {#if v?.drivers}<p class="small">{driversText(v.drivers)}</p>{/if}
        <div class="row"><button onclick={checkDrivers}>Check for an update</button>
          {#if check}{#if check.newer}<span class="small">{`CHIRP of ${check.available.date} is available (${check.available.models} models).`}</span><button class="primary" onclick={updateDrivers}>Update</button>{:else}<span class="small soft">These are the newest published drivers.</span>{/if}{/if}</div>
        {#if v?.drivers?.previous}<button onclick={undoDrivers}>{`Undo the update (back to CHIRP of ${v.drivers.previous.date})`}</button>{/if}
        <p class="small soft">New drivers are tested here before they are used, and the ones before are kept so an update can be undone.</p>
        <div class="row end"><button onclick={() => (dialog = '')}>Close</button></div>
      {/if}
    </div>
  {/if}
</div>

<style>
  /* room around the edges, as MeshFu's other panes have (it ran edge to edge); the list still takes the whole width */
  .chirp { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; font-size: 0.85rem; padding: 1em; box-sizing: border-box; }
  .chirp.big { font-size: 1rem; }
  .menubar { display: flex; align-items: center; gap: 0.1em; padding: 0.15em 0.4em; border-bottom: 1px solid var(--line); background: var(--panel); }
  .mb { position: relative; } .mb > button { border: 0; background: none; padding: 0.3em 0.7em; border-radius: 3px; color: var(--ink); }
  .mb > button.on, .mb > button:hover { background: var(--accent); color: #fff; }
  .dd { position: absolute; z-index: 30; top: 100%; left: 0; min-width: 16em; background: var(--panel); border: 1px solid var(--line); box-shadow: 0 4px 14px rgba(0,0,0,0.25); padding: 0.25em 0; display: flex; flex-direction: column; }
  .dd button, .dd label { border: 0; background: none; text-align: left; padding: 0.3em 1em; display: flex; justify-content: space-between; gap: 1.5em; color: var(--ink); align-items: center; }
  .dd label { justify-content: flex-start; gap: 0.5em; } .dd label input { width: auto; }
  .dd button:hover:not(:disabled) { background: var(--accent); color: #fff; } .dd button:disabled { opacity: 0.45; }
  .dd hr { border: 0; border-top: 1px solid var(--line); margin: 0.25em 0; width: 100%; } .sub { padding: 0.2em 1em; font-size: 0.85em; color: var(--soft); }
  kbd { font: inherit; font-size: 0.85em; opacity: 0.65; }
  .ctx { position: fixed; top: 0; left: 0; }
  .hint { color: var(--soft); font-size: 0.85em; } .grow { flex: 1; }
  .tabs { display: flex; gap: 0.15em; padding: 0.25em 0.4em 0; border-bottom: 1px solid var(--line); overflow-x: auto; }
  .tab { display: flex; align-items: center; gap: 0.3em; padding: 0.25em 0.4em 0.25em 0.8em; border: 1px solid var(--line); border-bottom: 0; border-radius: 5px 5px 0 0; cursor: pointer; white-space: nowrap; background: var(--bg); }
  .tab.on { background: var(--panel); font-weight: 600; } .x { border: 0; background: none; padding: 0 0.3em; color: var(--soft); }
  .grid { flex: 1; overflow: auto; outline: none; min-height: 0; }
  table { border-collapse: collapse; white-space: nowrap; }
  table :global(th), td { border: 1px solid var(--line); padding: 0.1em 0.45em; text-align: left; height: 1.6em; }
  thead :global(th) { position: sticky; top: 0; background: var(--panel); z-index: 2; font-weight: 600; }
  th.loc { position: sticky; left: 0; background: var(--panel); z-index: 1; text-align: right; min-width: 3em; cursor: default; user-select: none; }
  thead :global(th:first-child) { left: 0; z-index: 3; text-align: right; min-width: 3em; }
  tr.empty td { color: var(--soft); } tr.sel td, tr.sel th.loc { background: rgba(67, 140, 255, 0.18); }
  td.cur { outline: 2px solid var(--accent); outline-offset: -2px; } td.off span { opacity: 0.4; }
  td { cursor: cell; } td .ed { width: 100%; min-width: 4em; padding: 0 0.2em; font: inherit; border: 0; background: var(--bg); color: var(--ink); }
  .statusbar { display: flex; gap: 1em; align-items: center; padding: 0.25em 0.6em; border-top: 1px solid var(--line); background: var(--panel); font-size: 0.85em; }
  .statusbar progress { width: 12em; }
  .start { padding: 1.2em; max-width: 50em; overflow-y: auto; } .start .row { gap: 0.5em; margin: 0.8em 0; } .start .listhead { margin: 1em 0 0.3em; } .listhead h3 { margin: 0; }
  .item { display: flex; gap: 0.6em; align-items: baseline; width: 100%; text-align: left; padding: 0.35em 0.5em; border-radius: 4px; } .item:hover { background: rgba(127,127,127,0.12); }
  .veil { position: fixed; inset: 0; background: rgba(0,0,0,0.4); z-index: 40; }
  .dlg { position: fixed; z-index: 41; left: 50%; top: 50%; transform: translate(-50%, -50%); width: min(38em, 94vw); max-height: 88vh; overflow-y: auto; background: var(--panel); border: 1px solid var(--line); border-radius: 8px; padding: 1em; display: flex; flex-direction: column; gap: 0.5em; }
  .dlg h3 { margin: 0 0 0.3em; } .dlg label { display: flex; flex-direction: column; gap: 0.2em; }
  .end { justify-content: flex-end; gap: 0.5em; } .listbox { max-height: 40vh; overflow-y: auto; border: 1px solid var(--line); border-radius: 4px; padding: 0.3em; display: flex; flex-direction: column; }
  .pick { flex-direction: row !important; align-items: center; } .pick input { width: auto; }
  .form { display: grid; grid-template-columns: repeat(auto-fill, minmax(10em, 1fr)); gap: 0.5em; }
  .line { padding: 0.3em 0; border-bottom: 1px solid var(--line); align-items: center; gap: 0.4em; }
  .button { border: 1px solid var(--line); border-radius: 6px; padding: 0.35em 0.7em; cursor: pointer; text-decoration: none; color: var(--ink); background: var(--bg); display: inline-block; }
</style>
