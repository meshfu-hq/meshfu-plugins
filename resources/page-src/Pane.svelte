<script lang="ts">
  // The Resources plugin's pane: what MeshFu, its radios and the servers it manages cost this machine.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  // Form: headline figures as tiles, then one table where a bar shows each part's share of the machine's memory
  // (one color: it is a magnitude), then two small charts of the last half hour, each with its own scale.
  import { onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string) => meshfu.api(path)

  let v: any = $state(null), failed = $state(false)
  async function load() { try { v = await api('/api/resources'); failed = false } catch { failed = true } }
  load()
  const timer = setInterval(load, 10000)
  onDestroy(() => clearInterval(timer))

  const m = $derived(v?.machine || {})
  const sum = (rows: any[], k: string) => rows.reduce((a, r) => a + (r[k] || 0), 0)
  const meshfuMb = $derived(v ? sum(v.meshfu, 'memory_mb') : 0), meshfuCpu = $derived(v ? sum(v.meshfu, 'cpu') : 0)
  const serversMb = $derived(v ? sum(v.servers, 'memory_mb') : 0), serversCpu = $derived(v ? sum(v.servers, 'cpu') : 0)
  const mb = (x: number | null | undefined) => (x == null ? '–' : x >= 1024 ? (x / 1024).toFixed(1) + ' GB' : Math.round(x) + ' MB')
  const pct = (x: number | null | undefined) => (x == null ? '–' : (x < 10 ? x.toFixed(1) : Math.round(x)) + ' %')
  const share = (x: number | null | undefined) => (m.memory_total_mb && x ? Math.max(0.4, Math.min(100, (x / m.memory_total_mb) * 100)) : 0)
  const kindName = (r: any) => r.kind_name || r.kind

  // both tables sort by any column, either way; the totals stay at the bottom. The servers' table sorts the servers
  // among themselves and each server's containers within it (a column a server has no value for keeps the servers' order).
  const partSort = sorter<any>('resources-parts', {
    name: { label: 'Part', get: (r) => r.name },
    kind: { label: 'Kind', get: (r) => kindName(r) },
    cpu: { label: 'Processor', get: (r) => (r.kind !== 'server' && !r.running ? null : r.cpu), kind: 'number' },
    mem: { label: 'Memory', get: (r) => r.memory_mb, kind: 'number' },
  }, 'name')
  const serverSort = sorter<any>('resources-servers', {
    server: { label: 'Server', get: (x) => (x.containers ? x.name : null) },
    container: { label: 'Container', get: (x) => (x.containers ? null : x.name) },
    cpu: { label: 'Processor', get: (x) => (x.containers || x.running ? x.cpu : null), kind: 'number' },
    mem: { label: 'Memory', get: (x) => (x.containers || x.running ? x.memory_mb : null), kind: 'number' },
  }, 'server')

  // a small line chart of one series: [t, value][]
  function chart(points: [number, number][]) {
    const pts = points.filter((p) => p[1] != null)
    if (pts.length < 2) return null
    const t0 = pts[0][0], t1 = pts[pts.length - 1][0], hi = Math.max(...pts.map((p) => p[1])) * 1.15 || 1
    const x = (t: number) => ((t - t0) / Math.max(1, t1 - t0)) * 300, y = (val: number) => 58 - (val / hi) * 54
    return { d: 'M' + pts.map((p) => `${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`).join('L'), area: `M0 60L` + pts.map((p) => `${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`).join('L') + 'L300 60Z',
      pts: pts.map((p) => ({ x: x(p[0]), y: y(p[1]), t: p[0], v: p[1] })), hi, last: pts[pts.length - 1][1], from: t0, to: t1 }
  }
  const hist = $derived(v?.history || [])
  const cMeshfu = $derived(chart(hist.map((h: any) => [h.t, h.meshfu_mb])))
  const cServers = $derived(chart(hist.filter((h: any) => h.servers_mb != null).map((h: any) => [h.t, h.servers_mb])))
  const clock = (t: number) => meshfu.format.clock(t)
