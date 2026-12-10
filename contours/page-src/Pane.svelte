<script lang="ts">
  // The Contour lines pane: the states on this server, getting more from Contournado or from a file, and how far apart
  // the heights written on the lines are.
  import { onMount, onDestroy } from 'svelte'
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
    const m = f?.name.match(/^([a-z]{2}-[a-z0-9]{1,3}(?:-[a-z]{1,12})?)-contours\.pmtiles$/i)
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
  const steps: Record<string, string> = { downloading: 'Downloading', checking: 'Checking', done: 'Done', failed: 'Failed' }
</script>

<div class="page">
  <h2>Contour lines</h2>
  <p class="small soft">Contour lines from <a href="https://contournado.com" target="_blank" rel="noopener">Contournado</a>, every 20 feet, sharp at any zoom and laid over any base map. Turn them on from <strong>Layers</strong> on the map, under "Contour lines"; the <strong>heights</strong> tick beside them writes the heights on the lines, in feet or meters as set under Look. Once a state is downloaded, it works offline.</p>

  <div class="card">
    <h3>On this server</h3>
    {#if data?.states?.length}
      {#each data.states as s (s.code)}
        <div class="row small"><span class="grow"><strong>{s.name}</strong> ({s.code}): {mb(s.bytes)}{s.made ? ` · made ${s.made}` : ''}</span>
          {#if admin}<button class="mini" onclick={() => remove(s)}>Remove</button>{/if}</div>
      {/each}
    {:else}
      <p class="small soft">No states yet.</p>
    {/if}
    {#if data?.job && data.job.step !== 'done'}
      <p class="small {data.job.step === 'failed' ? 'bad' : ''}">{data.job.code}: {steps[data.job.step] || data.job.step}{data.job.step === 'downloading' && data.job.total ? ` ${Math.round((100 * data.job.done) / data.job.total)}% of ${mb(data.job.total)}` : '…'}{data.job.error ? ` (${data.job.error})` : ''}</p>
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
      <h3>Download a state</h3>
      {#if data?.dark}<p class="small soft">MeshFu is dark, so nothing is downloaded. You can add a state from a file below.</p>
      {:else if offerError}<p class="small bad">{offerError}</p>
      {:else if !offered}<p class="small soft">Asking Contournado…</p>
      {:else}
        <div class="row"><select bind:value={pick}><option value="">Choose a state</option>{#each offered as o (o.code)}<option value={o.code}>{o.name}{have.has(o.code) ? ' (on this server)' : ''}</option>{/each}</select>
          <button class="primary" onclick={get} disabled={!pick || running()}>Download</button></div>
        {#if chosen}<p class="small soft">{mb(chosen.bytes)} to download.</p>{/if}
      {/if}
    </div>

    <div class="card">
      <h3>Add a state from a file</h3>
      <p class="small soft">For a server without internet: download the state's <code>-contours.pmtiles</code> file from Contournado elsewhere, then add it here.</p>
      <div class="row"><input type="file" accept=".pmtiles" bind:this={file} onchange={picked} />
        <input placeholder="Code (us-vt)" bind:value={fileCode} style="max-width:8em" /><input placeholder="Name (Vermont)" bind:value={fileName} style="max-width:10em" />
        <button onclick={fromFile} disabled={busy || !fileCode.trim()}>{busy ? 'Adding…' : 'Add'}</button></div>
    </div>
  {/if}
</div>
