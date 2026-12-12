<script lang="ts">
  // The Contour lines pane: the datasets on this server (one for each administrative division: a state, province…),
  // getting more from Contournado or from a file, and how far apart
  // the heights written on the lines are.
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import AreaPick from '../../lib/AreaPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  const admin = meshfu.me().role === 'admin'
  let data = $state<any>(null), offered = $state<any[] | null>(null), offerError = $state('')
  let pick = $state(''), file = $state<HTMLInputElement>(), fileCode = $state(''), fileName = $state(''), busy = $state(false)
  let timer: any = null
  const running = () => data?.job && ['downloading', 'checking'].includes(data.job.step)
  async function load() {
    try { data = await api('/api/contours') } catch (e: any) { say(e?.message || String(e)) }
    clearTimeout(timer)
    if (running()) timer = setTimeout(load, 2000)
  }
  async function loadOffered() {
    offerError = ''
    try { offered = (await api('/api/contours/offered')).offered } catch (e: any) { offerError = e?.message || String(e) }
  }
  onMount(() => { load(); if (admin) loadOffered() })
  onDestroy(() => clearTimeout(timer))
  const mb = (n: number) => (n >= 1073741824 ? (n / 1073741824).toFixed(1) + ' GB' : Math.max(1, Math.round(n / 1048576)) + ' MB')
  const chosen = $derived(offered?.find((o) => o.code === pick))
  const have = $derived(new Set((data?.states || []).map((s: any) => s.code)))
  async function get() {
    try { await api('/api/contours/get', 'POST', { code: pick }); load() } catch (e: any) { say(e?.message || String(e)) }
  }
  async function remove(s: any) {
    if (!confirm(`Remove the contour lines of ${s.name} from this server?`)) return
    try { data = await api('/api/contours/' + encodeURIComponent(s.code), 'DELETE') } catch (e: any) { say(e?.message || String(e)) }
  }
  async function setStep(key: 'step_ft' | 'step_m', v: string) {
    try { data = await api('/api/contours/settings', 'POST', { [key]: Number(v) }) } catch (e: any) { say(e?.message || String(e)) }
  }
  function picked() {
    const f = file?.files?.[0]
    const m = f?.name.match(/^([a-z]{2}-[a-z0-9]{1,3}(?:-[a-z0-9]{1,16}){0,2})-contours\.pmtiles$/i)
    if (m && !fileCode) fileCode = m[1].toLowerCase()
  }
  async function fromFile() {
    const f = file?.files?.[0]
    if (!f || !fileCode.trim()) return
    busy = true
    const r = await fetch(`/api/contours/file?code=${encodeURIComponent(fileCode.trim())}&name=${encodeURIComponent(fileName.trim())}`, { method: 'PUT', credentials: 'same-origin', body: f })
    busy = false
    if (r.ok) { say('Added.'); if (file) file.value = ''; fileCode = ''; fileName = ''; load() } else say((await r.json().catch(() => ({}))).detail || r.statusText)
  }
  // the job's line, each step one whole sentence
  function jobText(j: any) {
    if (j.step === 'downloading') return j.total ? `${j.code}: Downloading ${Math.round((100 * j.done) / j.total)}% of ${mb(j.total)}` : `${j.code}: Downloading…`
    if (j.step === 'checking') return `${j.code}: Checking…`
    if (j.step === 'failed') return j.error ? `${j.code}: Failed (${j.error})` : `${j.code}: Failed`
    return `${j.code}: ${j.step}…`
  }
  // a dataset's country, named by the browser in the page's language from the first two letters of its code (us-vt)
  let regions: Intl.DisplayNames | null = null
  try { regions = new Intl.DisplayNames([document.documentElement.lang || navigator.language || 'en'], { type: 'region' }) } catch { regions = null }
  const country = (code: string) => { const c = code.slice(0, 2).toUpperCase(); try { return regions?.of(c) || c } catch { return c } }
  const offeredItems = $derived((offered || []).map((o: any) => ({ key: o.code, name: o.name, country: o.code.slice(0, 2), note: have.has(o.code) ? 'on this server' : mb(o.bytes) })))
  // the datasets sort by anything they show, either way (by country and then name at first)
  const stateSort = sorter<any>('contours-datasets', {
    country: { label: 'Country', get: (s) => country(s.code) + ' ' + s.name },
    name: { label: 'Name', get: (s) => s.name },
    code: { label: 'Code', get: (s) => s.code },
    bytes: { label: 'Size', get: (s) => s.bytes, kind: 'number' },
    made: { label: 'Created', get: (s) => s.made },
  }, 'country')
