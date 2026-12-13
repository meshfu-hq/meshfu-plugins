<script lang="ts">
  // The Elevation and maps for TAK plugin's pane: elevation files made for an area, map sources and map files, each
  // handed to the TAK devices connected to this server and taken back again, with where every piece of data came from.
  // (a plugin: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Hint from '../../lib/Hint.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const role = $derived(meshfu.me().role), admin = $derived(role === 'admin'), operator = $derived(admin || role === 'operator')
  // a date and a time the way this person set them in MeshFu; in a locked frame (high-security mode) the page has no such helper, so plain ones.
  // Two parts, each kept on one line, so that a narrow column breaks between them.
  const when = (t: number): [string, string] => {
    if (!t) return ['', '']
    if (meshfu.format?.date && meshfu.format?.time) return [meshfu.format.date(t), meshfu.format.time(t)]
    const iso = new Date(t * 1000).toISOString()
    return [iso.slice(0, 10), iso.slice(11, 16)]
  }
  const size = (n: number) => (n >= 1048576 ? `${(n / 1048576).toFixed(n >= 104857600 ? 0 : 1)} MB` : n >= 1024 ? `${Math.round(n / 1024)} KB` : `${n} B`)
  const arc = (n: number) => (n === 1 ? '1 arc second' : `${n} arc seconds`)

  let v = $state<any>(null), busy = $state(false)
  async function load() { const out = await attempt(() => api('/api/tak-terrain')); if (out) v = out }
  onMount(() => {
    load()
    const timer = setInterval(() => { if (document.visibilityState === 'visible' && (v?.running || !v)) load() }, 2000)
    const slow = setInterval(() => { if (document.visibilityState === 'visible') load() }, 60000)
    const off = meshfu.on?.('granted', () => load())
    return () => { clearInterval(timer); clearInterval(slow); off?.() }
  })
  // one change on the server; the answer is the whole view again
  async function act(fn: () => Promise<any>, done: string) {
    busy = true
    const out = await attempt(fn)
    busy = false
    if (out) { v = out; say(done) }
    return !!out
  }
  const setting = (body: object, done: string) => act(() => api('/api/tak-terrain', 'PUT', body), done)
  const hand = (kind: string, id = '') => act(() => api('/api/tak-terrain/hand', 'POST', { kind, id }), 'Shared. TAK devices find it in their list of the server\'s data packages.')
  const takeBack = (hash: string) => act(() => api('/api/tak-terrain/hand/' + hash, 'DELETE'), 'No longer shared.')

  // ---- elevation kept on this server
  const SOURCE: Record<string, string> = { upload: 'File added here', 'terrain-tiles': 'Terrain Tiles (AWS Open Data)', coverage: 'Terrain Tiles, kept by Coverage estimate', mixed: 'Several sources' }
  const squareSort = sorter<any>('tak-terrain-squares', {
    title: { label: 'Cell', get: (r: any) => r.name },
    arcsec: { label: 'Spacing', get: (r: any) => r.arcsec, kind: 'number' as const },
    source: { label: 'Source', get: (r: any) => SOURCE[r.source] || r.source },
    bytes: { label: 'Size', get: (r: any) => r.bytes, kind: 'number' as const },
    t: { label: 'Added', get: (r: any) => r.t, kind: 'time' as const },
  }, 'title')
  const squares = $derived(squareSort.sort(v?.squares || []))
  let pick = $state<HTMLInputElement>()
  async function addSquare() {
    const f = pick?.files?.[0]
    if (!f) { say('Choose an elevation file (.hgt) first.'); return }
    busy = true
    const r = await fetch('/api/tak-terrain/squares?name=' + encodeURIComponent(f.name), { method: 'PUT', credentials: 'same-origin', body: f }).catch(() => null)
    busy = false
    if (r?.ok) { v = await r.json(); if (pick) pick.value = ''; say('Elevation file added.') } else say((r && (await r.json().catch(() => ({}))).detail) || 'The file could not be sent.')
  }
  const removeSquare = (name: string) => act(() => api('/api/tak-terrain/squares/' + name, 'DELETE'), 'Removed.')

  // ---- the area of a new job: typed as four edges, or drawn on a grid of one-degree cells
  let box = $state({ south: '', west: '', north: '', east: '' }), level = $state(2), jobName = $state(''), finer = $state(false)
  let origin = $state({ lat: -2, lon: -2 }), svg = $state<SVGSVGElement>(), drag = $state<{ lat: number; lon: number } | null>(null)
  const N = 4                                           // the grid shows four by four degrees
  const num = (s: string) => (String(s).trim() === '' ? NaN : Number(s))
  const edges = $derived({ s: num(box.south), w: num(box.west), n: num(box.north), e: num(box.east) })
  const valid = $derived([edges.s, edges.w, edges.n, edges.e].every(Number.isFinite) && edges.s < edges.n && edges.w < edges.e && edges.s >= -90 && edges.n <= 90 && edges.w >= -180 && edges.e <= 180)
  const cellName = (lat: number, lon: number) => `${lat >= 0 ? 'N' : 'S'}${String(Math.abs(lat)).padStart(2, '0')} ${lon >= 0 ? 'E' : 'W'}${String(Math.abs(lon)).padStart(3, '0')}`
  const cells = $derived.by(() => {
    const out: { lat: number; lon: number }[] = []
    if (!valid) return out
    for (let la = Math.floor(edges.s); la < Math.ceil(edges.n) && out.length < 64; la++) for (let lo = Math.floor(edges.w); lo < Math.ceil(edges.e) && out.length < 64; lo++) out.push({ lat: la, lon: lo })
    return out
  })
  const most = $derived(v?.limits.cells || 4)
  const clampOrigin = (lat: number, lon: number) => ({ lat: Math.max(-90, Math.min(90 - N, lat)), lon: Math.max(-180, Math.min(180 - N, lon)) })
  function recenter() { if (valid) origin = clampOrigin(Math.floor((edges.s + edges.n) / 2) - 1, Math.floor((edges.w + edges.e) / 2) - 1) }
  const pan = (dlat: number, dlon: number) => (origin = clampOrigin(origin.lat + dlat, origin.lon + dlon))
  function place(e: PointerEvent) {
    const r = svg!.getBoundingClientRect()
    const x = Math.max(0, Math.min(1, (e.clientX - r.left) / r.width)), y = Math.max(0, Math.min(1, (e.clientY - r.top) / r.height))
    return { lat: origin.lat + (1 - y) * N, lon: origin.lon + x * N }
  }
  const two = (n: number) => String(Math.round(n * 100) / 100)
  function drawTo(p: { lat: number; lon: number }) {
    if (!drag) return
    box = { south: two(Math.min(drag.lat, p.lat)), north: two(Math.max(drag.lat, p.lat)), west: two(Math.min(drag.lon, p.lon)), east: two(Math.max(drag.lon, p.lon)) }
  }
  function down(e: PointerEvent) { if (!admin) return; drag = place(e); svg?.setPointerCapture(e.pointerId); e.preventDefault() }
  function move(e: PointerEvent) { if (drag) drawTo(place(e)) }
  function up(e: PointerEvent) {
    if (!drag) return
    const p = place(e)
    if (Math.abs(p.lat - drag.lat) < 0.02 && Math.abs(p.lon - drag.lon) < 0.02) {      // a tap: the whole cell under it
      const la = Math.min(89, Math.floor(p.lat)), lo = Math.min(179, Math.floor(p.lon))
      box = { south: String(la), north: String(la + 1), west: String(lo), east: String(lo + 1) }
    } else drawTo(p)
    drag = null
  }
  const gridCells = $derived(Array.from({ length: N * N }, (_, i) => ({ lat: origin.lat + N - 1 - Math.floor(i / N), lon: origin.lon + (i % N), x: i % N, y: Math.floor(i / N) })))
  const chosen = (c: { lat: number; lon: number }) => cells.some((k) => k.lat === c.lat && k.lon === c.lon)
  async function make() {
    if (!valid) { say('Enter the area first: south below north, west left of east.'); return }
    if (await act(() => api('/api/tak-terrain/jobs', 'POST', { box: { south: edges.s, west: edges.w, north: edges.n, east: edges.e }, level: +level, name: jobName.trim(), allow_finer: finer }), 'Started. The list below shows when it is done.')) jobName = ''
  }

  // ---- jobs
  const JOB: Record<string, string> = { waiting: 'Waiting', working: 'Running', done: 'Done', failed: 'Failed' }
  const jobState = (j: any) => (j.state === 'done' && j.error === 'some' ? 'Done, with cells missing' : j.state === 'done' && j.finer ? 'Done, finer than its data' : JOB[j.state] || j.state)
  const jobSource = (j: any) => SOURCE[j.source] || j.source || ''
  const every = (n: number) => (!n ? '' : n === 1 ? 'A height every arc second' : `A height every ${n} arc seconds`)
  const jobSort = sorter<any>('tak-terrain-jobs', {
    name: { label: 'Name', get: (r: any) => r.name },
    cells: { label: 'Cells', get: (r: any) => r.cells_text },
    level: { label: 'Level', get: (r: any) => r.level, kind: 'number' as const },
    source: { label: 'Source', get: (r: any) => `${jobSource(r)} ${String(r.source_arcsec || '').padStart(3, '0')}` },
    bytes: { label: 'Size', get: (r: any) => r.bytes || null, kind: 'number' as const },
    t: { label: 'Made', get: (r: any) => r.done_t || r.t, kind: 'time' as const },
    state: { label: 'State', get: jobState },
    handed: { label: 'On devices', get: (r: any) => !!r.handed, kind: 'flag' as const },
  }, 't')
  const jobs = $derived(jobSort.sort(v?.jobs || []))
  let open = $state('')
  const METHOD: Record<string, string> = { copy: 'Every height of the data is a post.', thin: 'Posts are heights of the data as they are; the others are left out.',
    interpolate: 'Posts were worked out between the heights of the data, which adds no detail.', nearest: 'Each post is the nearest height of the data, which adds no detail.' }
  const FAILED: Record<string, string> = { stopped: 'It was stopped before it finished.' }      // any other reason is a sentence the server wrote, translated as such
  const FROM: Record<string, string> = { upload: 'Its heights come from a file added on this server.', 'terrain-tiles': 'Its heights come from Terrain Tiles (AWS Open Data).',
    coverage: 'Its heights come from Terrain Tiles (AWS Open Data), as the Coverage estimate plugin keeps them on this server.' }
  const removeJob = (j: any) => { if (confirm(`Remove “${j.name}” and its package?`)) act(() => api('/api/tak-terrain/jobs/' + j.id, 'DELETE'), 'Removed.') }

  // ---- map sources
  const SRC_STATE: Record<string, string> = { sign_in: 'Not offered: its tiles need a MeshFu sign-in', enabled: 'Enabled', disabled: 'Disabled' }
  const SRC_KIND: Record<string, string> = { own: 'This server', third: 'Third party' }
  const srcSort = sorter<any>('tak-terrain-sources', {
    name: { label: 'Map', get: (r: any) => r.name },
    kind: { label: 'From', get: (r: any) => SRC_KIND[r.kind] || r.kind },
    tiles: { label: 'Tile address', get: (r: any) => r.tiles },
    zooms: { label: 'Zoom levels', get: (r: any) => r.maxzoom, kind: 'number' as const },
    state: { label: 'Map source', get: (r: any) => SRC_STATE[r.state] || r.state },
  }, 'name')
  const sources = $derived(srcSort.sort(v?.sources || []))
  const anySource = $derived((v?.sources || []).some((s: any) => s.state === 'enabled'))
  const toggle = (s: any) => setting({ maps: { [s.key]: s.state !== 'enabled' } }, s.state === 'enabled' ? 'Disabled.' : 'Enabled.')

  // ---- map files
  const PACK_STATE: Record<string, string> = { ok: 'A TAK app can open it', too_large: 'Too large to share', vector: 'No: vector tiles', columns: 'No: not laid out as a TAK app expects',
    empty: 'No: it holds no tiles', not_mbtiles: 'No: not an MBTiles file', no_tiles: 'No: it holds no table of tiles', unreadable: 'No: it could not be read' }
  const PACK_FROM: Record<string, string> = { plan: 'Plan and print export', layer: 'Map layer file' }
  const packSort = sorter<any>('tak-terrain-packs', {
    name: { label: 'File', get: (r: any) => r.name },
    from: { label: 'From', get: (r: any) => PACK_FROM[r.from] || r.from },
    format: { label: 'Format', get: (r: any) => `${r.kind} ${r.format}` },
    bytes: { label: 'Size', get: (r: any) => r.bytes, kind: 'number' as const },
    t: { label: 'Date', get: (r: any) => r.t, kind: 'time' as const },
    state: { label: 'For TAK', get: (r: any) => PACK_STATE[r.state] || r.state },
    handed: { label: 'On devices', get: (r: any) => !!r.handed, kind: 'flag' as const },
  }, 't')
  const packs = $derived(packSort.sort(v?.packs || []))
  const NOTE: Record<string, string> = { plan_off: 'The Plan and print plugin is disabled, so its map exports are not listed.', plan_failed: 'The map exports of Plan and print could not be listed.',
    layers_not_allowed: 'This plugin is not allowed to read this server\'s map layer files, so they are not listed.', layers_failed: 'This server\'s map layer files could not be listed.' }

  // ---- what the devices were handed
  const KIND: Record<string, string> = { job: 'Elevation files', maps: 'Map sources', pack: 'Map file' }
  const handSort = sorter<any>('tak-terrain-handed', {
    name: { label: 'Name', get: (r: any) => r.name },
    kind: { label: 'Kind', get: (r: any) => KIND[r.kind] || r.kind },
    size: { label: 'Size', get: (r: any) => r.size, kind: 'number' as const },
    t: { label: 'Shared', get: (r: any) => r.t, kind: 'time' as const },
    by: { label: 'By', get: (r: any) => r.by },
  }, 't')
  const handed = $derived(handSort.sort(v?.handed || []))
