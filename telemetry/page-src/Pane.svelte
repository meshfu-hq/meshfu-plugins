<script lang="ts">
  // The Telemetry plugin's pane: what every node reports about itself. A fleet table of the newest readings, and
  // one kind of reading over time with a line for each node (drawn with uPlot).
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import uPlot from 'uplot'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import Power from './Power.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string) => meshfu.api(path)
  const F = meshfu.format
  let radios = $state<any[]>([]), tempUnit = $state(meshfu.prefs().tempUnit)

  const NAMES: Record<string, string> = { battery: 'Battery', voltage: 'Voltage', channel_utilization: 'Channel use', air_util_tx: 'Airtime sending', temperature: 'Temperature', relative_humidity: 'Humidity',
    barometric_pressure: 'Pressure', snr: 'Signal to noise', rssi: 'Signal strength', noise_floor: 'Noise floor', uptime_seconds: 'Uptime', current: 'Current', lux: 'Light', iaq: 'Air quality index',
    gas_resistance: 'Gas resistance', wind_speed: 'Wind', wind_gust: 'Wind gusts', wind_direction: 'Wind direction', rain_total: 'Rain (total)', rain_rate: 'Rain rate',
    uv_index: 'UV index', soil_moisture: 'Soil moisture', tire_pressure: 'Tire pressure', battery_ok: 'Sensor battery', setpoint: 'Set point', co2: 'CO₂', depth: 'Depth', power: 'Power',
    num_online_nodes: 'Nodes online', num_total_nodes: 'Nodes known', num_packets_rx: 'Packets received', num_packets_tx: 'Packets sent', num_packets_rx_bad: 'Bad packets', num_rx_dupe: 'Duplicate packets' }
  const title = (k: string) => NAMES[k] || k.replace(/_/g, ' ')
  const COLS = ['battery', 'voltage', 'channel_utilization', 'air_util_tx', 'temperature', 'relative_humidity', 'barometric_pressure', 'snr']
  const COLORS = ['#2563eb', '#dc2626', '#16a34a', '#d97706', '#7c3aed', '#0d9488', '#db2777', '#65a30d', '#0891b2', '#ea580c', '#4f46e5', '#b91c1c']
  let data = $state<any>(null), radio = $state(''), key = $state('battery'), hours = $state(24), picked = $state<string[]>([]), series = $state<any>(null), find = $state('')
  let box = $state<HTMLDivElement>(), plot: uPlot | null = null, timer: ReturnType<typeof setInterval>
  const cols = $derived(COLS.filter((c) => data?.keys.some((k: any) => k.key === c)))
  // the fleet table sorts by any column it shows, either way (the chart tick is not a reading)
  const fleetSort = sorter<any>('telemetry-fleet', {
    name: { label: 'Node', get: (n) => n.name },
    ...Object.fromEntries(COLS.map((c) => [c, { label: title(c), get: (n: any) => n.values[c]?.v, kind: 'number' as const }])),
    t: { label: 'Last reading', get: (n) => n.t, kind: 'time' },
  }, 't')
  // which nodes are shown: the ones labeled ours, the team's, those heard on chosen channels, and others added by hand;
  // with none of these chosen, every node. Kept for this person (the plugin's own store).
  const idOf = (n: any) => n.radio_id + '|' + n.node_id
  let which = $state<{ owned: boolean; team: boolean; channels: string[]; also: string[] }>({ owned: false, team: false, channels: [], also: [] })
  let adding = $state('')
  const chanKey = (c: any) => c.radio_id + '|' + c.index
  const narrowed = $derived(which.owned || which.team || which.channels.length > 0 || which.also.length > 0)
  const onChannels = $derived(new Set<string>((data?.channels || []).filter((c: any) => which.channels.includes(chanKey(c))).flatMap((c: any) => c.members.map((m: string) => c.radio_id + '|' + m))))
  const wanted = (n: any) => !narrowed || (which.owned && n.owned) || (which.team && n.team) || onChannels.has(idOf(n)) || which.also.includes(idOf(n))
  const shownNodes = $derived((data?.nodes || []).filter(wanted))
  const keep = () => { meshfu.store?.set?.('show', $state.snapshot(which)) }
  function toggleChannel(c: any) { const k = chanKey(c); which.channels = which.channels.includes(k) ? which.channels.filter((x) => x !== k) : [...which.channels, k]; keep() }
  function addNode() {
    const n = (data?.nodes || []).find((x: any) => x.name === adding || x.node_id === adding)
    if (!n) { meshfu.say('Choose a node from the list.'); return }
    if (!which.also.includes(idOf(n))) which.also = [...which.also, idOf(n)]
    adding = ''; keep()
  }
  const nameOf = (id: string) => (data?.nodes || []).find((n: any) => idOf(n) === id)?.name || id.split('|')[1]
  // the chart draws the nodes selected in the table; with none ticked and the list narrowed, the nodes shown
  const charted = $derived(picked.length ? picked : narrowed ? shownNodes.slice(0, 40).map((n: any) => n.node_id) : [])
  const rows = $derived(fleetSort.sort(shownNodes.filter((n: any) => !find || (n.name + n.node_id).toLowerCase().includes(find.toLowerCase()))))

  function show(k: string, v: number | undefined) {
    if (v == null) return ''
    if (k === 'temperature' || k === 'setpoint' || /^temperature_\d$/.test(k)) return F.temp(v)
    if (k === 'battery_ok') return v === 1 ? 'OK' : v === 0 ? 'Low' : Math.round(v * 100) + ' %'      // wireless sensors: good or low, or a level
    if (k === 'uptime_seconds') return v > 172800 ? Math.round(v / 86400) + ' d' : Math.round(v / 3600) + ' h'
    const unit = data?.keys.find((x: any) => x.key === k)?.unit || ''
    return (Math.abs(v) >= 100 ? Math.round(v) : Math.round(v * 10) / 10) + (unit ? ' ' + unit : '')
  }
  const low = (k: string, v: number | undefined) => v != null && ((k === 'battery' && v <= 20) || (k === 'battery_ok' && v < 0.2) || (k === 'channel_utilization' && v >= 25) || (k === 'air_util_tx' && v >= 8) || (k === 'voltage' && v > 0 && v < 3.4))
  async function load() { try { data = await api('/api/telemetry' + (radio ? '?radio=' + radio : '')) } catch (e: any) { meshfu.say(e.message || String(e)) } }
  async function draw() {
    if (narrowed && !charted.length) { series = { lines: [] }; plot?.destroy(); plot = null; return }     // narrowed to nodes with no readings
    series = await api(`/api/telemetry/series?key=${key}&hours=${hours}${radio ? '&radio=' + radio : ''}${charted.length ? '&nodes=' + charted.map(encodeURIComponent).join(',') : ''}`).catch(() => null)
    plot?.destroy(); plot = null
    if (!series?.lines.length || !box) return
    const times = [...new Set<number>(series.lines.flatMap((l: any) => l.points.map((p: number[]) => p[0])))].sort((a, b) => a - b)
    const f = (key === 'temperature' || key === 'setpoint' || /^temperature_\d$/.test(key)) && tempUnit !== 'c' ? (v: number) => v * 9 / 5 + 32 : (v: number) => v
    const cols = series.lines.map((l: any) => { const m = new Map<number, number>(l.points); return times.map((t) => (m.has(t) ? f(m.get(t)!) : null)) })
    const ink = getComputedStyle(document.documentElement).getPropertyValue('--ink').trim() || '#222', line = getComputedStyle(document.documentElement).getPropertyValue('--line').trim() || '#ccc'
    // the time axis is the window asked for: left to itself, uPlot stretches the axis of a single reading over years
    const end = Date.now() / 1000, start = end - hours * 3600
    plot = new uPlot({ width: box.clientWidth, height: 320, tzDate: (ts) => new Date(ts * 1000), scales: { x: { time: true, range: () => [start, end] } },
      series: [{}, ...series.lines.map((l: any, i: number) => ({ label: l.name, stroke: COLORS[i % COLORS.length], width: 1.6, spanGaps: true, points: { show: l.points.length < 40 } }))],
      axes: [{ stroke: ink, grid: { stroke: line }, values: (_u: any, ticks: number[]) => ticks.map((ts) => F.midnight(ts) ? F.date(ts) : hours > 72 ? F.date(ts).slice(5) + ' ' + F.time(ts) : F.time(ts)) }, { stroke: ink, grid: { stroke: line } }], legend: { live: true } }, [times, ...cols] as any, box)
  }
  const toggle = (id: string) => { picked = picked.includes(id) ? picked.filter((x) => x !== id) : [...picked, id].slice(-12) }
  onMount(() => { meshfu.get('radios').then((r: any[]) => (radios = r)).catch(() => {})
    Promise.resolve(meshfu.store?.get?.('show')).then((v: any) => { if (v && typeof v === 'object') which = { owned: !!v.owned, team: !!v.team, channels: Array.isArray(v.channels) ? v.channels.map(String) : [], also: Array.isArray(v.also) ? v.also.map(String) : [] } }).catch(() => {})
    load().then(draw); timer = setInterval(() => { if (document.visibilityState === 'visible') { load(); tempUnit = meshfu.prefs().tempUnit } }, 60000) })
  onDestroy(() => { clearInterval(timer); plot?.destroy() })
  $effect(() => { void key; void hours; void radio; void charted.join(); void narrowed; void tempUnit; if (data) draw() })
