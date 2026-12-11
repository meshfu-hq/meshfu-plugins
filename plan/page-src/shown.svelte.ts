// Saved routes shown on MeshFu's main map: which ones (kept in this browser), drawn there as one layer with each
// route's name along its line and its stops numbered. Drawing on the main map is an optional permission (map:draw).
const KEY = 'meshfu-plan-shown'
let mf: any = null
export const shown = $state<{ ids: number[]; can: boolean }>({ ids: read(), can: false })

function read(): number[] {
  try { return (JSON.parse(localStorage.getItem(KEY) || '[]') as any[]).map(Number).filter((n) => n > 0) } catch { return [] }
}
const save = () => localStorage.setItem(KEY, JSON.stringify(shown.ids))
const canDraw = () => (mf?.granted?.() || []).some((g: string) => g === 'map:draw' || g.startsWith('map:draw@') || g.startsWith('map:draw?'))
const ROUTE = ['==', ['geometry-type'], 'LineString'], STOP = ['==', ['geometry-type'], 'Point']

let run = 0                                                    // the latest call wins: an older one finishing late is dropped
export async function drawShown(meshfu?: any) {
  if (meshfu) mf = meshfu
  if (!mf) return
  const mine = ++run
  shown.can = canDraw()
  if (!shown.can) { mf.map.remove('routes'); return }               // not allowed (or no longer): nothing stays drawn
  const ids = [...shown.ids], gone = new Set<number>()
  const got = await Promise.all(ids.map((id) => mf.api('/api/routes/' + id).catch((e: any) => { if (e?.status === 404) gone.add(id); return null })))
  if (mine !== run) return
  if (gone.size) { shown.ids = shown.ids.filter((id) => !gone.has(id)); save() }                    // only routes really deleted drop out
  const routes = got.filter((r: any) => r && r.line?.length > 1 && shown.ids.includes(r.id))
  if (!routes.length) { mf.map.remove('routes'); return }
  const features = routes.flatMap((r: any) => [
    { type: 'Feature', properties: { name: String(r.name || '') }, geometry: { type: 'LineString', coordinates: r.line.map((p: number[]) => [p[0], p[1]]) } },
    ...(r.stops || []).map((s: number[], i: number) => ({ type: 'Feature', properties: { n: String(i + 1) }, geometry: { type: 'Point', coordinates: [s[0], s[1]] } })),
  ])
  mf.map.layer('routes', {
    data: { type: 'FeatureCollection', features },
    style: [
      { type: 'line', filter: ROUTE, layout: { 'line-join': 'round', 'line-cap': 'round' }, paint: { 'line-color': '#ffffff', 'line-width': 6, 'line-opacity': 0.75 } },
      { type: 'line', filter: ROUTE, layout: { 'line-join': 'round', 'line-cap': 'round' }, paint: { 'line-color': '#d0281f', 'line-width': 3.5, 'line-opacity': 0.9 } },
      { type: 'circle', filter: STOP, paint: { 'circle-radius': 8, 'circle-color': '#d0281f', 'circle-stroke-color': '#ffffff', 'circle-stroke-width': 1.5 } },
      { type: 'symbol', filter: STOP, layout: { 'text-field': ['get', 'n'], 'text-font': ['Noto Sans Regular'], 'text-size': 10, 'text-allow-overlap': true }, paint: { 'text-color': '#ffffff' } },
      { type: 'symbol', filter: ROUTE, layout: { 'symbol-placement': 'line', 'text-field': ['get', 'name'], 'text-font': ['Noto Sans Regular'], 'text-size': 12, 'text-offset': [0, -1] },
        paint: { 'text-color': '#8a1a14', 'text-halo-color': '#ffffff', 'text-halo-width': 1.5 } },
    ],
  })
}

export function showOnMap(id: number, on: boolean) {
  shown.ids = on ? [...new Set([...shown.ids, id])] : shown.ids.filter((x) => x !== id)
  save()
  if (!on && !shown.ids.length) mf?.map.remove('routes')
  drawShown()
}
