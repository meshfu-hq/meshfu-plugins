<script lang="ts">
  import { onMount, onDestroy } from 'svelte'
  import maplibregl from 'maplibre-gl'
  import { nav } from './nav.svelte'
  import { shown, showOnMap } from './shown.svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { mode = 'routes', onEdit, meshfu }: { mode?: 'routes' | 'printer'; onEdit?: (r: any) => void; meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  const clock = (t: number) => meshfu.format.clock(t)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const prefs = meshfu.prefs()
  let about = $state<any>({})
  const aboutReady = api('/api/plan/about').then((v: any) => (about = v)).catch(() => {})

  // Two of the three modes of Plan and print (PlanModes.svelte): saved routes with guidance, and the map printer by itself.
  const m = $derived(about)
  const can = meshfu.me().role !== 'viewer'
  let el: HTMLDivElement, map: maplibregl.Map | undefined, marks: maplibregl.Marker[] = []
  let stops = $state<[number, number, string][]>([]), profile = $state('trekking'), plan = $state<any>(null), name = $state(''), busy = $state(false)
  let routes = $state<any[]>([]), exportsList = $state<any[]>([]), printers = $state<string[]>([])
  let scale = $state(24000), base = $state('topo'), overlays = $state<Record<string, boolean>>({}), units = $state(prefs.units === 'metric' ? 'km' : 'mi')
  let job = $state<any>(null), paper = $state(''), shownRoute = $state<any>(null)
  // sheets made by MeshFu itself (no print service needed), or by the print service where one is set up (the default there)
  let engine = $state('service'), sheetPaper = $state(localStorage.getItem('meshfu-plan-paper') || 'letter'), orient = $state('portrait')
  let sheetBase = $state(''), sheetOver = $state<Record<string, boolean>>({}), sheetContours = $state(false)
  $effect(() => { localStorage.setItem('meshfu-plan-paper', sheetPaper) })
  let zmin = $state(10), zmax = $state(15), segName = $state(''), seg = $state<any>(null)

  // more ways to plan: another route, areas to avoid, and live guidance along the planned path
  let alt = $state(0), nogos = $state<[number, number, number][]>([]), avoiding = $state(false), avoidR = $state(500), guiding = $state(false), showTurns = $state(false)
  const groups = $derived((m.profile_groups || []).map(([g, ids]: [string, string[]]) => [g, (m.profiles || []).filter((p: string[]) => ids.includes(p[0]))] as [string, string[][]]))
  const here = $derived(about?.here)
  const R = Math.PI / 180
  const meters = (a: (number | string)[], b: (number | string)[]) => { const [ax, ay, bx, by] = [+a[0], +a[1], +b[0], +b[1]], h = Math.sin(((by - ay) * R) / 2) ** 2 + Math.cos(ay * R) * Math.cos(by * R) * Math.sin(((bx - ax) * R) / 2) ** 2; return 12742017.6 * Math.asin(Math.min(1, Math.sqrt(h))) }
  const bearing = (a: number[], b: number[]) => { const y = Math.sin((b[0] - a[0]) * R) * Math.cos(b[1] * R), x = Math.cos(a[1] * R) * Math.sin(b[1] * R) - Math.sin(a[1] * R) * Math.cos(b[1] * R) * Math.cos((b[0] - a[0]) * R); return (Math.atan2(y, x) / R + 360) % 360 }
  const WIND = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE', 'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW']
  const dm = (v: number) => (units === 'km' ? (v < 1000 ? Math.round(v) + ' m' : (v / 1000).toFixed(1) + ' km') : v < 300 ? Math.round(v * 3.28084) + ' ft' : (v / 1609.344).toFixed(1) + ' mi')
  function reverse() { stops = [...stops].reverse(); replan() }
  function optimize() {                     // nearest stop next, keeping the first and the last where they are
    if (stops.length < 4) return
    const rest = stops.slice(1, -1), out = [stops[0]]
    while (rest.length) { const from = out[out.length - 1]; let k = 0; rest.forEach((s, i) => { if (meters(from, s) < meters(from, rest[k])) k = i }); out.push(rest.splice(k, 1)[0]) }
    stops = [...out, stops[stops.length - 1]]; replan()
  }
  function fromHere() { if (here) { stops = [[here.lon, here.lat, 'My position'], ...stops]; replan() } else say('This server has no position.') }
  function drawNogos() {
    if (!map) return
    const ring = (n: number[]) => Array.from({ length: 41 }, (_, i) => { const a = (i / 40) * 2 * Math.PI; return [n[0] + (n[2] / 111320 / Math.max(0.2, Math.cos(n[1] * R))) * Math.cos(a), n[1] + (n[2] / 110540) * Math.sin(a)] })
    const data: any = { type: 'FeatureCollection', features: nogos.map((n) => ({ type: 'Feature', properties: {}, geometry: { type: 'Polygon', coordinates: [ring(n)] } })) }
    const src = map.getSource('nogo') as maplibregl.GeoJSONSource | undefined
    if (src) src.setData(data)
    else { map.addSource('nogo', { type: 'geojson', data }); map.addLayer({ id: 'nogo', type: 'fill', source: 'nogo', paint: { 'fill-color': '#000', 'fill-opacity': 0.25, 'fill-outline-color': '#000' } }) }
  }
  // live guidance: where this server is on the planned path, what comes next, and how far off the path it is
  const guide = $derived.by(() => {
    if (!guiding || !plan?.line?.length || !here) return null
    const me = [here.lon, here.lat]
    let best = 0, off = Infinity, acc = 0, at = 0
    for (let i = 0; i < plan.line.length; i++) { const d = meters(me, plan.line[i]); if (i) acc += meters(plan.line[i - 1], plan.line[i]); if (d < off) { off = d; best = i; at = acc } }
    const next = (plan.turns || []).find((t: any) => t.at_m > at + 15) || null
    const left = Math.max(0, plan.length_m - at)
    const speed = here.speed && here.speed > 0.5 ? here.speed : plan.time_s ? plan.length_m / plan.time_s : 1.2
    return { off, at, left, next, toNext: next ? next.at_m - at : 0, eta: left / speed, heading: bearing(me, plan.line[Math.min(plan.line.length - 1, best + 3)]), done: left < 30 }
  })
  let hereMark: maplibregl.Marker | undefined
  $effect(() => {
    if (!map || !here) return
    if (!hereMark) { const d = document.createElement('div'); d.className = 'here-dot'; hereMark = new maplibregl.Marker({ element: d }).addTo(map) }
    hereMark.setLngLat([here.lon, here.lat])
    if (guiding) map.easeTo({ center: [here.lon, here.lat], duration: 500 })
  })
  // "Route to here" from elsewhere in the app
  let mapReady = $state(false)                 // the map exists: a route asked for from elsewhere can be taken up
  $effect(() => { const t = nav.target; if (t && mapReady && map) { nav.target = null; stops = [...(t.from ? [[t.from.lon, t.from.lat, t.from.name] as [number, number, string]] : here ? [[here.lon, here.lat, 'My position'] as [number, number, string]] : []), [t.lon, t.lat, t.name]]; replan(); map.flyTo({ center: [t.lon, t.lat], zoom: 12 }) } })
  const chartPath = $derived.by(() => {
    const pr = plan?.profile || []
    if (pr.length < 2) return null
    const lo = Math.min(...pr.map((p: number[]) => p[1])), hi = Math.max(...pr.map((p: number[]) => p[1])), len = pr[pr.length - 1][0] || 1
    const pt = (p: number[]) => `${((p[0] / len) * 600).toFixed(1)} ${(95 - ((p[1] - lo) / Math.max(1, hi - lo)) * 90).toFixed(1)}`
    return { d: 'M' + pr.map(pt).join('L'), area: 'M0 100L' + pr.map(pt).join('L') + 'L600 100Z', lo, hi }
  })

  let sendTo = $state('')
  const wpRadios = $derived<any[]>(about?.waypoint_radios || [])
  async function sendStops() {
    const [radio, channel] = sendTo.split('|')
    if (!confirm('Send this route\'s stops as waypoints to everyone on that channel?')) return
    const out = await attempt(() => api(`/api/routes/${shownRoute.id}/send`, 'POST', { radio, channel: Number(channel) }))
    if (out) say(`Sending ${out.stops} stops as waypoints` + (out.more ? `; ${out.more} more were omitted (maximum 12)` : '') + '.')
  }
  // the stops go out one by one after the answer above: a radio that refuses or drops is said here
  const offSendFailed = meshfu.on('send_failed', (_radio: string, d: any) => { if (can) say(`Not all waypoints were sent (${d?.sent ?? 0} of ${d?.stops ?? 0}). ${d?.error || ''}`) })
  const km = (v: number) => (units === 'km' ? (v / 1000).toFixed(1) + ' km' : (v / 1609.344).toFixed(1) + ' mi')
  const up = (v: number) => (units === 'km' ? Math.round(v) + ' m' : Math.round(v * 3.28084) + ' ft')
  const hm = (s: number) => Math.floor(s / 3600) + ' h ' + Math.round((s % 3600) / 60) + ' min'

  // the base map: this server's own map, or one of the base maps of MeshFu's map (Map layers), the choice kept here
  let baseId = $state(localStorage.getItem('meshfu-plan-base') || '')
  const bases = $derived<any[]>(about?.base_maps || [])
  const baseMap = $derived(bases.find((b) => b.id === baseId) || bases[0])
  const whole = (u: string) => (u.startsWith('/') ? location.origin + u : u)      // the map library wants whole addresses
  const baseSource = (b: any): any => ({ type: 'raster', tiles: [whole(b.url)], tileSize: 256, attribution: b.attribution || '' })
  function style(): maplibregl.StyleSpecification {
    const b = baseMap
    return { version: 8, sources: b ? { base: baseSource(b) } : {},
      layers: [{ id: 'bg', type: 'background', paint: { 'background-color': '#dfe6ec' } }, ...(b ? [{ id: 'base', type: 'raster' as const, source: 'base' }] : [])] }
  }
  function chooseBase(id: string) {
    baseId = id; localStorage.setItem('meshfu-plan-base', id)
    const b = baseMap
    if (!map || !b) return
    if (map.getLayer('base')) map.removeLayer('base')
    if (map.getSource('base')) map.removeSource('base')
    map.addSource('base', baseSource(b))
    map.addLayer({ id: 'base', type: 'raster', source: 'base' }, map.getStyle().layers.find((l) => l.id !== 'bg')?.id)   // under the routes
  }
  const admin = meshfu.me().role === 'admin'
  // every list sorts by anything it shows, either way (lib/sorting.svelte.ts). Saved routes: name, length or when saved
  // (the choice made before this helper is carried over once).
  try {
    const old = localStorage.getItem('meshfu-plan-route-sort')
    if (old && !localStorage.getItem('meshfu-sort:plan-routes')) { const [key, dir] = old.split(':'); localStorage.setItem('meshfu-sort:plan-routes', JSON.stringify({ key, dir })) }
    localStorage.removeItem('meshfu-plan-route-sort')
  } catch { /* private window: nothing kept */ }
  const routeSort = sorter<any>('plan-routes', {
    name: { label: 'Name', get: (r) => r.name },
    length: { label: 'Length', get: (r) => r.length_m || 0, kind: 'number' },
    saved: { label: 'Saved', get: (r) => r.created || 0, kind: 'time' },
  }, 'name')
  // a route's stops, legs and turns: their own order is the route's, the default
  const stopSort = sorter<{ s: [number, number, string]; i: number }>('plan-stops', {
    order: { label: 'Route order', get: (x) => x.i, kind: 'order' },
    name: { label: 'Name', get: (x) => x.s[2] },
  }, 'order')
  const legSort = sorter<{ l: any; i: number }>('plan-legs', {
    leg: { label: 'Leg', get: (x) => x.i, kind: 'order' },
    bearing: { label: 'Bearing', get: (x) => x.l.bearing, kind: 'number' },
    m: { label: 'Distance', get: (x) => x.l.m, kind: 'number' },
  }, 'leg')
  const turnSort = sorter<{ t: any; i: number }>('plan-turns', {
    order: { label: 'Route order', get: (x) => x.i, kind: 'order' },
    kind: { label: 'Direction', get: (x) => (x.t.kind === 'start' ? 'Start' : x.t.kind === 'arrive' ? 'Arrive' : x.t.kind) },
    at: { label: 'Distance', get: (x) => x.t.at_m, kind: 'number' },
  }, 'order')
  const exportSort = sorter<any>('plan-exports', {
    file: { label: 'File', get: (f) => f.file },
    bytes: { label: 'Size', get: (f) => f.bytes, kind: 'number' },
  }, 'file', 'desc')
  function drawLine(line: number[][]) {
    if (!map) return
    const data: any = { type: 'Feature', properties: {}, geometry: { type: 'LineString', coordinates: line } }
    const src = map.getSource('route') as maplibregl.GeoJSONSource | undefined
    if (src) src.setData(data)
    else { map.addSource('route', { type: 'geojson', data }); map.addLayer({ id: 'route', type: 'line', source: 'route', paint: { 'line-color': '#d0281f', 'line-width': 4, 'line-opacity': 0.85 } }) }
  }
  function drawStops() {
    marks.forEach((x) => x.remove()); marks = []
    stops.forEach((s, i) => {
      const d = document.createElement('div'); d.className = 'stop-dot'; d.textContent = String(i + 1)
      const mk = new maplibregl.Marker({ element: d, draggable: can }).setLngLat([s[0], s[1]]).addTo(map!)
      mk.on('dragend', () => { const p = mk.getLngLat(); stops[i] = [p.lng, p.lat, stops[i][2]]; replan() })
      marks.push(mk)
    })
  }
  async function replan() {
    drawStops(); shownRoute = null
    if (stops.length < 2) { plan = null; drawLine([]); return }
    if (!m.router && profile !== 'direct') return say('No routing server is configured on this server. Use the direct, off-road mode, which needs none.')
    busy = true
    plan = (await attempt(() => api('/api/route', 'POST', { stops, profile, alt, nogos }))) || null
    busy = false
    drawLine(plan?.line || [])
  }
  function clear() { stops = []; plan = null; shownRoute = null; nogos = []; guiding = false; drawStops(); drawLine([]); drawNogos() }
  async function save(e: Event) {
    e.preventDefault()
    const r = await attempt(() => api('/api/routes', 'POST', { ...plan, name, profile, stops }))
    if (r) { name = ''; shownRoute = r; say('Route saved.'); load() }
  }
  async function load() {
    routes = (await attempt(() => api('/api/routes'))) || []
    exportsList = (await attempt(() => api('/api/exports'))) || []
    printers = (await attempt(() => api('/api/paper'))) || []
  }
  async function showRoute(id: number) {
    const r = await attempt(() => api('/api/routes/' + id))
    if (!r || !map) return
    shownRoute = r; stops = r.stops; profile = r.profile || profile; plan = { line: r.line, length_m: r.length_m, ascend_m: r.ascend_m, time_s: r.time_s }
    drawStops(); drawLine(r.line)
    const b = new maplibregl.LngLatBounds(); r.line.forEach((p: number[]) => b.extend(p as [number, number])); map.fitBounds(b, { padding: 60 })
  }
  const eng = $derived(m.printer ? engine : 'builtin')
  const spec = () => eng === 'builtin'
    ? { engine: 'builtin', scale, paper: sheetPaper, orient, base: sheetBase || baseMap?.id, overlays: Object.keys(sheetOver).filter((k) => sheetOver[k]), contours: !!(m.contours && sheetContours), units }
    : { engine: 'service', scale, base, overlays: Object.keys(overlays).filter((k) => overlays[k]), units }
  async function watch(started: any) {
    job = { ...started, state: 'waiting' }
    while (job && job.state !== 'done' && job.state !== 'failed') {
      await new Promise((r) => setTimeout(r, 2000))
      const j = await attempt(() => api('/api/print/jobs/' + started.job))
      if (!j) break
      job = { ...job, ...j }
    }
    if (job?.state === 'done') load()
  }
  async function printRoute() { const j = await attempt(() => api(`/api/routes/${shownRoute.id}/print`, 'POST', spec())); if (j) watch(j) }
  async function printHere() {
    const c = map!.getCenter()
    const shape = eng === 'builtin' ? orient : el.clientWidth > el.clientHeight ? 'landscape' : 'portrait'
    const j = await attempt(() => api('/api/print', 'POST', { ...spec(), lat: c.lat, lon: c.lng, orient: shape, title: 'Map' }))
    if (j) watch(j)
  }
  async function toPaper() { const out = await attempt(() => api(`/api/print/files/${encodeURIComponent(job.file)}/paper`, 'POST', { printer: paper })); if (out) say('Sent to ' + paper + '.') }
  async function cut() {
    const b = map!.getBounds()
    const started = await attempt(() => api('/api/exports', 'POST', { bounds: [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()], minzoom: zmin, maxzoom: zmax, name: segName || shownRoute?.name || 'map export' }))
    if (!started) return
    seg = started
    while (seg.state === 'working') {
      await new Promise((r) => setTimeout(r, 1000))
      seg = { ...seg, ...((await attempt(() => api('/api/exports/jobs/' + started.id))) || { state: 'failed' }) }
    }
    load()
  }
  const size = (n: number) => (n > 1e6 ? (n / 1e6).toFixed(1) + ' MB' : Math.round(n / 1e3) + ' kB')

  let gone = false
  onMount(async () => {
    await aboutReady                           // the tiles and the position come with it
    if (gone || !el) return                    // the pane was left (or its mode changed) while that was on its way
    const f = about?.here
    map = new maplibregl.Map({ container: el, style: style(), center: f ? [f.lon, f.lat] : [0, 20], zoom: f ? 11 : 1.5 })
    map.addControl(new maplibregl.NavigationControl(), 'top-right'); map.addControl(new maplibregl.ScaleControl({ unit: prefs.units }))
    map.on('load', () => { mapReady = true })
    map.on('click', (e) => {
      if (!can || mode !== 'routes') return
      if (avoiding) { nogos = [...nogos, [e.lngLat.lng, e.lngLat.lat, avoidR]]; avoiding = false; drawNogos(); replan() }
      else { stops = [...stops, [e.lngLat.lng, e.lngLat.lat, '']]; replan() }
    })
    load()
  })
  onDestroy(() => { gone = true; offSendFailed(); map?.remove() })
