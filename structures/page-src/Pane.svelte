<script lang="ts">
  // The Places pane: emergency numbers near this server (or a town), what is on this server and where it came from,
  // and, for an administrator, getting place files, bringing in a list, and the USGS structures.
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import AreaPick from '../../lib/AreaPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  const err = (e: any) => e?.message || String(e)
  const admin = meshfu.me().role === 'admin'
  const metric = meshfu.prefs?.().units === 'metric'
  const lang = meshfu.prefs?.().lang || undefined
  const count = (n: number) => n.toLocaleString(lang)
  const dist = (m: number) => (meshfu.format?.dist ? meshfu.format.dist(m) : (m / 1000).toFixed(1) + ' km')

  let data = $state<any>(null)
  let timer: any = null
  const running = () => (data?.job && ['downloading', 'unpacking', 'reading'].includes(data.job.step)) || data?.files_job?.step === 'downloading' || data?.fema?.job?.step === 'fetching'
  async function load() {
    try { data = await api('/api/structures') } catch (e: any) { say(err(e)) }
    clearTimeout(timer)
    if (running()) timer = setTimeout(load, 2000)
  }

  // FEMA's shelter locations fetched again, only when an administrator asks (where shelters can be, never whether open)
  async function femaRefresh() {
    try { await api('/api/structures/fema-shelters/refresh', 'POST'); load() } catch (e: any) { say(err(e)) }
  }

  async function setOverture(on: boolean) {
    try { await api('/api/structures/settings', 'POST', { overture: on }); load() } catch (e: any) { say(err(e)) }
  }

  // ---- emergency numbers
  const ranges = metric ? [10, 25, 50, 100] : [5, 10, 25, 50]
  let range = $state(25), town = $state<any>(null), useTown = $state(false)
  let near = $state<any>(null), nearError = $state(''), finding = $state(false)
  let townQ = $state(''), towns = $state<any[] | null>(null), townError = $state('')
  async function loadNumbers() {
    nearError = ''
    finding = true
    const km = metric ? range : range * 1.609344
    const at = useTown && town ? `&lat=${town.lat}&lon=${town.lon}` : ''
    try { near = await api(`/api/structures/numbers?km=${km.toFixed(1)}${at}`) } catch (e: any) {
      near = null
      if (!useTown && town) { useTown = true; finding = false; return loadNumbers() }    // this server's position isn't known: the town kept
      nearError = err(e)
    }
    finding = false
  }
  async function findTown() {
    townError = ''
    if (townQ.trim().length < 2) return
    try { towns = (await api('/api/structures/towns?q=' + encodeURIComponent(townQ.trim()))).towns } catch (e: any) { towns = null; townError = err(e) }
  }
  async function chooseTown(t: any) {
    town = { name: t.admin ? `${t.name}, ${t.admin}` : t.name, lat: t.lat, lon: t.lon }
    useTown = true
    towns = null
    townQ = ''
    try { await meshfu.store.set('town', town) } catch { /* kept for this visit only */ }
    loadNumbers()
  }
  const numberSort = sorter<any>('places-numbers', {
    name: { label: 'Name', get: (p) => p.name },
    kind: { label: 'Kind', get: (p) => p.label },
    phone: { label: 'Phone', get: (p) => p.phones?.[0]?.phone },
    distance: { label: 'Distance', get: (p) => p.metres, kind: 'number' },
  }, 'distance')
  const tel = (p: string) => 'tel:' + p.split(/x|ext/i)[0].replace(/[^\d+]/g, '')
  const whence = (s: any) => (s.as_of ? `${s.name}, ${s.as_of}` : s.name)

  // ---- what is on this server
  const rows = $derived([
    ...(data?.states || []).map((s: any) => ({ id: 'usgs:' + s.name, name: s.name, what: 'USGS structures', points: s.points, phones: null, date: s.published || '',
      sources: [{ name: 'USGS National Structures Dataset', as_of: s.published, licence: 'Public domain (U.S. Government work)' }], usgs: s })),
    ...(data?.sets || []).map((s: any) => ({ id: s.id, name: s.name, what: s.origin === 'file' ? 'Place file' : s.origin === 'cms' ? 'CMS hospital list' : 'Your list',
      points: s.points, phones: s.phones, date: s.built || '', sources: s.sources, set: s })),
    ...(data?.lands || []).map((f: any) => ({ id: 'lands:' + f.key, name: f.area, what: 'Public lands', points: f.areas ?? null, phones: null, date: f.built || '',
      sources: [{ name: f.name, as_of: f.as_of, licence: f.licence }], lands: f })),
  ])
  const hereSort = sorter<any>('places-here', {
    name: { label: 'Name', get: (r) => r.name },
    what: { label: 'What', get: (r) => r.what },
    points: { label: 'Places', get: (r) => r.points, kind: 'number' },
    phones: { label: 'With a phone', get: (r) => r.phones, kind: 'number' },
    date: { label: 'Date', get: (r) => r.date },
  }, 'name')
  const odbl = $derived(rows.some((r: any) => (r.sources || []).some((s: any) => /odbl/i.test(s.licence || ''))))
  async function removeRow(r: any) {
    if (!confirm(`Remove ${r.name} from this server?`)) return
    try {
      if (r.usgs) await api('/api/structures/' + encodeURIComponent(r.name), 'DELETE')
      else if (r.lands) await api('/api/structures/lands?key=' + encodeURIComponent(r.lands.key), 'DELETE')
      else await api('/api/structures/sets?id=' + encodeURIComponent(r.id), 'DELETE')
      load()
    } catch (e: any) { say(err(e)) }
  }

  // ---- getting place files (administrators)
  let files = $state<any[] | null>(null), filesError = $state(''), pickFile = $state(''), asking = $state(false)
  async function askFiles() {
    filesError = ''
    asking = true
    try { files = (await api('/api/structures/files')).files } catch (e: any) { files = null; filesError = err(e) }
    asking = false
  }
  // the files offered, for the searchable list: grouped by country (the first two letters of a code such as US-VT)
  // a state's public lands file (PAD-US) is listed beside its place file
  const fileItems = $derived((files || []).map((f: any) => ({ key: f.file, name: f.kind === 'lands' ? `${f.area}: public lands` : f.area, country: String(f.code || 'US').slice(0, 2), note: mb(f.bytes || 0) })))
  async function getFile() {
    try { await api('/api/structures/files/get', 'POST', { file: pickFile }); load() } catch (e: any) { say(err(e)) }
  }
  async function send(path: string, f: File) {
    const r = await fetch(path, { method: 'PUT', credentials: 'same-origin', body: f })
    const out = await r.json().catch(() => ({}))
    if (!r.ok) throw new Error(out.detail || r.statusText)
    return out
  }
  let placeInput = $state<HTMLInputElement>(), addingFile = $state(false)
  async function addPlaceFile() {
    const f = placeInput?.files?.[0]
    if (!f) return
    addingFile = true
    try { const out = await send('/api/structures/places?name=' + encodeURIComponent(f.name), f); say(`${count(out.points)} places added.`); if (placeInput) placeInput.value = ''; load() } catch (e: any) { say(err(e)) }
    addingFile = false
  }
  let landsInput = $state<HTMLInputElement>(), addingLands = $state(false)
  async function addLandsFile() {
    const f = landsInput?.files?.[0]
    if (!f) return
    addingLands = true
    try { const out = await send('/api/structures/lands?name=' + encodeURIComponent(f.name), f); say(`Public lands added: ${out.area}.`); if (landsInput) landsInput.value = ''; load() } catch (e: any) { say(err(e)) }
    addingLands = false
  }
  let listInput = $state<HTMLInputElement>(), listName = $state(''), addingList = $state(false), report = $state<any>(null)
  async function addList() {
    const f = listInput?.files?.[0]
    if (!f) return
    addingList = true
    report = null
    try {
      const out = await send('/api/structures/list?name=' + encodeURIComponent(listName.trim() || f.name.replace(/\.csv$/i, '')), f)
      report = out.report
      if (listInput) listInput.value = ''
      load()
    } catch (e: any) { say(err(e)) }
    addingList = false
  }

  // ---- the USGS structures (administrators)
  let offered = $state<any[] | null>(null), offerError = $state(''), pick = $state(''), outlines = $state(false)
  let gpkgInput = $state<HTMLInputElement>(), gpkgState = $state(''), busy = $state(false)
  async function loadOffered() {
    offerError = ''
    try { offered = (await api('/api/structures/offered')).offered } catch (e: any) { offerError = err(e) }
  }
  const mb = (n: number) => (n >= 1073741824 ? (n / 1073741824).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1048576)) + ' MB')
  const chosen = $derived(offered?.find((o) => o.state === pick))
  async function getState() {
    try { await api('/api/structures/get', 'POST', { state: pick, outlines }); load() } catch (e: any) { say(err(e)) }
  }
  async function stateFromFile() {
    const f = gpkgInput?.files?.[0]
    if (!f || !gpkgState.trim()) return
    busy = true
    try { await send(`/api/structures/file?state=${encodeURIComponent(gpkgState.trim())}&outlines=${outlines}`, f); say('Added.'); if (gpkgInput) gpkgInput.value = ''; load() } catch (e: any) { say(err(e)) }
    busy = false
  }
  // a fetch's line, one whole sentence
  function jobText(j: any) {
    if (j.step === 'downloading') return j.total ? `${j.state}: Fetching ${Math.round((100 * j.done) / j.total)}% of ${mb(j.total)}` : `${j.state}: Fetching…`
    if (j.step === 'unpacking') return `${j.state}: Unpacking…`
    if (j.step === 'reading') return `${j.state}: Reading…`
    if (j.step === 'failed') return j.error ? `${j.state}: Failed (${j.error})` : `${j.state}: Failed`
    return `${j.state}: ${j.step}…`
  }
  function fileJobText(j: any) {
    if (j.step === 'downloading') return j.total ? `${j.file}: Fetching ${Math.round((100 * j.done) / j.total)}% of ${mb(j.total)}` : `${j.file}: Fetching…`
    if (j.step === 'failed') return j.error ? `${j.file}: Failed (${j.error})` : `${j.file}: Failed`
    return ''
  }


  // ---- how each feature type is shown: every kind, and each USGS feature code (which wins over its kind); hidden ones
  // are not sent to the map or the lists at all. Everyone sees the list; an administrator changes it.
  let ftypes = $state<any[] | null>(null), ftQuery = $state(''), ftHere = $state(true)
  async function loadTypes() { try { ftypes = (await api('/api/structures/feature-types')).rows } catch (e: any) { say(err(e)) } }
  async function setType(key: string, body: any) {
    try { ftypes = (await api('/api/structures/feature-types', 'PUT', { key, ...body })).rows } catch (e: any) { say(err(e)) }
  }
  // each kind of place has an icon of its own to begin with. Whether places are drawn as icons or as dots is each
  // person's own choice, kept on their device (MeshFu's map does the drawing; an older MeshFu has no such choice)
  const canChooseIcons = typeof meshfu.map?.useIcons === 'function'
  let asIcons = $state(canChooseIcons ? meshfu.map.icons() : true)
  function showAs(icons: boolean) { asIcons = icons; meshfu.map.useIcons(icons) }
  // a few icons to start from; any single emoji or symbol can be typed instead
  const ICONS = ['🪦', '⛪', '🏫', '🏥', '🚒', '🚓', '⛺', '🏛️', '⚡', '💧', '🌲', '⛽', '⭐', '❗']
  const oneIcon = (s: string) => {
    const v = s.trim()
    if (!v) return true
    try { return [...new (Intl as any).Segmenter(undefined, { granularity: 'grapheme' }).segment(v)].length === 1 && !/[A-Za-z0-9]/.test(v) } catch { return [...v].length <= 2 }
  }
  function typeIcon(r: any, v: string) {
    if (!oneIcon(v)) { say('An icon is one emoji or symbol.'); return }
    setType(r.key, { icon: v.trim() })
  }
  const typeSort = sorter<any>('places-feature-types', {
    label: { label: 'Type', get: (r) => r.label },
    source: { label: 'Dataset', get: (r) => (r.level === 'usgs' ? 'USGS structures' : 'Every source') },
    code: { label: 'Code', get: (r) => r.code },
    layer: { label: 'Layer', get: (r) => r.layer },
    count: { label: 'Here', get: (r) => r.count, kind: 'number' },
    shown: { label: 'Shown', get: (r) => !r.style?.hidden, kind: 'flag' },
    color: { label: 'Color', get: (r) => r.style?.color || r.default_color },
    icon: { label: 'Icon', get: (r) => r.style?.icon || r.default_icon || '' },
  }, 'label')
  const typeRows = $derived((ftypes || []).filter((r: any) => (!ftHere || r.count > 0 || r.style?.hidden || r.style?.color || r.style?.icon)
    && (!ftQuery.trim() || `${r.label} ${r.code} ${r.layer}`.toLowerCase().includes(ftQuery.trim().toLowerCase()))))

  onMount(async () => {
    await load()
    loadTypes()
    try { const t = await meshfu.store.get('town'); if (t && isFinite(t.lat)) { town = t; useTown = !data?.can?.location } } catch { /* none kept */ }
    if (data?.can?.location || town) loadNumbers()
    if (admin && !data?.dark) loadOffered()
  })
  onDestroy(() => clearTimeout(timer))
