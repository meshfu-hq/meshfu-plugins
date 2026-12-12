<script lang="ts">
  // The Coverage estimate plugin's own screen. The estimate itself is drawn on the map; this says how to get it there,
  // what it is worked out from, and what elevation data the server holds for it.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  let { meshfu }: { meshfu: any } = $props()
  let v: any = $state(null)
  meshfu.api('/api/coverage').then((x: any) => (v = x)).catch((e: any) => meshfu.say(e?.message || String(e)))
  function show(kind: 'reach' | 'hops') { meshfu.map.showHeat(kind); meshfu.map.openLayers(); }
  const o = $derived(v?.options || {})
  const size = (n: number) => (n > 1e9 ? (n / 1e9).toFixed(1) + ' GB' : Math.round((n || 0) / 1e6) + ' MB')
</script>

<div class="page">
  <h2>Coverage estimate</h2>
  <p class="small soft">An estimate of where each node's signal reaches, worked out on the server from the terrain between places and typical figures for the node's hardware. It is drawn on the map.</p>
  <div class="card">
    <h3>Show it on the map</h3>
    <div class="row wrap">
      <button class="primary" onclick={() => show('reach')}>Estimated coverage, by signal</button>
      <button onclick={() => show('hops')}>Estimated coverage, by hops</button>
    </div>
    <p class="small soft">To plan one link (for a repeater or a RadioHead), right-click or press and hold a spot on the map and choose "Plan a radio link from here", then the same at the other end; a node's popup has "Link from this node". The terrain between them, the Fresnel zone and a verdict with its reasons are shown beside the map.</p>
    <p class="small soft">On the map it is under Layers, and each node's popup has Coverage and Hops from here buttons for that node. The estimate covers the part of the map in view, for up to 30 nodes (your own and team nodes first, then those nearest its middle), and is worked out again when the map moves.</p>
  </div>
  <div class="card">
    <h3>Assumptions</h3>
    {#if v}
      <p class="small">{`Estimated out to ${o.range_km} km, for receivers on the ${o.preset} preset in the ${o.region} band.`}</p>
      <p class="small soft">An administrator changes these under Plugin manager, Coverage estimate. A node's own antenna height and power are not known to MeshFu; typical figures stand in, so treat the picture as a guide and confirm it by walking or driving the ground (the Wardrive plugin records what is really heard).</p>
    {:else}<p class="soft">Loading…</p>{/if}
  </div>
  <div class="card">
    <h3>Elevation data</h3>
    {#if v}
      <p class="small">{v.bytes ? `${v.squares ?? 0} elevation squares (one degree of latitude and longitude each) stored on this server, ${size(v.bytes)}.` : `${v.squares ?? 0} elevation squares (one degree of latitude and longitude each) stored on this server.`}</p>
      <p class="small soft">Elevation data for an area is fetched once, the first time an estimate is asked for there, and kept. While MeshFu is dark nothing is fetched and only areas already stored can be estimated.</p>
    {:else}<p class="soft">Loading…</p>{/if}
  </div>
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 46em; }
  .wrap { flex-wrap: wrap; }
</style>