</script>

<div class="wrap">
  <div class="mapbox">
    <div class="map" bind:this={el}></div>
    {#if bases.length > 1}<select class="basepick" value={baseMap?.id} onchange={(e) => chooseBase(e.currentTarget.value)} aria-label="Base map">{#each bases as b (b.id)}<option value={b.id}>{b.name}</option>{/each}</select>{/if}
    {#if about?.base_maps && !bases.length}
      <div class="hint"><strong>No base map to show.</strong> This map uses the base maps of MeshFu's own map.
        {#if admin}Add one under Map layers (OpenStreetMap or OpenTopoMap, for example). <button onclick={() => meshfu.map.openLayers()}>Open Map layers</button>{:else}An administrator can add one under Map layers.{/if}</div>
    {:else if !routes.length && !stops.length}
      <div class="hint quiet"><span>No saved routes yet.</span>{#if mode === 'routes' && can} <span>Click the map to add the first stop.</span>{/if}</div>
    {/if}
  </div>
  <aside>
    {#if mode === 'routes'}
    <h3>Route</h3>
    <p class="small soft">{can ? 'Click the map to add stops; drag a stop to move it.' : 'Saved routes can be viewed and downloaded.'}</p>
    <div class="row">
      <select bind:value={profile} onchange={replan} aria-label="Travel mode">{#each groups as [g, list]}<optgroup label={g}>{#each list as [id, title]}<option value={id}>{title}</option>{/each}</optgroup>{/each}</select>
      <select bind:value={units} style="width:auto" aria-label="Units"><option value="mi">mi</option><option value="km">km</option></select>
    </div>
    {#if can}
      <div class="row small tools">
        {#if profile !== 'direct'}<select bind:value={alt} onchange={replan} style="width:auto" aria-label="Route choice"><option value={0}>Best route</option><option value={1}>Alternative 1</option><option value={2}>Alternative 2</option><option value={3}>Alternative 3</option></select>{/if}
        <button onclick={fromHere} disabled={!here} title="Add this server's position as the first stop">From my position</button>
        <button onclick={reverse} disabled={stops.length < 2}>Reverse</button>
        <button onclick={optimize} disabled={stops.length < 4} title="Reorder the stops between the first and the last to shorten the trip">Optimize order</button>
      </div>
      {#if profile !== 'direct'}
        <div class="row small tools">
          <button class:on={avoiding} onclick={() => (avoiding = !avoiding)}>{avoiding ? 'Click the map to place it…' : 'Avoid an area'}</button>
          <select bind:value={avoidR} style="width:auto" aria-label="Size of the area to avoid"><option value={250}>250 m</option><option value={500}>500 m</option><option value={1000}>1 km</option><option value={3000}>3 km</option></select>
          {#each nogos as n, i}<button onclick={() => { nogos = nogos.filter((_, k) => k !== i); drawNogos(); replan() }} title="Remove this area">Area {i + 1} ×</button>{/each}
        </div>
      {:else}<p class="small soft">Direct mode draws straight lines between stops and gives a compass bearing for each leg. It uses no road or trail data, so check the terrain yourself.</p>{/if}
    {/if}
    {#if stops.length > 1}<div class="row small"><span class="grow"></span><SortPick s={stopSort} /></div>{/if}
    {#each stopSort.sort(stops.map((s, i) => ({ s, i }))) as { i } (i)}
      <div class="row small stop"><span class="num">{i + 1}</span><input bind:value={stops[i][2]} placeholder={i === 0 ? 'Start' : i === stops.length - 1 ? 'Destination' : 'Stop'} maxlength="30" aria-label={'Name of stop ' + (i + 1)} />
        <button onclick={() => { stops = stops.filter((_, k) => k !== i); replan() }} aria-label="Remove stop">×</button></div>
    {/each}
    {#if busy}<p class="soft small">Planning…</p>{/if}
    {#if plan}
      <p><strong>{km(plan.length_m)}</strong>{plan.direct ? '' : ` · ascent ${up(plan.ascend_m || 0)} · descent ${up(plan.descend_m || 0)}`}{plan.time_s ? ' · about ' + hm(plan.time_s) : ''}</p>
      {#if !plan.direct && plan.surfaces && plan.length_m}
        <div class="surf" title="Paved, unpaved, unknown"><span style="flex:{plan.surfaces.paved};background:#5d6b7a"></span><span style="flex:{plan.surfaces.unpaved};background:#b7791f"></span><span style="flex:{plan.surfaces.unknown};background:var(--line)"></span></div>
        <div class="small soft">{`Paved ${Math.round((plan.surfaces.paved / plan.length_m) * 100)}% · unpaved ${Math.round((plan.surfaces.unpaved / plan.length_m) * 100)}%` + (plan.surfaces.unknown ? ` · unknown ${Math.round((plan.surfaces.unknown / plan.length_m) * 100)}%` : '')}</div>
      {/if}
      {#if chartPath}
        <svg viewBox="0 0 600 100" class="ele" role="img" aria-label="Elevation along the route"><path d={chartPath.area} class="elearea" /><path d={chartPath.d} class="eleline" /></svg>
        <div class="small soft">{`Elevation ${up(chartPath.lo)} to ${up(chartPath.hi)}`}</div>
      {/if}
      {#if plan.legs}
        <table class="small legs"><thead><tr><SortTh s={legSort} key="leg" /><SortTh s={legSort} key="bearing" /><SortTh s={legSort} key="m" /></tr></thead><tbody>
          {#each legSort.sort(plan.legs.map((l: any, i: number) => ({ l, i }))) as { l, i }}<tr><td>{i + 1} → {i + 2}</td><td>{l.bearing}° {WIND[Math.round(l.bearing / 22.5) % 16]} (true)</td><td>{dm(l.m)}</td></tr>{/each}</tbody></table>
      {/if}
      <div class="row small tools">
        <button class:on={guiding} onclick={() => (guiding = !guiding)} disabled={!here} title={here ? 'Follow this server\'s position along the route' : 'This server has no position'}>{guiding ? 'Stop guidance' : 'Start guidance'}</button>
        {#if plan.turns?.length > 2}<button onclick={() => (showTurns = !showTurns)}>{showTurns ? 'Hide' : 'Show'} directions ({plan.turns.length - 2})</button>{/if}
      </div>
      {#if guide}
        <div class="guide">
          {#if guide.done}<strong>You have arrived.</strong>
          {:else}
            <div class="big">{guide.next ? (guide.next.kind === 'arrive' ? 'Arrive' : guide.next.kind) : 'Continue'} <span class="soft">{`in ${dm(guide.toNext)}`}</span></div>
            <div>{`${dm(guide.left)} to go · about ${hm(guide.eta)} · head ${Math.round(guide.heading)}° ${WIND[Math.round(guide.heading / 22.5) % 16]}`}</div>
            {#if guide.off > 60}<div class="bad">{`Off the route by ${dm(guide.off)}.`}</div>{/if}
          {/if}
        </div>
      {/if}
      {#if showTurns}
        <div class="row small"><span class="grow"></span><SortPick s={turnSort} /></div>
        <ol class="turns small">{#each turnSort.sort(plan.turns.map((t: any, i: number) => ({ t, i }))) as { t, i }}<li value={i + 1}><button class="turn" onclick={() => map?.flyTo({ center: [t.lon, t.lat], zoom: 16 })}>{t.kind === 'start' ? `Start, heading ${t.heading}° ${WIND[Math.round(t.heading / 22.5) % 16]}` : t.kind === 'arrive' ? 'Arrive' : t.kind}</button><span class="soft">{` at ${dm(t.at_m)}`}</span></li>{/each}</ol>
        <p class="small soft">Directions are derived from the shape of the route. The routing data has no street names.</p>
      {/if}
      {#if can && !shownRoute}<form class="row" onsubmit={save}><input bind:value={name} placeholder="Route name" required maxlength="60" /><button class="primary">Save</button></form>{/if}
    {/if}
    {#if stops.length}<button onclick={clear}>Clear</button>{/if}
    {#if shownRoute}
      {#if can && wpRadios.length}
        <div class="row small"><select bind:value={sendTo} aria-label="Channel to send the stops on"><option value="">Share stops as waypoints on…</option>{#each wpRadios as r}{#each r.channels as c}<option value={r.id + '|' + c.index}>{r.label}: {c.name || c.title}</option>{/each}{/each}</select>
          <button disabled={!sendTo} onclick={sendStops}>Send</button></div>
      {/if}
      <div class="row small" style="flex-wrap:wrap"><strong>{shownRoute.name}</strong>
        <a href={`/api/routes/${shownRoute.id}?format=gpx`} download>GPX</a><a href={`/api/routes/${shownRoute.id}?format=kml`} download>KML</a><a href={`/api/routes/${shownRoute.id}?format=tak`} download>TAK package</a></div>
    {/if}

    {:else}
    <h3>Map printer</h3>
    <p class="small soft">Move the map to the area you want on paper, choose a scale, and print. To have a route drawn on the map, choose one under Saved routes below.{#if shownRoute} Chosen: <strong translate="no">{shownRoute.name}</strong> <button class="link" onclick={clear}>remove</button>{/if}</p>
    {#if m.printer}<label class="row small made">Created by <select bind:value={engine}><option value="service">The print service</option><option value="builtin">MeshFu itself</option></select></label>{/if}
    {#if eng === 'builtin' && !(m.base_maps || []).length}<p class="small soft">There is no base map to print on. Add one under Map layers first.</p>
    {:else}
      {#if eng === 'builtin'}
        <div class="row"><select bind:value={scale} aria-label="Scale">{#each m.scales || [] as sc}<option value={sc}>1:{sc.toLocaleString()}</option>{/each}</select>
          <select bind:value={sheetPaper} aria-label="Paper">{#each m.papers || [] as [id, title]}<option value={id}>{title}</option>{/each}</select>
          <select bind:value={orient} aria-label="Orientation"><option value="portrait">Portrait</option><option value="landscape">Landscape</option></select></div>
        <div class="row"><select value={sheetBase || baseMap?.id} onchange={(e) => (sheetBase = e.currentTarget.value)} aria-label="Base map">{#each m.base_maps as b (b.id)}<option value={b.id}>{b.name}</option>{/each}</select></div>
        {#if (m.overlay_maps || []).length || m.contours}<div class="small checks">{#each m.overlay_maps || [] as o (o.id)}<label class="row"><input type="checkbox" bind:checked={sheetOver[o.id]} style="width:auto" /> <span>{o.name}</span></label>{/each}{#if m.contours}<label class="row"><input type="checkbox" bind:checked={sheetContours} style="width:auto" /> <span>Contour lines</span></label>{/if}</div>{/if}
        {#if m.contours && sheetContours && !m.contours.states.length}<p class="small soft">No contour lines are on this server yet. Fetch a dataset on the Contour lines page.</p>{/if}
      {:else}
        <div class="row"><select bind:value={scale} aria-label="Scale">{#each m.scales as sc}<option value={sc}>1:{sc.toLocaleString()}</option>{/each}</select>
          <select bind:value={base} aria-label="Base map">{#each m.bases as [id, title]}<option value={id}>{title}</option>{/each}</select></div>
        <div class="small checks">{#each m.overlays as [id, title]}<label class="row"><input type="checkbox" bind:checked={overlays[id]} style="width:auto" /> {title}</label>{/each}</div>
        {#if m.contours}<label class="row small soft" title="The print service can't draw them: choose MeshFu itself under Created by."><input type="checkbox" disabled style="width:auto" /> <span>Contour lines</span> <span>(only when created by MeshFu)</span></label>{/if}
      {/if}
      <div class="row"><button class="primary" onclick={printHere} disabled={!can}>Print the area in view</button><button onclick={printRoute} disabled={!shownRoute || !can} title="A map sheet for each part of the chosen route, with the route drawn on it">Print the chosen route</button></div>
      {#if job}
        <div class="card small jobbox">
          {#if job.state === 'done'}<a href={'/api/print/files/' + encodeURIComponent(job.file)} target="_blank" rel="noopener">Open PDF</a>{job.result?.pages ? ` (${job.result.pages} pages)` : ''}
            {#if printers.length}<div class="row"><select bind:value={paper} aria-label="Printer"><option value="">Printer…</option>{#each printers as p}<option>{p}</option>{/each}</select><button disabled={!paper} onclick={toPaper}>Print</button></div>
            {:else}<div class="soft">No printer is set up on this server (CUPS).</div>{/if}
          {:else if job.state === 'failed'}<span class="bad">The map could not be rendered. {(job.log || []).slice(-1)[0] || ''}</span>
          {:else}Rendering: {job.step || job.state}{job.ahead ? ` (${job.ahead} ahead)` : ''}…{/if}
        </div>
      {/if}
    {/if}
    {#if exportsList.some((f) => f.kind === 'pdf')}
      <h3>Printed maps</h3>
      {#if exportsList.filter((f) => f.kind === 'pdf').length > 1}<div class="row small"><span class="grow"></span><SortPick s={exportSort} /></div>{/if}
      {#each exportSort.sort(exportsList.filter((f) => f.kind === 'pdf')) as f (f.file)}
        <div class="small file"><div class="ellipsis" title={f.file}>{f.file}</div>
          <span class="soft">{size(f.bytes)}</span> <a href={'/api/print/files/' + encodeURIComponent(f.file)} target="_blank" rel="noopener">Open PDF</a>
          {#if can}<button class="danger" onclick={async () => { await attempt(() => api('/api/exports/' + encodeURIComponent(f.file), 'DELETE')); load() }}>Delete</button>{/if}</div>
      {/each}
    {/if}

    <h3>Offline map export</h3>
    {#if !m.tiles}<p class="small soft">No map tile source is configured on this server.</p>
    {:else}
      <p class="small soft">Exports the area in view from the server's map as a single MBTiles file, for use in a phone map app or as a TAK data package.</p>
      <div class="row small">Zoom <input type="number" min="0" max="19" bind:value={zmin} style="width:4.5em" aria-label="Minimum zoom" /> to <input type="number" min="0" max="19" bind:value={zmax} style="width:4.5em" aria-label="Maximum zoom" />
        <input bind:value={segName} placeholder="Name" maxlength="60" aria-label="Export name" /><button onclick={cut} disabled={!can || seg?.state === 'working'}>Export</button></div>
      {#if seg}<div class="small" class:bad={seg.state === 'failed'}>{seg.state === 'working' ? `Fetching tiles: ${seg.done} of ${seg.total}` : seg.state === 'done' ? 'Done. ' + (seg.error || '') : 'Failed: ' + seg.error}</div>{/if}
      {#if exportsList.filter((f) => f.kind === 'mbtiles').length > 1}<div class="row small"><span class="grow"></span><SortPick s={exportSort} /></div>{/if}
      {#each exportSort.sort(exportsList.filter((f) => f.kind === 'mbtiles')) as f (f.file)}
        <div class="small file"><div class="ellipsis" title={f.file}>{f.file}</div>
          <span class="soft">{size(f.bytes)}</span> <a href={'/api/exports/' + encodeURIComponent(f.file)} download>MBTiles</a> <a href={'/api/exports/' + encodeURIComponent(f.file) + '?package=tak'} download>TAK package</a>
          {#if can}<button class="danger" onclick={async () => { await attempt(() => api('/api/exports/' + encodeURIComponent(f.file), 'DELETE')); load() }}>Delete</button>{/if}</div>
      {/each}
    {/if}

    {/if}

    <h3>Saved routes</h3>
    {#if routes.length > 1}<SortPick s={routeSort} />{/if}
    {#if routes.length && !shown.can}<p class="small soft">To show routes on the main map, Plan and print needs permission to draw on the map.{#if admin} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Allow it…</button>{:else} An administrator can allow it.{/if}</p>{/if}
    {#each routeSort.sort(routes) as r (r.id)}
      <div class="row small file wrap"><button class="grow ellipsis link" onclick={() => showRoute(r.id)}>{r.name}</button><span class="soft">{km(r.length_m || 0)}</span>
        {#if shown.can}<label class="onmap" title="Show this route on the main map"><input type="checkbox" checked={shown.ids.includes(r.id)} onchange={(e) => showOnMap(r.id, e.currentTarget.checked)} /> On main map</label>{/if}
        {#if can && onEdit && mode === 'routes'}<button onclick={() => onEdit(r)} title="Open this route in the route planner to change it">Edit</button>{/if}
        {#if can}<button class="danger" onclick={async () => { if (confirm(`Delete the route “${r.name}”?`)) { await attempt(() => api('/api/routes/' + r.id, 'DELETE')); if (shown.ids.includes(r.id)) showOnMap(r.id, false); if (shownRoute?.id === r.id) clear(); load() } }}>×</button>{/if}</div>
    {:else}<p class="small soft">No saved routes yet.</p>{/each}
  </aside>
</div>

<style>
  .tools { flex-wrap: wrap; margin: 0.3em 0; } .tools button { padding: 0.2em 0.6em; } button.on { background: var(--accent); border-color: var(--accent); color: #fff; }
  .surf { display: flex; height: 0.5em; border-radius: 3px; overflow: hidden; margin: 0.3em 0 0.1em; }
  .ele { width: 100%; height: 5em; display: block; margin-top: 0.4em; } .elearea { fill: color-mix(in srgb, var(--accent) 22%, transparent); } .eleline { fill: none; stroke: var(--accent); stroke-width: 2; }
  .legs { border-collapse: collapse; width: 100%; margin: 0.4em 0; } .legs td, .legs :global(th) { text-align: left; padding: 0.15em 0.6em 0.15em 0; border-bottom: 1px solid var(--line); }
  .guide { border: 2px solid var(--accent); border-radius: 8px; padding: 0.5em 0.7em; margin: 0.4em 0; } .guide .big { font-size: 1.25em; font-weight: 600; }
  .turns { padding-left: 1.6em; max-height: 16em; overflow-y: auto; margin: 0.3em 0; } .turn { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; }
  :global(.here-dot) { width: 16px; height: 16px; border-radius: 50%; background: #1f6fd0; border: 3px solid #fff; box-shadow: 0 0 0 2px #1f6fd0; }
  .wrap { flex: 1; display: flex; min-width: 0; }
  .mapbox { flex: 1; min-width: 0; position: relative; display: flex; } .map { flex: 1; min-width: 0; }
  .basepick { position: absolute; top: 10px; left: 10px; width: auto; max-width: 14em; z-index: 2; box-shadow: 0 1px 4px #0004; }
  .hint { position: absolute; left: 50%; top: 50%; transform: translate(-50%, -50%); z-index: 2; max-width: 26em; padding: 0.8em 1em; border-radius: 8px;
    background: var(--panel); color: var(--ink); border: 1px solid var(--line); box-shadow: 0 2px 10px #0003; text-align: center; }
  .hint.quiet { top: 14px; transform: translateX(-50%); pointer-events: none; padding: 0.4em 0.8em; }
  .wrap { flex-wrap: wrap; } .made { margin: 0; color: var(--ink); } .made select { width: auto; }
  .onmap { display: inline-flex; gap: 0.25em; align-items: center; margin: 0; white-space: nowrap; color: var(--ink); } .onmap input { width: auto; margin: 0; }
  aside { width: 22em; overflow-y: auto; border-left: 1px solid var(--line); background: var(--panel); padding: 0.7em; display: flex; flex-direction: column; gap: 0.45em; }
  h3 { margin: 0.7em 0 0; border-top: 1px solid var(--line); padding-top: 0.6em; } h3:first-child { border: 0; margin-top: 0; padding-top: 0; }
  p { margin: 0; } .num { width: 1.5em; text-align: center; font-weight: 600; } .checks { display: grid; grid-template-columns: 1fr 1fr; } .checks label { margin: 0; color: var(--ink); }
  .file { border-bottom: 1px solid var(--line); padding: 0.25em 0; } .link { border: 0; background: none; text-align: left; color: var(--accent); padding: 0; } .jobbox { padding: 0.5em; }
  :global(.stop-dot) { width: 22px; height: 22px; border-radius: 50%; background: #d0281f; color: #fff; font: 600 12px/22px system-ui; text-align: center; border: 2px solid #fff; box-shadow: 0 0 0 1px #0008; cursor: grab; }
  @media (max-width: 700px) { .wrap { flex-direction: column; } aside { width: 100%; height: 50%; border-left: 0; border-top: 1px solid var(--line); } }
</style>
