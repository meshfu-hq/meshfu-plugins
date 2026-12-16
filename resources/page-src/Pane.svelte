<script lang="ts">
  // The Resources plugin's pane: what MeshFu, its radios and the servers it manages cost this machine.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  // Form: headline figures as tiles, then one table where a bar shows each part's share of the machine's memory
  // (one color: it is a magnitude), then the plugins, the ports and the network interfaces, then two small charts of
  // the last half hour, each with its own scale. Every table scrolls inside itself on a narrow screen.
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

  // plugins, ports and network: each table sorts by any of its columns too
  const bytes = (x: number | null | undefined) => (x == null ? '–' : x >= 1e9 ? (x / 1e9).toFixed(1) + ' GB' : x >= 1e6 ? (x / 1e6).toFixed(1) + ' MB' : x >= 1e3 ? (x / 1e3).toFixed(1) + ' kB' : Math.round(x) + ' B')
  const rate = (x: number | null | undefined) => (x == null ? '–' : bytes(x) + '/s')
  const trustName: Record<string, string> = { official: 'Official', approved: 'Approved', unchecked: 'Unchecked' }
  const plugCpu = (p: any) => (p.inside || !p.running ? null : p.cpu)
  const plugins = $derived(v?.plugins || [])
  const own = $derived(plugins.filter((p: any) => !p.inside && p.running))
  const pluginsMb = $derived(sum(own, 'memory_mb')), pluginsCpu = $derived(sum(own, 'cpu'))
  const pluginSort = sorter<any>('resources-plugins', {
    name: { label: 'Plugin', get: (p) => p.name },
    trust: { label: 'Trust', get: (p) => trustName[p.trust] || p.trust },
    cpu: { label: 'Processor', get: plugCpu, kind: 'number' },
    mem: { label: 'Memory', get: (p) => (p.inside ? null : p.memory_mb), kind: 'number' },
  }, 'name')

  const anyAddr = (a: string) => a === '0.0.0.0' || a === '::'
  const addrText = (r: any) => (anyAddr(r.address) ? `All (IPv${r.ipv})` : r.address)
  const ownerText = (o: any) => (o.owner_kind === 'radio' ? `Radio ${o.owner}` : o.owner_kind === 'plugin' ? `Plugin ${o.owner}` : o.owner_kind === 'other' ? 'Other' : 'MeshFu server')
  const portSort = sorter<any>('resources-ports', {
    port: { label: 'Port', get: (r) => r.port, kind: 'number' },
    proto: { label: 'Protocol', get: (r) => r.proto },
    addr: { label: 'Address', get: (r) => addrText(r) },
    owner: { label: 'Used by', get: (r) => ownerText(r) },
    conns: { label: 'Connections', get: (r) => r.connections, kind: 'number' },
  }, 'port')
  const outgoing = $derived((v?.outgoing || []).filter((o: any) => o.outgoing > 0))
  const outTotal = $derived(sum(v?.outgoing || [], 'outgoing'))

  const network = $derived(v?.network || [])
  const netIn = $derived(sum(network, 'rx_per_s')), netOut = $derived(sum(network, 'tx_per_s'))
  const netKnown = $derived(network.some((i: any) => i.rx_per_s != null))
  const netSort = sorter<any>('resources-network', {
    name: { label: 'Interface', get: (i) => i.name },
    rin: { label: 'In now', get: (i) => i.rx_per_s, kind: 'number' },
    rout: { label: 'Out now', get: (i) => i.tx_per_s, kind: 'number' },
    tin: { label: 'In total', get: (i) => i.rx_bytes, kind: 'number' },
    tout: { label: 'Out total', get: (i) => i.tx_bytes, kind: 'number' },
  }, 'name')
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
      <div class="tile"><span class="lab">Network now</span><strong>{netKnown ? rate(netIn) : '–'}</strong><span class="small soft">{netKnown ? `In; out ${rate(netOut)}` : 'Measuring…'}</span></div>
      <div class="tile"><span class="lab">Disk, where the data is</span><strong>{m.disk_free_gb ?? '–'} GB</strong><span class="small soft">{`Free, of ${m.disk_total_gb ?? '–'} GB`}</span></div>
    </div>
    <p class="small soft"><span>{`Processor figures for a part are shares of one core: 100 % is one core fully busy, and this machine has ${m.cores * 100} % to give.`}</span> <span>{`Updated every ${v.every_s} seconds; servers every 30.`}</span></p>

    <div class="card">
      <h3>MeshFu</h3>
      <div class="scroll"><table><thead><tr><SortTh s={partSort} key="name" /><SortTh s={partSort} key="kind" /><SortTh s={partSort} key="cpu" /><SortTh s={partSort} key="mem" /><th class="barcol"><span class="sr">Share of the machine's memory</span></th></tr></thead><tbody>
        {#each partSort.sort(v.meshfu) as r (r.id)}
          <tr title={`${r.name}: ${mb(r.memory_mb)}, ${pct(r.cpu)} of one core`}><td translate="no">{r.name}</td><td>{kindName(r)}</td>
            <td class="num">{r.kind !== 'server' && !r.running ? 'not running' : pct(r.cpu)}</td><td class="num">{mb(r.memory_mb)}</td>
            <td class="barcol"><span class="bar" style="width:{share(r.memory_mb)}%"></span></td></tr>
        {/each}
        <tr class="total"><td>Together</td><td></td><td class="num">{pct(meshfuCpu)}</td><td class="num">{mb(meshfuMb)}</td><td class="barcol"><span class="bar" style="width:{share(meshfuMb)}%"></span></td></tr>
      </tbody></table></div>
      <p class="small soft">A kind of radio that is disabled, or has no radio added, runs nothing and is not in this list.</p>
    </div>

    <div class="card">
      <h3>Plugins</h3>
      {#if !plugins.length}<p class="soft">No plugin with a server part is on.</p>
      {:else}
        <div class="scroll"><table><thead><tr><SortTh s={pluginSort} key="name" /><SortTh s={pluginSort} key="trust" /><SortTh s={pluginSort} key="cpu" /><SortTh s={pluginSort} key="mem" /></tr></thead><tbody>
          {#each pluginSort.sort(plugins) as p (p.id)}
            <tr title={p.inside ? `${p.name}: inside MeshFu` : p.running ? `${p.name}: ${mb(p.memory_mb)}, ${pct(p.cpu)} of one core, ${p.processes} ${p.processes === 1 ? 'process' : 'processes'}` : `${p.name}: not running`}>
              <td translate="no">{p.name}</td><td>{trustName[p.trust] || p.trust}</td>
              {#if p.inside}<td class="num soft" colspan="2">inside MeshFu</td>
              {:else if !p.running}<td class="num soft" colspan="2">not running</td>
              {:else}<td class="num">{pct(p.cpu)}</td><td class="num">{mb(p.memory_mb)}</td>{/if}
            </tr>
          {/each}
          {#if own.length}<tr class="total"><td>Own processes together</td><td></td><td class="num">{pct(pluginsCpu)}</td><td class="num">{mb(pluginsMb)}</td></tr>{/if}
        </tbody></table></div>
        <p class="small soft">A plugin inside MeshFu runs in the server's own process: its share is in the server's figures above. The others run in their own process; what that process starts is counted with it.</p>
      {/if}
    </div>

    <div class="card">
      <h3>Ports</h3>
      {#if !(v.ports || []).length}<p class="soft">No open ports found.</p>
      {:else}
        <div class="scroll"><table class="ports"><thead><tr><SortTh s={portSort} key="port" /><SortTh s={portSort} key="proto" /><SortTh s={portSort} key="addr" /><SortTh s={portSort} key="owner" /><SortTh s={portSort} key="conns" /></tr></thead><tbody>
          {#each portSort.sort(v.ports) as r, i (`${r.proto}-${r.ipv}-${r.address}-${r.port}-${r.owner_kind}-${r.owner}-${i}`)}
            <tr><td class="num">{r.port}</td><td>{r.proto}</td><td translate="no">{addrText(r)}</td><td translate="no">{ownerText(r)}</td><td class="num">{r.connections ?? '–'}</td></tr>
          {/each}
        </tbody></table></div>
      {/if}
      <p class="small soft">{`${(v.ports || []).length} ${(v.ports || []).length === 1 ? 'port' : 'ports'}. Connections: TCP connections to the port now (UDP has none). Outgoing connections now: ${outTotal}`}{#if outgoing.length}{' ('}{outgoing.map((o: any) => `${ownerText(o)} ${o.outgoing}`).join(', ')}{')'}{/if}.</p>
    </div>

    <div class="card">
      <h3>Network</h3>
      {#if !network.length}<p class="soft">No network interface found.</p>
      {:else}
        <div class="scroll"><table class="net"><thead><tr><SortTh s={netSort} key="name" /><SortTh s={netSort} key="rin" /><SortTh s={netSort} key="rout" /><SortTh s={netSort} key="tin" /><SortTh s={netSort} key="tout" /></tr></thead><tbody>
          {#each netSort.sort(network) as i (i.name)}
            <tr title={`${i.name}: ${i.rx_packets} packets in, ${i.tx_packets} out`}><td translate="no">{i.name}</td><td class="num">{rate(i.rx_per_s)}</td><td class="num">{rate(i.tx_per_s)}</td><td class="num">{bytes(i.rx_bytes)}</td><td class="num">{bytes(i.tx_bytes)}</td></tr>
          {/each}
        </tbody></table></div>
        <p class="small soft">Totals since the interface came up. In a container these are the container's own interfaces.</p>
      {/if}
    </div>

    <div class="card">
      <h3>TAK, voice and video servers</h3>
      {#if v.note}<p class="small bad">{v.note}</p>
      {:else if !v.servers.length && v.containers_asked}<p class="soft">None is set up. TAK server management, Voice and Video relay add them.</p>
      {:else if !v.containers_asked}<p class="soft">Being read…</p>
      {:else}
        <div class="scroll"><table><thead><tr><SortTh s={serverSort} key="server" /><SortTh s={serverSort} key="container" /><SortTh s={serverSort} key="cpu" /><SortTh s={serverSort} key="mem" /><th class="barcol"><span class="sr">Share of the machine's memory</span></th></tr></thead><tbody>
          {#each serverSort.sort(v.servers) as s (s.id)}
            {#each serverSort.sort(s.containers) as c, i (c.name)}
              <tr title={`${c.name}: ${c.running ? mb(c.memory_mb) + ', ' + pct(c.cpu) + ' of one core' : 'not running'}`}><td>{#if i === 0}<strong translate="no">{s.name}</strong><div class="small soft">{s.kind_name}</div>{/if}</td><td translate="no">{c.name}</td>
                <td class="num">{c.running ? pct(c.cpu) : 'not running'}</td><td class="num">{c.running ? mb(c.memory_mb) : ''}</td><td class="barcol"><span class="bar" style="width:{share(c.memory_mb)}%"></span></td></tr>
            {/each}
            {#if s.containers.length > 1}<tr class="sub"><td></td><td>{s.running} of {s.containers.length} running</td><td class="num">{pct(s.cpu)}</td><td class="num">{mb(s.memory_mb)}</td><td class="barcol"><span class="bar" style="width:{share(s.memory_mb)}%"></span></td></tr>{/if}
          {/each}
          <tr class="total"><td>Together</td><td></td><td class="num">{pct(serversCpu)}</td><td class="num">{mb(serversMb)}</td><td class="barcol"><span class="bar" style="width:{share(serversMb)}%"></span></td></tr>
        </tbody></table></div>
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
  .scroll { overflow-x: auto; max-width: 100%; }
  .ports :global(th:nth-child(3)), .ports :global(th:nth-child(4)) { text-align: left; }
  .ports :global(th:nth-child(1)), .ports :global(th:nth-child(5)), .net :global(th:not(:first-child)) { text-align: right; }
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