</script>

<div class="page">
  <h2>Contour lines</h2>
  <p class="small soft">Contour lines from Contournado, every 20 feet, sharp at any zoom and laid over any base map. Turn them on from "Layers" on the map, under "Contour lines"; the "heights" tick beside them writes the heights on the lines, in feet or meters as set under Look. Each dataset covers one administrative division, such as a state or a province, and once it is downloaded it works offline. <a href="https://contournado.com" target="_blank" rel="noopener">contournado.com</a></p>

  <div class="card">
    <div class="row"><h3 class="grow">On this server</h3>{#if data?.states?.length > 1}<SortPick s={stateSort} />{/if}</div>
    {#if data?.states?.length}
      {#each stateSort.sort(data.states) as s (s.code)}
        <div class="row small"><span class="grow"><strong>{s.name}</strong> <span class="soft">{country(s.code)}</span> <span>{s.made ? `(${s.code}): ${mb(s.bytes)} · made on ${s.made}` : `(${s.code}): ${mb(s.bytes)}`}</span></span>
          {#if admin}<button class="mini" onclick={() => remove(s)}>Remove</button>{/if}</div>
      {/each}
    {:else}
      <p class="small soft">No datasets yet.</p>
    {/if}
    {#if data?.job && data.job.step !== 'done'}
      <p class="small {data.job.step === 'failed' ? 'bad' : ''}">{jobText(data.job)}</p>
    {/if}
  </div>

  {#if data}
    <div class="card">
      <h3>Heights on the lines</h3>
      <p class="small soft">How much the height changes before the next number is written on a line. Each device chooses feet or meters under Look.</p>
      <div class="row small">
        <label>Feet <select value={String(data.settings.step_ft)} disabled={!admin} onchange={(e) => setStep('step_ft', e.currentTarget.value)}>{#each data.steps.ft as v (v)}<option value={String(v)}>every {v} ft</option>{/each}</select></label>
        <label>Meters <select value={String(data.settings.step_m)} disabled={!admin} onchange={(e) => setStep('step_m', e.currentTarget.value)}>{#each data.steps.m as v (v)}<option value={String(v)}>every {v} m</option>{/each}</select></label>
      </div>
      <p class="small soft">The lines are 20 feet apart, so in meters each number goes on the first line past each step, with its height rounded to the meter.</p>
    </div>
  {/if}

  {#if admin}
    <div class="card">
      <h3>Download a dataset</h3>
      {#if data?.dark}<p class="small soft">MeshFu is dark, so nothing is downloaded. You can add a dataset from a file below.</p>
      {:else if offerError}<p class="small bad">{offerError}</p>
      {:else if !offered}<p class="small soft">Contacting Contournado…</p>
      {:else}
        <AreaPick items={offeredItems} bind:value={pick} label="Datasets offered by Contournado" />
        <div class="row"><button class="primary" onclick={get} disabled={!pick || running()}>{chosen ? `Download ${chosen.name}` : 'Download'}</button></div>
        {#if chosen}<p class="small soft">{mb(chosen.bytes)} to download.</p>{/if}
      {/if}
    </div>

    <div class="card">
      <h3>Add a dataset from a file</h3>
      <p class="small soft">{`For a server without internet: download the dataset's ${'-contours.pmtiles'} file from Contournado elsewhere, then add it here.`}</p>
      <div class="row"><input type="file" accept=".pmtiles" bind:this={file} onchange={picked} />
        <input placeholder="Code (us-vt)" bind:value={fileCode} style="max-width:8em" /><input placeholder="Name (Vermont)" bind:value={fileName} style="max-width:10em" />
        <button onclick={fromFile} disabled={busy || !fileCode.trim()}>{busy ? 'Adding…' : 'Add'}</button></div>
    </div>
  {/if}
</div>
