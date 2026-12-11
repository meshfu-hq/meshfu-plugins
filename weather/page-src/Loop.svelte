<script lang="ts">
  // A loop of the past hours, in the Weather box on the map: the frames of one added weather map over the stretch of
  // map shown, fetched one after another (the newest first, so now is on the map at once) and played in turn.
  import { onDestroy } from 'svelte'
  let { meshfu, view }: { meshfu: any; view: any } = $props()
  const clock = (t: number) => meshfu.format.clock(t)

  let list = $state<any[]>([]), sid = $state(''), frames = $state<any[]>([]), have = $state<boolean[]>([])
  let i = $state(-1), loaded = $state(0), playing = $state(false), open = $state(false), problem = $state('')
  let urls: string[] = [], corners: number[][] = [], timer: any = null, run = 0, hold = 0
  meshfu.api('/api/weather/sources').then((g: any) => {
    list = (g?.sources || []).filter((s: any) => s.loop !== 'none' && s.allowed && (s.kind === 'wms' || g.pillow))
    if (list.length) sid = list[0].id
  }).catch(() => {})
  const src = $derived(list.find((s) => s.id === sid))

  const lon2x = (lon: number, z: number) => Math.floor(((lon + 180) / 360) * 2 ** z)
  const lat2y = (lat: number, z: number) => { const r = (Math.max(-85.0511, Math.min(85.0511, lat)) * Math.PI) / 180; return Math.floor(((1 - Math.log(Math.tan(r) + 1 / Math.cos(r)) / Math.PI) / 2) * 2 ** z) }
  const x2lon = (x: number, z: number) => (x / 2 ** z) * 360 - 180
  const y2lat = (y: number, z: number) => (Math.atan(Math.sinh(Math.PI * (1 - (2 * y) / 2 ** z))) * 180) / Math.PI
  function range(b: any, z: number) {
    const top = 2 ** z - 1, clamp = (v: number) => Math.max(0, Math.min(top, v))
    const e = b.e < b.w ? 180 : b.e                                         // across the date line: as far as it
    return { x0: clamp(lon2x(b.w, z)), x1: clamp(lon2x(Math.min(e, 179.9999), z)), y0: clamp(lat2y(b.n, z)), y1: clamp(lat2y(b.s, z)) }
  }

  async function start() {
    stop()
    const s = src, b = view.bounds(), zm = view.zoom(), mine = ++run
    problem = ''
    if (!s || !b || zm == null) return
    let got: any
    try { got = await meshfu.api(`/api/weather/sources/${s.id}/frames`) } catch (e: any) { problem = e?.message || String(e); return }
    if (mine !== run) return
    let z = Math.max(s.minzoom, Math.min(s.maxzoom, Math.floor(zm))), r = range(b, z)
    const size = (q: any) => (q.x1 - q.x0 + 1) * (q.y1 - q.y0 + 1)
    while (z > s.minzoom && (size(r) > got.most || r.x1 - r.x0 > 7 || r.y1 - r.y0 > 7)) { z--; r = range(b, z) }
    if (size(r) > got.most || r.x1 - r.x0 > 7 || r.y1 - r.y0 > 7) { problem = 'This stretch of map is too large for a loop of this weather map. Zoom in.'; return }
    corners = [[x2lon(r.x0, z), y2lat(r.y0, z)], [x2lon(r.x1 + 1, z), y2lat(r.y0, z)], [x2lon(r.x1 + 1, z), y2lat(r.y1 + 1, z)], [x2lon(r.x0, z), y2lat(r.y1 + 1, z)]]
    frames = got.frames
    have = frames.map(() => false)
    urls = frames.map((f: any) => `/api/weather/sources/${s.id}/loop?frame=${f.id}&z=${z}&x0=${r.x0}&y0=${r.y0}&x1=${r.x1}&y1=${r.y1}`)
    open = true; loaded = 0
    for (let k = urls.length - 1; k >= 0; k--) {
      if (mine !== run) return
      try {
        const res = await fetch(urls[k], { credentials: 'same-origin' })
        if (!res.ok) { const d = await res.json().catch(() => null); throw new Error(d?.detail || 'A frame could not be loaded.') }
        await res.blob()
        have[k] = true
      } catch (e: any) { if (mine === run) problem = e?.message || String(e) }
      if (mine !== run) return
      loaded++
      if (k === urls.length - 1 && have[k]) show(k)
    }
    if (have.filter(Boolean).length > 1) play()
  }
  function show(k: number) {
    if (!urls[k] || !src) return
    i = k
    meshfu.map.layer('loop', { data: { image: urls[k], corners }, style: [{ type: 'raster', paint: { 'raster-opacity': src.opacity, 'raster-fade-duration': 0 } }] })
  }
  function step() {
    if (hold > 0) { hold--; return }
    const n = urls.length
    for (let d = 1; d <= n; d++) { const k = (i + d) % n; if (have[k]) { show(k); if (k === n - 1) hold = 2; return } }
  }
  function play() { if (timer) return; playing = true; timer = setInterval(step, 700) }
  function pause() { if (timer) clearInterval(timer); timer = null; playing = false }
  function stop() { run++; pause(); open = false; frames = []; urls = []; i = -1; try { meshfu.map.remove('loop') } catch { /* already gone */ } }
  onDestroy(stop)
</script>

{#if list.length}
  <div class="loop" role="region" aria-label="Weather loop">
    {#if !open}
      <div class="row">
        {#if list.length > 1}<select bind:value={sid} aria-label="Weather map to loop">{#each list as s}<option value={s.id}>{s.name}</option>{/each}</select>{/if}
        <button class="mini" onclick={start} title="Play the past hours of this weather map over the stretch of map shown">▶ Loop the past hours</button>
      </div>
    {:else}
      <div class="row">
        <strong class="grow" translate="no">{src?.name}</strong>
        {#if playing}<button class="mini" onclick={pause} aria-label="Pause">⏸</button>{:else}<button class="mini" onclick={play} aria-label="Play" disabled={have.filter(Boolean).length < 2}>▶</button>{/if}
        <button class="mini" onclick={start} title="Load the loop again for the stretch of map shown now">↻</button>
        <button class="mini" onclick={stop} aria-label="Close">×</button>
      </div>
      {#if frames.length}
        <input type="range" min="0" max={frames.length - 1} value={Math.max(0, i)} aria-label="Frame" oninput={(e) => { pause(); const k = +e.currentTarget.value; if (have[k]) show(k) }} />
        <div class="small">
          {#if i >= 0}<span>{`Frame ${i + 1} of ${frames.length}, ${clock(frames[i].t)}`}</span>{/if}
          {#if loaded < frames.length}<span class="soft">{`Loading frames: ${loaded} of ${frames.length}`}</span>{/if}
        </div>
      {/if}
      {#if src?.legend}<img class="legend" src={`/api/weather/sources/${src.id}/legend`} alt="Legend" onerror={(e) => ((e.currentTarget as HTMLElement).style.display = 'none')} />{/if}
      <div class="small soft" translate="no">{src?.credit}</div>
    {/if}
    {#if problem}<div class="small bad">{problem}</div>{/if}
  </div>
{/if}

<style>
  .loop { margin-top: 0.4em; display: flex; flex-direction: column; gap: 0.2em; } .loop select { max-width: 12em; }
  input[type='range'] { width: 100%; } .small { display: flex; flex-direction: column; } .legend { max-width: 100%; background: #fff; padding: 0.2em; border-radius: 4px; }
</style>