</script>

<div class="page">
  <h2>Telemetry</h2>
  <div class="card">
    <div class="row wrap">
      <select bind:value={key} style="width:auto" aria-label="Reading">{#each data?.keys || [] as k}<option value={k.key}>{title(k.key)} ({k.nodes})</option>{/each}</select>
      <select bind:value={hours} style="width:auto" aria-label="Time span"><option value={6}>6 hours</option><option value={24}>24 hours</option><option value={72}>3 days</option><option value={168}>7 days</option><option value={720}>30 days</option></select>
      <select bind:value={radio} style="width:auto" aria-label="Radio" onchange={load}><option value="">All radios</option>{#each radios as r}<option value={r.id}>{r.label || r.id}</option>{/each}</select>
      <span class="grow small soft">{picked.length === 1 ? '1 node chosen' : picked.length ? `${picked.length} nodes chosen` : narrowed ? (shownNodes.length > 40 ? 'The first 40 of the nodes shown below' : 'The nodes shown below') : 'The 12 nodes with the most readings'}{#if picked.length} <button class="mini" onclick={() => (picked = [])}>Clear</button>{/if}</span>
      <a class="btn small" href={`/api/telemetry/series?format=csv&key=${key}&hours=${hours}${radio ? '&radio=' + radio : ''}${charted.length ? '&nodes=' + charted.map(encodeURIComponent).join(',') : ''}`} download>CSV</a>
    </div>
    <!-- which nodes: ours, the team's, a channel's, and others added by hand; none chosen shows every node -->
    <div class="pick" role="group" aria-label="Which nodes to show">
      <span class="small soft">Show</span>
      <label class="tick"><input type="checkbox" bind:checked={which.owned} onchange={keep} /> <span>Our nodes</span></label>
      <label class="tick"><input type="checkbox" bind:checked={which.team} onchange={keep} /> <span>Team nodes</span></label>
      {#each data?.channels || [] as c (chanKey(c))}
        <label class="tick"><input type="checkbox" checked={which.channels.includes(chanKey(c))} onchange={() => toggleChannel(c)} /> <span translate="no">{c.name}{radios.length > 1 ? ' · ' + c.radio : ''}</span></label>
      {/each}
    </div>
    <div class="pick">
      <form class="row" style="margin:0" onsubmit={(e) => { e.preventDefault(); addNode() }}>
        <input list="telemetry-nodes" bind:value={adding} placeholder="Add another node" aria-label="Add another node" style="width:13em" /><button>Add</button>
        <datalist id="telemetry-nodes">{#each data?.nodes || [] as n (idOf(n))}<option value={n.name}></option>{/each}</datalist>
      </form>
      {#each which.also as id (id)}<span class="chip" translate="no">{nameOf(id)} <button class="mini" onclick={() => { which.also = which.also.filter((x) => x !== id); keep() }} aria-label="Remove this node from the ones shown">×</button></span>{/each}
      {#if narrowed}<button class="mini" onclick={() => { which = { owned: false, team: false, channels: [], also: [] }; keep() }}>Show every node</button>{/if}
    </div>
    <p class="small soft">{narrowed ? 'Showing the selected nodes and the ones added. With nothing selected, every node is shown.' : 'Every node is shown. Select our nodes, the team, or a channel to show only those, and add any other node by name.'}</p>
    <div bind:this={box} class="plot" translate="no"></div>
    {#if series && !series.lines.length}<p class="soft">No readings of this kind in that time.</p>{/if}
  </div>
  <div class="card">
    <div class="row wrap"><h3 class="grow" style="margin:0">{rows.length === 1 ? 'Newest readings (1 node)' : `Newest readings (${rows.length} nodes)`}</h3><input bind:value={find} placeholder="Find a node" style="width:12em" aria-label="Find a node" /></div>
    <div class="scroll"><table class="small">
      <thead><tr><th></th><SortTh s={fleetSort} key="name" />{#each cols as c}<SortTh s={fleetSort} key={c} />{/each}<SortTh s={fleetSort} key="t" /></tr></thead>
      <tbody>{#each rows.slice(0, 400) as n (n.radio_id + n.node_id)}
        <tr><td><input type="checkbox" checked={picked.includes(n.node_id)} onchange={() => toggle(n.node_id)} aria-label="Chart this node" style="width:auto" /></td>
          <td><button class="link" translate="no" onclick={() => meshfu.open({ node: { radio: n.radio_id, id: n.node_id } })}>{n.name}</button></td>
          {#each cols as c}<td class:low={low(c, n.values[c]?.v)}>{show(c, n.values[c]?.v)}</td>{/each}<td class="soft">{F.ago(n.t)}</td></tr>
      {:else}<tr><td colspan={cols.length + 3} class="soft">{data ? 'No readings yet. Nodes report on their own schedule; a node\'s details box can also ask for them.' : 'Loading…'}</td></tr>{/each}</tbody>
    </table></div>
    <p class="small soft">Select nodes to compare them in the chart. Values in red: battery at or below 20%, channel use at or above 25%, airtime at or above 8%, voltage below 3.4 V.</p>
  </div>
  <Power {meshfu} />
  <div class="card small">
    <h3>Grafana and other tools</h3>
    <p>The newest readings are served in the Prometheus format at this address:</p>
    <p><code translate="no">{location.origin}/api/telemetry/prometheus</code></p>
    <p>{`Point a Prometheus scrape job at it with an API token as the bearer token, then add Prometheus as a data source in Grafana. The metric is ${'meshfu_reading'} with the labels radio, node, name and kind.`}</p>
  </div>
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; min-width: 0; } .wrap { flex-wrap: wrap; }
  .pick { display: flex; flex-wrap: wrap; gap: 0.3em 1em; align-items: center; margin-top: 0.5em; }
  .tick { display: inline-flex; gap: 0.35em; align-items: center; margin: 0; color: var(--ink); } .tick input { width: auto; margin: 0; }
  .chip { display: inline-flex; gap: 0.3em; align-items: center; border: 1px solid var(--line); border-radius: 999px; padding: 0.05em 0.3em 0.05em 0.6em; }
  .plot { margin-top: 0.6em; min-height: 40px; } .scroll { overflow-x: auto; max-height: 60vh; overflow-y: auto; margin-top: 0.5em; }
  table { width: 100%; border-collapse: collapse; white-space: nowrap; } table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); } table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); } .low { color: var(--bad, #dc2626); font-weight: 600; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; } .btn { border: 1px solid var(--line); border-radius: 6px; padding: 0.2em 0.6em; text-decoration: none; color: var(--ink); }
  :global(.plot .u-legend) { font-size: 0.8em; } :global(.plot .u-legend .u-series > *) { padding: 1px 4px; }
</style>