</script>

<div class="page">
  <h2>Resources</h2>
  {#if !v}<p class="soft">{failed ? 'The figures could not be read.' : 'Reading…'}</p>
  {:else}
    <div class="tiles">
      <div class="tile"><span class="lab">Processor, whole machine</span><strong>{pct(m.busy)}</strong><span class="small soft">{m.load != null ? `Of ${m.cores} cores · load average ${m.load}` : `Of ${m.cores} cores`}</span></div>
      <div class="tile"><span class="lab">Memory, whole machine</span><strong>{mb(m.memory_used_mb)}</strong><span class="small soft">{`In use, of ${mb(m.memory_total_mb)}`}</span></div>
      <div class="tile"><span class="lab">MeshFu and its radios</span><strong>{mb(meshfuMb)}</strong><span class="small soft">{`${pct(meshfuCpu)} of one core`}</span></div>
      <div class="tile"><span class="lab">Servers MeshFu manages</span><strong>{v.containers_asked ? mb(serversMb) : '–'}</strong><span class="small soft">{v.containers_asked ? `${pct(serversCpu)} of one core` : v.servers.length || v.note ? 'Being read…' : 'None set up'}</span></div>
      <div class="tile"><span class="lab">Disk, where the data is</span><strong>{m.disk_free_gb ?? '–'} GB</strong><span class="small soft">{`Free, of ${m.disk_total_gb ?? '–'} GB`}</span></div>
    </div>
    <p class="small soft"><span>{`Processor figures for a part are shares of one core: 100 % is one core fully busy, and this machine has ${m.cores * 100} % to give.`}</span> <span>{`Updated every ${v.every_s} seconds; servers every 30.`}</span></p>

    <div class="card">
      <h3>MeshFu</h3>
      <table><thead><tr><SortTh s={partSort} key="name" /><SortTh s={partSort} key="kind" /><SortTh s={partSort} key="cpu" /><SortTh s={partSort} key="mem" /><th class="barcol"><span class="sr">Share of the machine's memory</span></th></tr></thead><tbody>
        {#each partSort.sort(v.meshfu) as r (r.id)}
          <tr title={`${r.name}: ${mb(r.memory_mb)}, ${pct(r.cpu)} of one core`}><td translate="no">{r.name}</td><td>{kindName(r)}</td>
            <td class="num">{r.kind !== 'server' && !r.running ? 'not running' : pct(r.cpu)}</td><td class="num">{mb(r.memory_mb)}</td>
            <td class="barcol"><span class="bar" style="width:{share(r.memory_mb)}%"></span></td></tr>
        {/each}
        <tr class="total"><td>Together</td><td></td><td class="num">{pct(meshfuCpu)}</td><td class="num">{mb(meshfuMb)}</td><td class="barcol"><span class="bar" style="width:{share(meshfuMb)}%"></span></td></tr>
      </tbody></table>
      <p class="small soft">A kind of radio that is disabled, or has no radio added, runs nothing and is not in this list.</p>
    </div>

    <div class="card">
      <h3>TAK, voice and video servers</h3>
      {#if v.note}<p class="small bad">{v.note}</p>
      {:else if !v.servers.length && v.containers_asked}<p class="soft">None is set up. The TAK installer and the Voice and Video relay plugins add them.</p>
      {:else if !v.containers_asked}<p class="soft">Being read…</p>
      {:else}
        <table><thead><tr><SortTh s={serverSort} key="server" /><SortTh s={serverSort} key="container" /><SortTh s={serverSort} key="cpu" /><SortTh s={serverSort} key="mem" /><th class="barcol"><span class="sr">Share of the machine's memory</span></th></tr></thead><tbody>
          {#each serverSort.sort(v.servers) as s (s.id)}
            {#each serverSort.sort(s.containers) as c, i (c.name)}
              <tr title={`${c.name}: ${c.running ? mb(c.memory_mb) + ', ' + pct(c.cpu) + ' of one core' : 'not running'}`}><td>{#if i === 0}<strong translate="no">{s.name}</strong><div class="small soft">{s.kind_name}</div>{/if}</td><td translate="no">{c.name}</td>
                <td class="num">{c.running ? pct(c.cpu) : 'not running'}</td><td class="num">{c.running ? mb(c.memory_mb) : ''}</td><td class="barcol"><span class="bar" style="width:{share(c.memory_mb)}%"></span></td></tr>
            {/each}
            {#if s.containers.length > 1}<tr class="sub"><td></td><td>{s.running} of {s.containers.length} running</td><td class="num">{pct(s.cpu)}</td><td class="num">{mb(s.memory_mb)}</td><td class="barcol"><span class="bar" style="width:{share(s.memory_mb)}%"></span></td></tr>{/if}
          {/each}
          <tr class="total"><td>Together</td><td></td><td class="num">{pct(serversCpu)}</td><td class="num">{mb(serversMb)}</td><td class="barcol"><span class="bar" style="width:{share(serversMb)}%"></span></td></tr>
        </tbody></table>
        <p class="small soft">Stopping a server under its management plugin frees what it uses here.</p>
      {/if}
    </div>

    <div class="charts">
      {#each [['MeshFu and its radios: memory', cMeshfu], ['Managed servers: memory', cServers]] as [title, c] (title)}
        <div class="card"><h3>{title}</h3>
          {#if c}
            <svg viewBox="0 0 300 60" preserveAspectRatio="none" role="img" aria-label={`${title}, from ${clock((c as any).from)} to ${clock((c as any).to)}; now ${mb((c as any).last)}`}>
              <path d={(c as any).area} class="area" /><path d={(c as any).d} class="line" />
              {#each (c as any).pts as p}<circle cx={p.x} cy={p.y} r="5" class="hit"><title>{clock(p.t)}: {mb(p.v)}</title></circle>{/each}
            </svg>
            <div class="row small soft"><span>{clock((c as any).from)}</span><span class="grow"></span><span>{`now ${mb((c as any).last)} · top of chart ${mb((c as any).hi)}`}</span></div>
          {:else}<p class="soft small">{String(title).startsWith('Managed') ? 'Shown while this page is open and a server is set up.' : 'Collecting…'}</p>{/if}
        </div>
      {/each}
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 64em; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(12em, 1fr)); gap: 0.6em; }
  .tile { border: 1px solid var(--line); border-radius: 8px; background: var(--panel); padding: 0.6em 0.8em; display: flex; flex-direction: column; gap: 0.1em; }
  .tile strong { font-size: 1.5em; font-variant-numeric: tabular-nums; }
  .lab { font-size: 0.78em; color: var(--soft, inherit); opacity: 0.8; }
  table { border-collapse: collapse; width: 100%; font-size: 0.93em; font-variant-numeric: tabular-nums; }
  table :global(th), td { text-align: left; padding: 0.3em 0.7em 0.3em 0; border-bottom: 1px solid var(--line); vertical-align: top; }
  table :global(th) { font-size: 0.8em; font-weight: 600; opacity: 0.75; }
  .num, table :global(th:nth-child(3)), table :global(th:nth-child(4)) { text-align: right; white-space: nowrap; }
  .barcol { width: 30%; min-width: 6em; padding-right: 0; vertical-align: middle; }
  .bar { display: block; height: 0.7em; border-radius: 0 4px 4px 0; background: var(--accent); }
  .total td { font-weight: 600; border-bottom: 0; } .sub td { font-size: 0.9em; opacity: 0.85; }
  .charts { display: grid; grid-template-columns: repeat(auto-fit, minmax(18em, 1fr)); gap: 0.8em; }
  svg { width: 100%; height: 5em; display: block; }
  .line { fill: none; stroke: var(--accent); stroke-width: 2; vector-effect: non-scaling-stroke; }
  .area { fill: color-mix(in srgb, var(--accent) 16%, transparent); }
  .hit { fill: transparent; } .hit:hover { fill: var(--accent); }
  .sr { position: absolute; left: -999em; }
</style>
