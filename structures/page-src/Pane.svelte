<script lang="ts">
  // The USGS structures pane: which states are on this server, getting more, and adding one from a file.
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  const admin = meshfu.me().role === 'admin'
  let data = $state<any>(null), offered = $state<any[] | null>(null), offerError = $state('')
  let pick = $state(''), outlines = $state(false), file = $state<HTMLInputElement>(), fileState = $state(''), busy = $state(false)
  let timer: any = null
  const running = () => data?.job && ['downloading', 'unpacking', 'reading'].includes(data.job.step)
  async function load() {
    try { data = await api('/api/structures') } catch (e: any) { say(e?.message || String(e)) }
    clearTimeout(timer)
    if (running()) timer = setTimeout(load, 2000)
  }
  async function loadOffered() {
    offerError = ''
    try { offered = (await api('/api/structures/offered')).offered } catch (e: any) { offerError = e?.message || String(e) }
  }
  onMount(() => { load(); if (admin) loadOffered() })
  onDestroy(() => clearTimeout(timer))
  const mb = (n: number) => (n >= 1073741824 ? (n / 1073741824).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1048576)) + ' MB')
  const chosen = $derived(offered?.find((o) => o.state === pick))
  async function get() {
    try { await api('/api/structures/get', 'POST', { state: pick, outlines }); load() } catch (e: any) { say(e?.message || String(e)) }
  }
  async function remove(name: string) {
    if (!confirm(`Remove ${name}'s structures from this server?`)) return
    try { await api('/api/structures/' + encodeURIComponent(name), 'DELETE'); load() } catch (e: any) { say(e?.message || String(e)) }
  }
  async function fromFile() {
    const f = file?.files?.[0]
    if (!f || !fileState.trim()) return
    busy = true
    const r = await fetch(`/api/structures/file?state=${encodeURIComponent(fileState.trim())}&outlines=${outlines}`, { method: 'PUT', credentials: 'same-origin', body: f })
    busy = false
    if (r.ok) { say('Added.'); if (file) file.value = ''; load() } else say((await r.json().catch(() => ({}))).detail || r.statusText)
  }
  // the job's line and a state's line, each one whole sentence
  function jobText(j: any) {
    if (j.step === 'downloading') return j.total ? `${j.state}: Downloading ${Math.round((100 * j.done) / j.total)}% of ${mb(j.total)}` : `${j.state}: Downloading…`
    if (j.step === 'unpacking') return `${j.state}: Unpacking…`
    if (j.step === 'reading') return `${j.state}: Reading…`
    if (j.step === 'failed') return j.error ? `${j.state}: Failed (${j.error})` : `${j.state}: Failed`
    return `${j.state}: ${j.step}…`
  }
  function stateText(s: any) {
    const n = s.points.toLocaleString()
    if (s.outlines) return s.published ? `${n} structures, building outlines (${mb(s.bytes)}) · USGS ${s.published}` : `${n} structures, building outlines (${mb(s.bytes)})`
    return s.published ? `${n} structures · USGS ${s.published}` : `${n} structures`
  }
  // the states sort by anything they show, either way (by name, as the server lists them)
  const stateSort = sorter<any>('structures-states', {
    name: { label: 'Name', get: (s) => s.name },
    points: { label: 'Structures', get: (s) => s.points, kind: 'number' },
    bytes: { label: 'Outlines size', get: (s) => (s.outlines ? s.bytes : null), kind: 'number' },
    published: { label: 'Published', get: (s) => s.published },
  }, 'name')
</script>

<div class="page">
  <h2>USGS structures</h2>
  <p class="small soft">Schools, fire and police stations, hospitals, government buildings, campgrounds and shelters from the USGS National Structures Dataset, and FEMA building outlines if you want them. Turn the layers on from "Layers" on the map. Once a state is downloaded, it works offline.</p>

  <div class="card">
    <div class="row"><h3 class="grow">On this server</h3>{#if data?.states?.length > 1}<SortPick s={stateSort} />{/if}</div>
    {#if data?.states?.length}
      {#each stateSort.sort(data.states) as s (s.name)}
        <div class="row small"><span class="grow"><strong>{s.name}</strong>: <span>{stateText(s)}</span></span>
          {#if admin}<button class="mini" onclick={() => remove(s.name)}>Remove</button>{/if}</div>
      {/each}
    {:else}
      <p class="small soft">No states yet.</p>
    {/if}
    {#if data?.job && data.job.step !== 'done'}
      <p class="small {data.job.step === 'failed' ? 'bad' : ''}">{jobText(data.job)}</p>
    {/if}
  </div>

  {#if admin}
    <div class="card">
      <h3>Download a state</h3>
      {#if data?.dark}<p class="small soft">MeshFu is dark, so nothing is downloaded. You can add a state from a file below.</p>
      {:else if offerError}<p class="small bad">{offerError}</p>
      {:else if !offered}<p class="small soft">Asking USGS…</p>
      {:else}
        <div class="row"><select bind:value={pick}><option value="">Choose a state</option>{#each offered as o (o.state)}<option value={o.state}>{o.state}</option>{/each}</select>
          <button class="primary" onclick={get} disabled={!pick || running()}>Download</button></div>
        {#if chosen}<p class="small soft">{outlines ? `${mb(chosen.bytes)} to download.` : `${mb(chosen.bytes)} to download; only the structures are kept (a few MB).`}</p>{/if}
      {/if}
      <label class="row small"><input type="checkbox" bind:checked={outlines} style="width:auto" /> Keep building outlines (about four times the download size on disk)</label>
    </div>

    <div class="card">
      <h3>Add a state from a file</h3>
      <p class="small soft">For a server without internet: download the state's GeoPackage zip from The National Map (USGS) elsewhere, then add it here.</p>
      <div class="row"><input placeholder="State" bind:value={fileState} style="max-width:12em" /><input type="file" accept=".zip,.gpkg" bind:this={file} />
        <button onclick={fromFile} disabled={busy || !fileState.trim()}>{busy ? 'Adding…' : 'Add'}</button></div>
    </div>
  {/if}
</div>
