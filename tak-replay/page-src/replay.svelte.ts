// The replay one person is looking at: its time span, the moment, the devices chosen, whether it plays, and whether
// it is drawn on MeshFu's main map. Kept here, outside the pane, so that it stays on the map (and goes on playing)
// while the person looks at the map. The shapes of a moment come from the server (/api/tak-replay/moment, for
// operators): each device's trail up to the moment and its place at it, drawn as this person's own map layer.
let mf: any = null
let hooks: { panel?: (on: boolean) => void } = {}
export const SPEEDS = [1, 10, 60, 600]                           // seconds of the record for each second of play
export const R = $state({
  from: 0, to: 0, at: 0, uids: [] as string[],                   // uids: the devices chosen; none means all
  playing: false, speed: 60, shown: false, sharing: false, can: false,
  near: [] as any[], devices: 0, thinned: false, more: false, error: '', center: null as null | { lat: number; lon: number },
})

const TRAIL = ['==', ['get', 'kind'], 'trail'], PLACE = ['==', ['get', 'kind'], 'place']
const STYLE = [
  { type: 'line', filter: TRAIL, layout: { 'line-join': 'round', 'line-cap': 'round' }, paint: { 'line-color': '#ffffff', 'line-width': 5, 'line-opacity': 0.7 } },
  { type: 'line', filter: TRAIL, layout: { 'line-join': 'round', 'line-cap': 'round' }, paint: { 'line-color': ['get', 'color'], 'line-width': 2.5 } },
  { type: 'circle', filter: PLACE, paint: { 'circle-radius': 7, 'circle-color': ['get', 'color'], 'circle-opacity': ['case', ['get', 'faded'], 0.55, 1], 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 2 } },
  { type: 'symbol', filter: PLACE, layout: { 'text-field': ['get', 'name'], 'text-font': ['Noto Sans Regular'], 'text-size': 12, 'text-anchor': 'top', 'text-offset': [0, 0.9], 'text-allow-overlap': true },
    paint: { 'text-color': '#111827', 'text-halo-color': '#ffffff', 'text-halo-width': 1.5 } },
]

export const canDraw = () => (mf?.granted?.() || []).some((g: string) => g === 'map:draw' || g.startsWith('map:draw@') || g.startsWith('map:draw?'))
export function use(meshfu: any, h: { panel?: (on: boolean) => void } = {}) { mf = meshfu; hooks = h; R.can = canDraw() }
export const ready = () => !!mf

/** A moment as text, to the second, in this person's date and clock. In a narrow column it breaks between the date
 *  and the time, never inside the time. */
export function when(meshfu: any, t: number): string {
  if (!t) return ''
  return `${meshfu.format.date(t)} ${`${meshfu.format.time(t)} ${String(Math.floor(t) % 60).padStart(2, '0')} s`.replace(/ /g, '\u00a0')}`
}

export function query(extra: Record<string, string> = {}): string {
  const q = new URLSearchParams({ from: String(R.from), to: String(R.to), ...extra })
  for (const u of R.uids) q.append('uid', u)
  return q.toString()
}

let run = 0, soon: ReturnType<typeof setTimeout> | null = null, timer: ReturnType<typeof setInterval> | null = null
export async function load() {
  if (!mf || !(R.to > R.from)) return
  const mine = ++run                                             // the latest moment wins: an older answer arriving late is dropped
  try {
    const out = await mf.api('/api/tak-replay/moment?' + query({ at: String(R.at) }))
    if (mine !== run) return
    R.near = out.near; R.devices = out.devices; R.thinned = out.thinned; R.more = out.more; R.error = ''
    const places = out.shapes.features.filter((f: any) => f.properties.kind === 'place')
    R.center = places.length ? { lat: places.reduce((a: number, f: any) => a + f.geometry.coordinates[1], 0) / places.length, lon: places.reduce((a: number, f: any) => a + f.geometry.coordinates[0], 0) / places.length } : null
    if (R.shown) draw(out.shapes)
    if (R.sharing) await mf.api('/api/tak-replay/shared', 'PUT', { from: R.from, to: R.to, at: R.at, uids: R.uids })
  } catch (e: any) {
    if (mine !== run) return
    R.error = e?.message || String(e)
    if (R.playing) pause()
    if (R.sharing && e?.status === 409) R.sharing = false          // the shared layer was disabled meanwhile
  }
}
function draw(shapes: any) {
  try { mf.map.layer('replay', { data: shapes, style: STYLE }) } catch { R.can = false; R.shown = false; hooks.panel?.(false) }
}

export function setSpan(from: number, to: number) {
  pause()
  R.from = from; R.to = to
  R.at = Math.min(Math.max(R.at || from, from), to)
  load()
}
export function seek(at: number) {
  R.at = Math.min(Math.max(at, R.from), R.to)
  if (soon) clearTimeout(soon)
  soon = setTimeout(load, 120)                                   // while the slider is dragged, ask when it rests a moment
}
export function choose(uids: string[]) { R.uids = uids; load() }
export function play() {
  if (!(R.to > R.from)) return
  if (R.at >= R.to) R.at = R.from
  R.playing = true
  if (timer) clearInterval(timer)
  timer = setInterval(() => {
    R.at = Math.min(R.to, R.at + R.speed)
    load()
    if (R.at >= R.to) pause()
  }, 1000)
}
export function pause() {
  R.playing = false
  if (timer) { clearInterval(timer); timer = null }
}
/** Draw the replay on this person's own map (with its controls beside the map), or take it off. */
export function show(on: boolean) {
  R.can = canDraw()
  R.shown = on && R.can
  hooks.panel?.(R.shown)
  if (R.shown) load()
  else { try { mf?.map.remove('replay') } catch { /* nothing was drawn */ } }
}
/** Show this replay to everyone signed in, on the layer "Shared replay" (only where an administrator enabled it). */
export async function share(on: boolean) {
  R.sharing = on
  if (on) await load()
  else await mf?.api('/api/tak-replay/shared', 'DELETE').catch(() => {})
}
/** What the person may do changed (the plugin's permissions): nothing stays drawn that may no longer be. */
export function granted() {
  R.can = canDraw()
  if (!R.can && R.shown) show(false)
}
/** The record changed under the replay (erased, or the shared layer disabled). */
export function changed(view: any) {
  if (R.sharing && !view?.conf?.share) R.sharing = false
  if (R.to > R.from) load()
}