</script>

{#snippet stamp(t: number)}<span class="one">{when(t)[0]}</span> <span class="one">{when(t)[1]}</span>{/snippet}

<div class="page">
  <h2>Elevation and maps for TAK</h2>
  <p class="small soft">Makes elevation files for an area from public elevation data, and hands them, map sources and offline map files to the TAK devices connected to this server. Nothing is fetched, made or handed over until someone asks for it here.</p>
  {#if !v}<p class="soft">Loading…</p>
  {:else}
    {#if v.dark}<p class="note">MeshFu is dark: nothing is fetched from the internet. Elevation kept on this server can still be used.</p>{/if}

    <div class="card">
      <h3>Elevation files</h3>
      <p class="small soft">TAK apps read land heights from DTED files: one file for each cell of one degree by one degree. This plugin writes them itself, to the public specification MIL-PRF-89020B, from the elevation data below. They are not an official product, and no accuracy is claimed for them.</p>

      <h4>Elevation kept on this server</h4>
      <p class="small soft">One file for each one-degree cell, in the public HGT format of the SRTM survey: 3601 by 3601 heights (one every arc second, about 30 m) or 1201 by 1201 (one every 3 arc seconds, about 90 m). The file is named after its cell, such as N44W073.hgt.</p>
      {#if squares.length}
        <div class="narrow"><SortPick s={squareSort} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={squareSort} key="title" /><SortTh s={squareSort} key="arcsec" /><SortTh s={squareSort} key="source" /><SortTh s={squareSort} key="bytes" /><SortTh s={squareSort} key="t" />{#if admin}<th></th>{/if}</tr></thead>
          <tbody>{#each squares as s (s.name)}
            <tr>
              <td class="nw"><span class="lab">Cell</span><span translate="no">{s.title}</span></td>
              <td class="nw"><span class="lab">Spacing</span><span>{arc(s.arcsec)}</span></td>
              <td><span class="lab">Source</span><span>{SOURCE[s.source] || s.source}</span>{#if s.note}<span class="soft" translate="no">&nbsp;({s.note})</span>{/if}</td>
              <td class="nw"><span class="lab">Size</span><span translate="no">{size(s.bytes)}</span></td>
              <td><span class="lab">Added</span><span class="soft">{@render stamp(s.t)}</span></td>
              {#if admin}<td><button class="mini" onclick={() => removeSquare(s.name)} disabled={busy}>Remove</button></td>{/if}
            </tr>
          {/each}</tbody>
        </table></div>
      {:else}<p class="small soft">No elevation is kept here yet.</p>{/if}
      {#if v.can.coverage}<p class="small soft">For a cell with no file here, a job first uses the elevation the Coverage estimate plugin keeps on this server, if it has that cell. Nothing is fetched for it then.</p>{/if}
      {#if admin}
        <div class="row wrap gap"><input type="file" accept=".hgt,.gz,.zip" bind:this={pick} aria-label="Elevation file" style="width:auto; max-width:100%" /><button onclick={addSquare} disabled={busy}>Add elevation file</button>
          <Hint text="An .hgt file, as it is, gzipped (.hgt.gz) or zipped (.hgt.zip). Public sources of such files include the SRTM data of NASA and the U.S. Geological Survey. The file stays on this server; nothing is fetched." /></div>
        <h4>Online source</h4>
        <label class="tick"><input type="checkbox" checked={v.conf.fetch_elevation} disabled={busy} onchange={(e) => setting({ fetch_elevation: e.currentTarget.checked }, e.currentTarget.checked ? 'Enabled.' : 'Disabled.')} /> <span>Enable fetching elevation from Terrain Tiles (AWS Open Data)</span></label>
        <p class="small soft">When enabled, a job fetches the cells it needs and that are not kept here, once each, from s3.amazonaws.com: about 5 to 15 MB a cell. That public set has a height every arc second everywhere. Where its makers had only coarser surveys (beyond 60° north and 56° south, and the sea floor, which it gives as depths below zero), the heights were filled in from those.</p>
        <p class="small soft"><a href={v.elevation.terms} target="_blank" rel="noreferrer noopener">Terms of Terrain Tiles</a> · <a href={v.elevation.credits} target="_blank" rel="noreferrer noopener">The credit its sources ask for</a></p>
        <p class="small soft">That credit is put in every package made from Terrain Tiles.</p>
        {#if v.conf.fetch_elevation && !v.can.fetch}<p class="note small"><span>This plugin is not allowed to fetch from the internet, so nothing is fetched.</span>{#if meshfu.open} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>{/if}

        <h4>Make elevation files for an area</h4>
        <p class="small soft">{`Type the edges of the area in degrees, or draw it on the grid: each square is one cell, and a tap chooses a whole cell. One job makes at most ${most} cells.`}</p>
        <div class="area">
          <div class="edges">
            <label>North <input bind:value={box.north} oninput={recenter} inputmode="decimal" placeholder="45" /></label>
            <label>West <input bind:value={box.west} oninput={recenter} inputmode="decimal" placeholder="-73" /></label>
            <label>East <input bind:value={box.east} oninput={recenter} inputmode="decimal" placeholder="-72" /></label>
            <label>South <input bind:value={box.south} oninput={recenter} inputmode="decimal" placeholder="44" /></label>
          </div>
          <div class="gridbox">
            <!-- svelte-ignore a11y_no_static_element_interactions -->
            <svg bind:this={svg} viewBox={`0 0 ${N} ${N}`} class="grid" role="img" aria-label="Grid of one-degree cells" onpointerdown={down} onpointermove={move} onpointerup={up} onpointercancel={() => (drag = null)}>
              {#each gridCells as c (c.lat + ',' + c.lon)}
                <rect x={c.x} y={c.y} width="1" height="1" class:on={chosen(c)} />
                <text x={c.x + 0.5} y={c.y + 0.55} translate="no">{cellName(c.lat, c.lon)}</text>
              {/each}
              {#if valid}<rect class="sel" x={edges.w - origin.lon} y={origin.lat + N - edges.n} width={edges.e - edges.w} height={edges.n - edges.s} />{/if}
            </svg>
            <div class="row gap pan"><button class="mini" onclick={() => pan(0, -1)} aria-label="Move the grid west" title="Move the grid west">◀</button><button class="mini" onclick={() => pan(1, 0)} aria-label="Move the grid north" title="Move the grid north">▲</button>
              <button class="mini" onclick={() => pan(-1, 0)} aria-label="Move the grid south" title="Move the grid south">▼</button><button class="mini" onclick={() => pan(0, 1)} aria-label="Move the grid east" title="Move the grid east">▶</button></div>
          </div>
        </div>
        {#if valid}<p class="small" class:bad={cells.length > most}>{cells.length > most ? `This area covers ${cells.length} cells, more than one job can make. Choose a smaller area.` : cells.length === 1 ? `This area is in 1 cell: ${cellName(cells[0].lat, cells[0].lon)}.` : `This area covers ${cells.length} cells: ${cells.map((c) => cellName(c.lat, c.lon)).join(', ')}.`}</p>{/if}
        <div class="fields">
          <label>Level<Hint text="Level 2 has a post every arc second (about 30 m), level 1 every 3 arc seconds (about 90 m), level 0 every 30 arc seconds (about 900 m). Before it is packed, a cell is about 26 MB at level 2, 2.9 MB at level 1 and 34 KB at level 0." />
            <select bind:value={level}><option value={2}>Level 2 (about 30 m)</option><option value={1}>Level 1 (about 90 m)</option><option value={0}>Level 0 (about 900 m)</option></select></label>
          <label>Name<Hint text="What the package is called in the TAK app's list. Leave it empty to name it after its cells." />
            <input bind:value={jobName} maxlength="60" placeholder="Elevation N44 W073" /></label>
        </div>
        <label class="tick"><input type="checkbox" bind:checked={finer} /> <span>Allow a finer level than the data</span><Hint text="Data with a height every 3 arc seconds supports level 1, not level 2. With this enabled, level 2 is written all the same: its posts are worked out between the heights, which adds no detail, and the files and this page say so." /></label>
        <div class="row wrap" style="margin-top:0.6em"><button class="primary" onclick={make} disabled={busy || !!v.running || cells.length > most}>Make elevation files</button>{#if v.running}<span class="small soft">A job is running…</span>{/if}</div>
      {:else}<p class="small soft">An administrator adds elevation files and starts jobs.</p>{/if}

      <h4>Jobs</h4>
      {#if jobs.length}
        <div class="narrow"><SortPick s={jobSort} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={jobSort} key="name" /><SortTh s={jobSort} key="cells" /><SortTh s={jobSort} key="level" /><SortTh s={jobSort} key="source" /><SortTh s={jobSort} key="bytes" /><SortTh s={jobSort} key="t" /><SortTh s={jobSort} key="state" /><SortTh s={jobSort} key="handed" /><th></th></tr></thead>
          <tbody>{#each jobs as j (j.id)}
            <tr>
              <td class="name"><button class="link" translate="no" onclick={() => (open = open === j.id ? '' : j.id)} aria-expanded={open === j.id} title="Where its data came from">{j.name}</button></td>
              <td><span class="lab">Cells</span><span translate="no">{j.cells_text}</span></td>
              <td class="nw"><span class="lab">Level</span><span translate="no">{j.level}</span></td>
              <td class="src" class:none={!j.source}><span class="lab">Source</span><span>{jobSource(j)}</span>{#if j.source_arcsec}<br /><span class="soft">{every(j.source_arcsec)}</span>{/if}</td>
              <td class="nw" class:none={!j.bytes}><span class="lab">Size</span><span translate="no">{j.bytes ? size(j.bytes) : ''}</span></td>
              <td><span class="lab">Made</span><span class="soft">{@render stamp(j.done_t || j.t)}</span></td>
              <td><span class="lab">State</span><span class:bad={j.state === 'failed'} class:warn={j.finer || j.error === 'some'}>{jobState(j)}</span>{#if j.state === 'working' && j.step} <span class="soft" translate="no">{j.step === 'package' ? '' : j.step}</span>{/if}</td>
              <td><span class="lab">On devices</span><span class:yes={!!j.handed}>{j.handed ? 'Yes' : 'No'}</span></td>
              <td><div class="acts">
                {#if j.state === 'done'}<a class="btn mini" href={`/api/tak-terrain/jobs/${j.id}/file`} download={`${j.name}.zip`}>Download</a>
                  {#if operator}{#if j.handed}<button class="mini" onclick={() => takeBack(j.handed)} disabled={busy}>Stop sharing</button>{:else}<button class="mini" onclick={() => hand('job', j.id)} disabled={busy || j.too_large} title={j.too_large ? 'Too large to share' : undefined}>Share with TAK devices</button>{/if}{/if}{/if}
                {#if admin && j.id !== v.running}<button class="mini" onclick={() => removeJob(j)} disabled={busy}>Remove</button>{/if}
              </div></td>
            </tr>
            {#if open === j.id}
              <tr class="detail"><td colspan="9">
                {#if j.state === 'failed'}<p class="small bad">{FAILED[j.error] || j.error}</p>{/if}
                {#if j.too_large}<p class="small bad">{`This package is larger than the ${v.limits.door_mb} MB MeshFu keeps for TAK devices in one file. Make fewer cells in one job, or a coarser level.`}</p>{/if}
                {#each j.cells as c (c.title)}
                  <p class="small"><b translate="no">{c.title}</b>
                    {#if c.state === 'made'}<span>{FROM[c.source] || ''}</span> <span>{c.source_arcsec === 1 ? 'The data has a height every arc second.' : `The data has a height every ${c.source_arcsec} arc seconds.`}</span>
                      <span>{`The file has a post every ${c.lat_arcsec}″ of latitude and every ${c.lon_arcsec}″ of longitude (″ is an arc second).`}</span> <span>{METHOD[c.method] || ''}</span>
                      {#if c.finer} <span class="bad">This level is finer than its data.</span>{/if}
                      {#if c.voids} <span>{c.voids === 1 ? `1 of ${c.posts} posts is unknown.` : `${c.voids} of ${c.posts} posts are unknown.`}</span>{/if}
                      {#if c.beyond_survey} <span>This cell is beyond the area the 1 arc-second survey covered, so its heights may come from a coarser one.</span>{/if}
                      <span class="soft" translate="no">{c.file} · {c.min} to {c.max} m</span>
                    {:else if c.state === 'failed'}<span class="bad">{FAILED[c.why] || c.why}</span>
                    {:else}<span class="soft">Not made yet.</span>{/if}</p>
                {/each}
              </td></tr>
            {/if}
          {/each}</tbody>
        </table></div>
      {:else}<p class="small soft">No elevation files have been made yet.</p>{/if}
      <p class="small soft">A package is a TAK data package: on import, ATAK moves each file into its DTED folder by itself (read in ATAK's public source; not tried on a device here, and iTAK and WinTAK publish no source to read). If an app does not import it, download the package, unzip it, and copy its DTED folder into the app's own folder (in ATAK: atak/DTED).</p>
    </div>

    <div class="card">
      <h3>Map sources</h3>
      <p class="small soft">A map source is a small file that tells a TAK app where to fetch a map's tiles (the “custom map source” format of Mobile Atlas Creator, which TAK apps read). The app then fetches the tiles itself, with no sign-in.</p>
      <div class="narrow"><SortPick s={srcSort} /></div>
      <div class="scroll"><table class="small">
        <thead><tr><SortTh s={srcSort} key="name" /><SortTh s={srcSort} key="kind" /><SortTh s={srcSort} key="tiles" /><SortTh s={srcSort} key="zooms" /><SortTh s={srcSort} key="state" /><th></th></tr></thead>
        <tbody>{#each sources as s (s.key)}
          <tr>
            <td class="name"><span translate="no">{s.name}</span></td>
            <td class="nw"><span class="lab">From</span><span>{SRC_KIND[s.kind] || s.kind}</span></td>
            <td class="wide"><span class="lab">Tile address</span><span translate="no" class="soft">{s.tiles}</span></td>
            <td class="nw"><span class="lab">Zoom levels</span><span translate="no">{s.minzoom}–{s.maxzoom}</span></td>
            <td><span class="lab">Map source</span><span class:yes={s.state === 'enabled'}>{SRC_STATE[s.state] || s.state}</span></td>
            <td><div class="acts">{#if s.kind === 'third'}
              {#if admin}<button class="mini" onclick={() => toggle(s)} disabled={busy}>{s.state === 'enabled' ? 'Disable' : 'Enable'}</button>{/if}
              {#if s.state === 'enabled'}<a class="btn mini" href={`/api/tak-terrain/maps/${s.key}/file`} download>Download</a>{/if}
              <a class="small" href={s.terms} target="_blank" rel="noreferrer noopener">Terms</a>{/if}</div></td>
          </tr>
        {/each}</tbody>
      </table></div>
      {#if !v.can.maps}<p class="note small"><span>This plugin is not allowed to list this server's map layers, so they are not shown here.</span>{#if admin && meshfu.open} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>{/if}
      <p class="small soft">This server's own map layers get no map source: MeshFu hands out their tiles only to someone signed in, and a TAK app cannot sign in to MeshFu. Offline map files, below, need no sign-in.</p>
      <p class="small soft">The third-party maps are those of the U.S. Geological Survey, whose terms put no restriction on their use. When one is enabled, MeshFu fetches nothing: each TAK app that imports the map source fetches tiles from the Survey's server, over the internet.</p>
      <div class="row wrap gap">
        {#if operator}{#if v.maps_handed}<button onclick={() => takeBack(v.maps_handed)} disabled={busy}>Stop sharing the map sources</button>{/if}
          <button onclick={() => hand('maps')} disabled={busy || !anySource}>{v.maps_handed ? 'Share again' : 'Share the enabled map sources with TAK devices'}</button>{/if}
        {#if anySource}<a class="btn" href="/api/tak-terrain/maps/file" download="Map sources from MeshFu.zip">Download as a data package</a>{/if}
      </div>
    </div>

    <div class="card">
      <h3>Offline map files</h3>
      <p class="small soft">Map files this server has made or holds that a TAK app opens as they are: MBTiles files of picture tiles, and GeoPackage files with tiles. Files of vector tiles are listed but not shared: this plugin shares maps made of pictures only.</p>
      {#if packs.length}
        <div class="narrow"><SortPick s={packSort} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={packSort} key="name" /><SortTh s={packSort} key="from" /><SortTh s={packSort} key="format" /><SortTh s={packSort} key="bytes" /><SortTh s={packSort} key="t" /><SortTh s={packSort} key="state" /><SortTh s={packSort} key="handed" /><th></th></tr></thead>
          <tbody>{#each packs as p (p.id)}
            <tr>
              <td class="wide"><span translate="no">{p.name}</span></td>
              <td><span class="lab">From</span><span>{PACK_FROM[p.from] || p.from}</span></td>
              <td class="nw"><span class="lab">Format</span><span translate="no">{p.kind === 'gpkg' ? 'GeoPackage' : 'MBTiles'} {p.format}{p.zooms ? `, z${p.zooms}` : ''}</span></td>
              <td class="nw"><span class="lab">Size</span><span translate="no">{size(p.bytes)}</span></td>
              <td><span class="lab">Date</span><span class="soft">{@render stamp(p.t)}</span></td>
              <td><span class="lab">For TAK</span><span class:yes={p.state === 'ok'} class:bad={p.state === 'too_large'}>{PACK_STATE[p.state] || p.state}</span></td>
              <td><span class="lab">On devices</span><span class:yes={!!p.handed}>{p.handed ? 'Yes' : 'No'}</span></td>
              <td><div class="acts">{#if operator}{#if p.handed}<button class="mini" onclick={() => takeBack(p.handed)} disabled={busy}>Stop sharing</button>{:else if p.state === 'ok'}<button class="mini" onclick={() => hand('pack', p.id)} disabled={busy}>Share with TAK devices</button>{/if}{/if}</div></td>
            </tr>
          {/each}</tbody>
        </table></div>
      {:else}<p class="small soft">No map file was found.</p>{/if}
      {#each v.pack_notes as n (n)}<p class="note small"><span>{NOTE[n] || n}</span>{#if n === 'layers_not_allowed' && admin && meshfu.open} <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button>{/if}</p>{/each}
      <p class="small soft">{`MeshFu keeps at most ${v.limits.door_mb} MB for TAK devices in one file, so a larger map file cannot be shared here: copy it to the device another way. The maps MeshFu has only as single stored tiles are not files and are not listed.`}</p>
    </div>

    <div class="card">
      <h3>Shared with TAK devices</h3>
      <p class="small soft">What this plugin shares with the devices now. They find it in their app's list of the server's data packages. “Stop sharing” removes a file from that list; what a device has already imported stays on that device. MeshFu removes shared files after a while: share one again if a device no longer lists it.</p>
      {#if handed.length}
        <div class="narrow"><SortPick s={handSort} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={handSort} key="name" /><SortTh s={handSort} key="kind" /><SortTh s={handSort} key="size" /><SortTh s={handSort} key="t" /><SortTh s={handSort} key="by" />{#if operator}<th></th>{/if}</tr></thead>
          <tbody>{#each handed as h (h.hash)}
            <tr>
              <td class="wide"><span translate="no">{h.name}</span></td>
              <td><span class="lab">Kind</span><span>{KIND[h.kind] || h.kind}</span></td>
              <td class="nw"><span class="lab">Size</span><span translate="no">{size(h.size)}</span></td>
              <td><span class="lab">Shared</span><span class="soft">{@render stamp(h.t)}</span></td>
              <td class:none={!h.by}><span class="lab">By</span><span translate="no">{h.by}</span></td>
              {#if operator}<td><div class="acts"><button class="mini" onclick={() => takeBack(h.hash)} disabled={busy}>Stop sharing</button></div></td>{/if}
            </tr>
          {/each}</tbody>
        </table></div>
      {:else}<p class="small soft">Nothing is shared with TAK devices now.</p>{/if}
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; min-width: 0; max-width: 72em; } .wrap { flex-wrap: wrap; } .gap { gap: 0.5em; }
  h4 { margin: 1em 0 0.3em; font-size: 1em; }
  .note { margin: 0.4em 0; padding: 0.4em 0.6em; border-left: 3px solid var(--accent); background: var(--bg); color: var(--ink); }
  .tick { display: flex; flex-wrap: wrap; gap: 0.35em; align-items: center; margin: 0.4em 0 0; color: var(--ink); } .tick input { width: auto; margin: 0; }
  select, input { max-width: 100%; }
  .area { display: flex; flex-wrap: wrap; gap: 0.8em 1.5em; align-items: flex-start; }
  .edges { display: grid; grid-template-columns: repeat(3, minmax(0, 6.5em)); gap: 0.3em 0.5em; }
  .edges label { margin: 0; min-width: 0; } .edges input { width: 100%; min-width: 0; }
  .edges label:nth-child(1) { grid-column: 2; } .edges label:nth-child(2) { grid-column: 1; grid-row: 2; } .edges label:nth-child(3) { grid-column: 3; grid-row: 2; } .edges label:nth-child(4) { grid-column: 2; grid-row: 3; }
  .gridbox { width: min(100%, 19em); }
  .grid { display: block; width: 100%; aspect-ratio: 1; border: 1px solid var(--line); border-radius: 6px; background: var(--panel); touch-action: none; cursor: crosshair; user-select: none; }
  .grid rect { fill: transparent; stroke: var(--line); stroke-width: 0.012; } .grid rect.on { fill: var(--accent); fill-opacity: 0.18; }
  .grid rect.sel { fill: var(--accent); fill-opacity: 0.25; stroke: var(--accent); stroke-width: 0.03; pointer-events: none; }
  .grid text { font-size: 0.15px; fill: var(--soft); text-anchor: middle; pointer-events: none; }
  .pan { justify-content: center; margin-top: 0.3em; }
  .fields { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 15em), 1fr)); gap: 0.6em 1em; margin-top: 0.4em; }
  .fields label { display: flex; flex-wrap: wrap; align-items: center; margin: 0; min-width: 0; } .fields select, .fields input { width: 100%; min-width: 0; margin-top: 0.2em; }
  .scroll { overflow-x: auto; max-height: 60vh; overflow-y: auto; margin-top: 0.5em; }
  table { width: 100%; border-collapse: collapse; } td.nw { white-space: nowrap; } td.wide { min-width: 9em; overflow-wrap: anywhere; } td.name { min-width: 7em; } .one { white-space: nowrap; }
  .lab, .narrow { display: none; }
  table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); }
  tr.detail td { white-space: normal; background: var(--bg); padding: 0.4em 0.6em; } tr.detail p { margin: 0.2em 0; overflow-wrap: anywhere; }
  .acts { display: flex; flex-wrap: wrap; gap: 0.3em; align-items: center; min-width: 7em; } .acts button, .acts a { white-space: nowrap; }
  .bad { color: var(--bad); } .yes { color: var(--ok); } .warn { color: var(--accent); }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; cursor: pointer; white-space: normal; overflow-wrap: break-word; }
  a.btn { display: inline-block; padding: 0.35em 0.8em; border: 1px solid var(--line); border-radius: 6px; color: var(--ink); background: var(--panel); text-decoration: none; }
  a.btn.mini { padding: 0.2em 0.6em; font-size: 0.92em; }
  @media (max-width: 640px) {
    .narrow { display: block; margin-top: 0.5em; } .scroll { overflow: visible; max-height: none; }
    table, tbody, tr, td { display: block; white-space: normal; } thead { display: none; }
    tr { padding: 0.45em 0; border-bottom: 1px solid var(--line); } td, td.wide, td.name, td.src { border: 0; padding: 0.1em 0.3em; min-width: 0; overflow-wrap: anywhere; } td.none { display: none; }
    .lab { display: inline; color: var(--soft); margin-right: 0.5em; } .acts { margin-top: 0.2em; } td.nw { white-space: normal; }
  }
</style>
