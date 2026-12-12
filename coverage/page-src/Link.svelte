<script lang="ts">
  // The link planner's box in the map's side panel: whether a radio link between two places should work, the land
  // between them with the straight line and its Fresnel zone, and the reasons. (server: Coverage.link)
  let { meshfu, plan, onclose, onheights }: { meshfu: any; plan: any; onclose: () => void; onheights: (ah: number, bh: number) => void } = $props()
  const F = meshfu.format
  // the heights the server used (main.ts keeps them in plan.a.h and plan.b.h), so Recalculate does not put 2 m in their place
  let ah = $state(plan?.a?.h || plan?.result?.a?.height_m || 2), bh = $state(plan?.b?.h || plan?.result?.b?.height_m || 2)
  const r = $derived(plan?.result)
  const VERDICT: Record<string, string> = { good: 'Should work well', maybe: 'May work', unlikely: 'Unlikely to work' }
  // the profile, drawn in a box 300 by 120: land (with the earth's bulge), the straight line, and 60% of the first Fresnel zone
  const W = 300, Hh = 120
  const shape = $derived.by(() => {
    if (!r) return null
    const p = r.profile, n = p.d.length
    const lo = Math.min(...p.ground), hi = Math.max(...p.line.map((v: number, i: number) => v + p.fresnel[i] * 0.2), ...p.ground)
    const x = (i: number) => (p.d[i] / r.distance_m) * W, y = (v: number) => Hh - ((v - lo) / Math.max(1, hi - lo)) * (Hh - 8) - 4
    const pts = (f: (i: number) => number) => Array.from({ length: n }, (_, i) => `${x(i).toFixed(1)},${y(f(i)).toFixed(1)}`).join(' ')
    return { land: `0,${Hh} ${pts((i) => p.ground[i])} ${W},${Hh}`, line: pts((i) => p.line[i]), zone: pts((i) => p.line[i] - 0.6 * p.fresnel[i]),
             wx: (r.worst.at_m / r.distance_m) * W }
  })
  const reasons = $derived.by(() => {
    if (!r) return []
    const out: string[] = [`${F.dist(r.distance_m)} apart, ${r.mhz} MHz, receivers on ${plan.result.preset}.`]
    if (!r.terrain) out.push('No elevation data for this path: flat land assumed.')
    if (r.worst.blocked) out.push(`The land blocks the straight line ${F.dist(r.worst.at_m)} from the first end.`)
    else if (r.worst.share < 0.6) out.push(`The land comes into the Fresnel zone ${F.dist(r.worst.at_m)} from the first end: ${Math.round(r.worst.share * 100)}% of it is clear, and 60% is the usual aim.`)
    else out.push('The straight line clears the land by at least 60% of the Fresnel zone all the way.')
    if (r.diffraction_db >= 1) out.push(`About ${Math.round(r.diffraction_db)} dB is lost over the worst point.`)
    out.push(r.margin_db >= 0 ? `About ${Math.round(r.margin_db)} dB of signal to spare at the receiver, after ${r.fade_db} dB kept back for fading.` : `About ${Math.round(-r.margin_db)} dB short of what the receiver needs.`)
    if (r.raise_m > 0) out.push(`Raising both antennas by about ${Math.ceil(r.raise_m)} m would clear 60% of the zone.`)
    if (!plan.result.a.known_hw || !plan.result.b.known_hw) out.push('Typical power and antenna gain are assumed where the hardware is not known.')
    return out
  })
</script>

<div class="link">
  <div class="row"><strong class="grow">Link planner</strong><button class="mini" onclick={onclose} aria-label="Close">✕</button></div>
  {#if !plan?.b}<p class="small">Now right-click (or press and hold) the other end on the map, and choose "Plan the radio link to here", or use a node's "Link to this node" button.</p>
  {:else if plan.busy}<p class="small soft">Calculating…</p>
  {:else if plan.error}<p class="small">{plan.error}</p>
  {:else if r}
    <p class={'verdict ' + r.verdict}>{VERDICT[r.verdict]}</p>
    {#if shape}
      <svg viewBox="0 0 {W} {Hh}" width="100%" role="img" aria-label="The land between the two ends, the straight line and the Fresnel zone">
        <polygon points={shape.land} class="land" />
        <polyline points={shape.zone} class="zone" />
        <polyline points={shape.line} class="ray" />
        <line x1={shape.wx} x2={shape.wx} y1="0" y2={Hh} class="worst" />
      </svg>
      <p class="small soft">Brown: the land, with the earth's curve. Blue: the straight line between the antennas. Dashed: 60% of the first Fresnel zone below it. Red: the worst point.</p>
    {/if}
    <ul class="small">{#each reasons as s}<li>{s}</li>{/each}</ul>
    <form class="row wrap small" onsubmit={(e) => { e.preventDefault(); onheights(+ah, +bh) }}>
      <label class="row" style="margin:0">First antenna <input type="number" min="0.5" max="300" step="0.5" bind:value={ah} style="width:5em" /> m</label>
      <label class="row" style="margin:0">Other antenna <input type="number" min="0.5" max="300" step="0.5" bind:value={bh} style="width:5em" /> m</label>
      <button>Recalculate</button>
    </form>
    <p class="small soft">Heights above the ground. An estimate from the land only: trees, buildings and the antennas themselves are not known. Check it on the ground (the Wardrive plugin records what is really heard).</p>
  {/if}
</div>

<style>
  .link { display: flex; flex-direction: column; gap: 0.35em; }
  .verdict { font-weight: 600; margin: 0; } .verdict.good { color: var(--good, #2e7d32); } .verdict.maybe { color: var(--warn, #b26a00); } .verdict.unlikely { color: var(--bad, #c62828); }
  .land { fill: #a1887f; } .ray { fill: none; stroke: #1565c0; stroke-width: 1.5; } .zone { fill: none; stroke: #1565c0; stroke-width: 1; stroke-dasharray: 4 3; opacity: 0.8; }
  .worst { stroke: #c62828; stroke-width: 1; stroke-dasharray: 2 2; }
  ul { margin: 0; padding-left: 1.2em; } .wrap { flex-wrap: wrap; gap: 0.4em; }
</style>