</script>

<div class="page">
  <h2>Places</h2>
  <p class="small soft">Police, fire, hospitals, clinics, pharmacies, shelters, schools, groceries, fuel, drinking water, libraries, dams, power plants, public lands and more, with phone numbers where a source has them. Choose the layers to show under Layers on the map. Once the places are on this server, they work offline.</p>

  <div class="card">
    <h3>Emergency numbers</h3>
    <p class="small soft">Police, fire, ambulance, hospitals, urgent care and clinics that have a phone number, nearest first. In an emergency, call 911.</p>
    <div class="row wrap">
      {#if data?.can?.location}
        <label class="tick"><input type="radio" name="near" checked={!useTown} onchange={() => { useTown = false; loadNumbers() }} /> Close to this server</label>
      {/if}
      {#if town}
        <label class="tick"><input type="radio" name="near" checked={useTown} onchange={() => { useTown = true; loadNumbers() }} /> <span>{`Close to ${town.name}`}</span></label>
      {/if}
      <select bind:value={range} onchange={loadNumbers} aria-label="Distance">
        {#each ranges as r (r)}<option value={r}>{metric ? `Within ${r} km` : `Within ${r} miles`}</option>{/each}
      </select>
    </div>
    <div class="row wrap">
      <input placeholder="Municipality" bind:value={townQ} onkeydown={(e) => { if (e.key === 'Enter') findTown() }} style="max-width:14em" aria-label="Municipality" />
      <button onclick={findTown} disabled={townQ.trim().length < 2}>Find a municipality</button>
    </div>
    {#if townError}<p class="small bad">{townError}</p>{/if}
    {#if towns}
      {#if towns.length}
        <div class="row wrap">{#each towns as t (t.name + t.admin + t.lat)}<button class="mini" onclick={() => chooseTown(t)}>{t.admin ? `${t.name}, ${t.admin}` : t.name}</button>{/each}</div>
      {:else}<p class="small soft">No municipality by that name here.</p>{/if}
    {/if}

    {#if finding}<p class="small soft">Looking…</p>
    {:else if nearError}<p class="small bad">{nearError}</p>
    {:else if near && !near.places.length}<p class="small soft"><span>No places with a phone number within that distance.</span> <span>{admin ? 'Add a place file or your own list below.' : 'An administrator can add place files.'}</span></p>
    {:else if near}
      <table>
        <thead><tr><SortTh s={numberSort} key="name" /><SortTh s={numberSort} key="kind" /><SortTh s={numberSort} key="phone" /><SortTh s={numberSort} key="distance" /><th></th></tr></thead>
        <tbody>
          {#each numberSort.sort(near.places) as p, i (i)}
            <tr>
              <td><div>{p.name}</div>{#if p.address}<div class="small soft">{p.address}</div>{/if}</td>
              <td><div>{p.label}</div>{#if p.er}<div class="small">Emergency department</div>{/if}</td>
              <td>{#each p.phones as ph (ph.phone)}<div><a href={tel(ph.phone)}>{ph.phone}</a> <span class="small soft">{whence(ph)}</span></div>{/each}</td>
              <td class="nowrap">{#if p.approx}<span title="Shown at its municipality: the exact spot is not known">≈ </span>{/if}{dist(p.metres)}</td>
              <td><button class="mini" onclick={() => meshfu.map.focus({ lat: p.lat, lon: p.lon, name: p.name })}>Map</button></td>
            </tr>
          {/each}
        </tbody>
      </table>
    {:else if !data?.can?.location && !town}
      <p class="small soft">Find a municipality to list the numbers near it.</p>
    {/if}
    {#if !data?.can?.location && admin}
      <p class="small soft">To list the numbers near this server's own position, allow Places to read it. <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button></p>
    {/if}
  </div>

  <div class="card">
    <h3>On this server</h3>
    {#if rows.length}
      <table>
        <thead><tr><SortTh s={hereSort} key="name" /><SortTh s={hereSort} key="what" /><SortTh s={hereSort} key="points" /><SortTh s={hereSort} key="phones" /><SortTh s={hereSort} key="date" />{#if admin}<th></th>{/if}</tr></thead>
        <tbody>
          {#each hereSort.sort(rows) as r (r.id)}
            <tr>
              <td><div>{r.name}</div>{#each r.sources as s (s.name)}<div class="small soft"><span>{whence(s)}</span>{#if s.licence}{' · '}<span>{s.licence}</span>{/if}</div>{/each}</td>
              <td>{r.what}</td><td>{count(r.points)}</td><td>{r.phones == null ? '–' : count(r.phones)}</td><td class="nowrap">{r.date}</td>
              {#if admin}<td><button class="mini" onclick={() => removeRow(r)}>Remove</button></td>{/if}
            </tr>
          {/each}
        </tbody>
      </table>
      {#if odbl}<p class="small soft">OpenStreetMap data © OpenStreetMap contributors, available under the Open Database License (ODbL 1.0).</p>{/if}
    {:else}
      <p class="small soft">No places yet.</p>
    {/if}
    {#if data?.job && data.job.step !== 'done'}<p class="small {data.job.step === 'failed' ? 'bad' : ''}">{jobText(data.job)}</p>{/if}
    {#if data?.files_job && fileJobText(data.files_job)}<p class="small {data.files_job.step === 'failed' ? 'bad' : ''}">{fileJobText(data.files_job)}</p>{/if}
    {#if data?.has_overture}
      <!-- Overture's places: many shops and services with phone numbers, checked less often by people; off until chosen -->
      <label class="row small" style="margin-top:0.6em"><input type="checkbox" style="width:auto" checked={!!data.settings?.overture} disabled={!admin}
        onchange={(e) => setOverture(e.currentTarget.checked)} /> Use Overture's places (shops, pharmacies, clinics and more, with phone numbers)</label>
      <p class="small soft">Only the places Overture is most sure of are in the place files. They keep Overture's licences (CDLA-Permissive-2.0, Apache-2.0 or CC0-1.0) and hold no OpenStreetMap data.</p>
    {/if}
    {#if data?.can?.gauges}<p class="small soft">Stream gauges show their latest water level and flow when MeshFu is online.</p>
    {:else}<p class="small soft"><span>Stream gauges show their latest readings only when Places may reach the gauge services.</span> <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button></p>{/if}

    <h4>Shelters</h4>
    <p class="small soft">Shelters are the places FEMA lists as ones that can be opened as shelters. Unknown status, may not be open.</p>
    {#each data?.fema?.areas || [] as a (a.set)}<div class="small">{a.as_of ? `${a.area}: shelter list from ${a.as_of}` : `${a.area}: no shelter list yet`}</div>{/each}
    {#if admin && data?.fema?.areas?.length}
      {#if !data.can?.fema}<p class="small soft"><span>Getting the latest list from FEMA needs Places to reach gis.fema.gov.</span> <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button></p>
      {:else if data.dark}<p class="small soft">MeshFu is dark, so FEMA isn't asked.</p>
      {:else}<p><button class="mini" onclick={femaRefresh} disabled={data.fema.job.step === 'fetching'}>{data.fema.job.step === 'fetching' ? 'Fetching the list from FEMA…' : 'Get the latest shelter list from FEMA'}</button></p>{/if}
      {#if data.fema.job.step === 'failed'}<p class="small bad">{`The shelter list couldn't be fetched (${data.fema.job.error}).`}</p>{/if}
    {/if}

    <h4>Colors on the map</h4>
    <p class="small soft">Dams: red for high hazard potential, orange for significant, yellow for low, gray when not determined. Hazard potential is what a failure would cost, not the dam's condition.</p>
    <p class="small soft">Public lands: green when open to the public, orange when restricted, red when closed, gray when unknown. Check the signs and rules on the ground.</p>
  </div>

  <div class="card">
    <h3>Feature types</h3>
    <p class="small soft">How each kind of place is shown on the map. Each kind has an icon of its own to begin with, drawn without a background; an administrator can choose another icon, a color to put behind it, or hide a kind. A USGS feature code's choice wins over its kind's. Hidden types are left out of the map and the lists.</p>
    {#if canChooseIcons}
      <div class="row wrap" role="radiogroup" aria-label="Show places on your map as">
        <span>Show places on your map as</span>
        <label class="tick"><input type="radio" name="places-as" checked={asIcons} onchange={() => showAs(true)} /> <span>Icons</span></label>
        <label class="tick"><input type="radio" name="places-as" checked={!asIcons} onchange={() => showAs(false)} /> <span>Dots</span></label>
      </div>
      <p class="small soft">This is your own choice, kept on this device. Others keep theirs.</p>
    {/if}
    <div class="row wrap">
      <input type="search" bind:value={ftQuery} placeholder="Find a type" aria-label="Find a feature type" style="max-width:16em" />
      <label class="tick small"><input type="checkbox" bind:checked={ftHere} /> Only types on this server</label>
    </div>
    {#if ftypes === null}<p class="small soft">Loading…</p>
    {:else if !typeRows.length}<p class="small soft">No feature types match.</p>
    {:else}
      <div class="scroll">
        <table>
          <thead><tr><SortTh s={typeSort} key="label" /><SortTh s={typeSort} key="source" /><SortTh s={typeSort} key="code" /><SortTh s={typeSort} key="layer" />
            <SortTh s={typeSort} key="count" /><SortTh s={typeSort} key="shown" /><SortTh s={typeSort} key="color" /><SortTh s={typeSort} key="icon" />{#if admin}<th></th>{/if}</tr></thead>
          <tbody>
            {#each typeSort.sort(typeRows) as r (r.key)}
              <tr class:off={r.style?.hidden}>
                <td>{r.label}</td><td class="small">{r.level === 'usgs' ? 'USGS structures' : 'Every source'}</td><td class="small nowrap">{r.code}</td>
                <td class="small">{r.layer}</td><td>{count(r.count)}</td>
                <td><input type="checkbox" style="width:auto" checked={!r.style?.hidden} disabled={!admin} aria-label={`Show ${r.label}`}
                  onchange={(e) => setType(r.key, { hidden: !e.currentTarget.checked })} /></td>
                <td><input type="color" value={r.style?.color || r.default_color} disabled={!admin} aria-label={`Color of ${r.label}`}
                  onchange={(e) => setType(r.key, { color: e.currentTarget.value })} /></td>
                <td class="nowrap">
                  {#if admin}
                    <input class="icon" value={r.style?.icon || r.default_icon || ''} maxlength="8" placeholder="•" aria-label={`Icon of ${r.label}`} onchange={(e) => typeIcon(r, e.currentTarget.value)} />
                    <select aria-label={`Choose an icon for ${r.label}`} value="" onchange={(e) => { const v = e.currentTarget.value; e.currentTarget.value = ''; if (v) typeIcon(r, v) }}>
                      <option value="">…</option>{#each ICONS as i (i)}<option value={i}>{i}</option>{/each}
                    </select>
                  {:else}{r.style?.icon || r.default_icon || '–'}{/if}
                </td>
                {#if admin}<td>{#if r.style && Object.keys(r.style).length}<button class="mini" onclick={() => setType(r.key, { reset: true })}>Default</button>{/if}</td>{/if}
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {/if}
  </div>

  {#if admin}
    <div class="card">
      <h3>Get a place file</h3>
      <p class="small soft">One file for each administrative division (a state, a province…), from the MeshFu project: health centers (HRSA), OpenStreetMap, and other public lists, with phone numbers where they have them.</p>
      {#if data?.dark}<p class="small soft">MeshFu is dark, so nothing is fetched. You can add a place file below.</p>
      {:else if !data?.can?.fetch}
        <p class="small soft">Places may not reach github.com yet. <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button></p>
      {:else}
        <div class="row wrap">
          <button onclick={askFiles} disabled={asking}>{asking ? 'Fetching the list…' : 'List place files'}</button>
          {#if files?.length}
            <AreaPick items={fileItems} bind:value={pickFile} label="Place files offered by the MeshFu project" />
            <button class="primary" onclick={getFile} disabled={!pickFile || running()}>Fetch</button>
          {/if}
        </div>
        {#if filesError}<p class="small bad">{filesError}</p>{:else if files && !files.length}<p class="small soft">The MeshFu project offers no place files yet.</p>{/if}
      {/if}
      <h4>Add a place file</h4>
      <p class="small soft">A place file made with the MeshFu places builder (.json.gz), or downloaded elsewhere.</p>
      <div class="row wrap"><input type="file" accept=".gz,.json,.csv" bind:this={placeInput} /><button onclick={addPlaceFile} disabled={addingFile}>{addingFile ? 'Adding…' : 'Add'}</button></div>
      <h4>Add a public lands file</h4>
      <p class="small soft">The outlines of forests, parks, refuges and conservation land from USGS's Protected Areas Database (PAD-US), one file for each state (.pmtiles), made with the MeshFu places builder.</p>
      <div class="row wrap"><input type="file" accept=".pmtiles" bind:this={landsInput} /><button onclick={addLandsFile} disabled={addingLands}>{addingLands ? 'Adding…' : 'Add'}</button></div>
    </div>

    <div class="card">
      <h3>Bring in your own list</h3>
      <p class="small soft">A CSV file with a name and a phone number on each row, and where the place is: lat and lon, or its address and municipality. A row without lat and lon is matched to a place already here by name, phone number and address, or put at its municipality.</p>
      <p class="small soft">The CMS "Hospital General Information" file (data.cms.gov) is read as it comes: its hospitals, phone numbers and whether each has an emergency department.</p>
      <p class="small"><a href="/api/structures/template.csv" download="places-template.csv">Download the template</a></p>
      <div class="row wrap"><input placeholder="Name of the list" bind:value={listName} style="max-width:14em" aria-label="Name of the list" /><input type="file" accept=".csv,.txt" bind:this={listInput} />
        <button onclick={addList} disabled={addingList}>{addingList ? 'Adding…' : 'Add'}</button></div>
      {#if report}
        <p class="small">{`${report.given} placed by their own position, ${report.matched} matched to places here, ${report.at_town} put at their municipality, ${report.left_out} left out.`}</p>
        {#if report.matches?.length}
          <details><summary class="small">Matched</summary>
            {#each report.matches as m, i (i)}<div class="small"><span>{m.name}</span> → <span>{m.to}</span> <span class="soft">({m.source})</span></div>{/each}
          </details>
        {/if}
        {#if report.not_placed?.length}
          <details><summary class="small">Skipped</summary>{#each report.not_placed as n, i (i)}<div class="small">{n}</div>{/each}</details>
          {#if !report.towns}<p class="small soft">To put rows at their municipality, allow Places to look up place names. <button class="link" onclick={() => meshfu.open({ permissions: true })}>Permissions…</button></p>{/if}
        {/if}
      {/if}
    </div>

    <div class="card">
      <h3>USGS structures</h3>
      <p class="small soft">Schools, fire and police stations, hospitals, government buildings and campgrounds from the USGS National Structures Dataset (no phone numbers), and FEMA building outlines if you want them.</p>
      {#if data?.dark}<p class="small soft">MeshFu is dark, so nothing is fetched. You can add a state from a file below.</p>
      {:else if offerError}<p class="small bad">{offerError}</p>
      {:else if !offered}<p class="small soft">Contacting USGS…</p>
      {:else}
        <div class="row"><select bind:value={pick} aria-label="State"><option value="">Choose a state</option>{#each offered as o (o.state)}<option value={o.state}>{o.state}</option>{/each}</select>
          <button class="primary" onclick={getState} disabled={!pick || running()}>Fetch</button></div>
        {#if chosen}<p class="small soft">{outlines ? `${mb(chosen.bytes)} to fetch.` : `${mb(chosen.bytes)} to fetch; only the structures are kept (a few MB).`}</p>{/if}
      {/if}
      <label class="row small"><input type="checkbox" bind:checked={outlines} style="width:auto" /> Keep building outlines (about four times the fetched size on disk)</label>
      <h4>Add a state from a file</h4>
      <p class="small soft">For a server without internet: download the state's GeoPackage zip from The National Map (USGS) elsewhere, then add it here.</p>
      <div class="row wrap"><input placeholder="State" bind:value={gpkgState} style="max-width:12em" aria-label="State" /><input type="file" accept=".zip,.gpkg" bind:this={gpkgInput} />
        <button onclick={stateFromFile} disabled={busy || !gpkgState.trim()}>{busy ? 'Adding…' : 'Add'}</button></div>
    </div>
  {/if}
</div>

<style>
  .wrap { flex-wrap: wrap; align-items: center; }
  .tick { display: inline-flex; gap: 0.3em; align-items: center; margin: 0; min-width: 0; } .tick input { width: auto; }
  table { border-collapse: collapse; width: 100%; margin-top: 0.5em; }
  table :global(th) { text-align: left; font-weight: normal; color: var(--soft); font-size: 0.85em; }
  td, table :global(th) { padding: 0.3em 0.8em 0.3em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  .nowrap { white-space: nowrap; }
  select { width: auto; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline; cursor: pointer; font: inherit; }
  h4 { margin: 0.8em 0 0.2em; }
  .scroll { overflow-x: auto; } tr.off td { opacity: 0.55; }
  input.icon { width: 3.2em; text-align: center; } input[type='color'] { width: 2.4em; height: 1.8em; padding: 0; border: 0; background: none; }
</style>
