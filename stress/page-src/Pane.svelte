<script lang="ts">
  // The Network stress test plugin's pane: pick a radio and the nodes of a private channel, run the test, read the result.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (p: string, m = 'GET', b?: any) => meshfu.api(p, m, b)
  const say = (t: string) => meshfu.say(t), clock = (t: number) => meshfu.format.clock(t)
  async function attempt(fn: () => Promise<any>) { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  let allRadios = $state<any[]>([]), nodesBy = $state<Record<string, any[]>>({}), chansBy = $state<Record<string, any[]>>({})
  const nodeName = (radio: string, id: string) => { const n = (nodesBy[radio] || []).find((x: any) => x.node_id === id); return n?.nickname || n?.long_name || n?.short_name || id }
  async function forRadio(r: string) {
    if (!r) return
    if (!nodesBy[r]) nodesBy[r] = await meshfu.get('nodes', { radio: r }).catch(() => [])
    if (!chansBy[r]) chansBy[r] = await meshfu.get('channels', { radio: r }).catch(() => [])
  }

  const can = meshfu.me().role !== 'viewer'
  const radios = $derived(allRadios.filter((r: any) => r.state === 'connected'))
  let rid = $state(''), chan = $state(''), kind = $state('route'), rounds = $state(5), gap = $state(15), picked = $state<Record<string, boolean>>({}), v = $state<any>(null), members = $state<string[] | null>(null)
  $effect(() => { if (!radios.some((r) => r.id === rid)) rid = radios[0]?.id || '' })
  const radio = $derived(allRadios.find((r: any) => r.id === rid))
  $effect(() => { forRadio(rid) })
  const chans = $derived((chansBy[rid] || []).filter((c: any) => c.private))
  $effect(() => {
    const key = rid + '|' + chan
    members = null
    if (rid && chan !== '') attempt(async () => { const m = await meshfu.get('members', { radio: rid, channel: chan }); if (key === rid + '|' + chan) { members = m; picked = Object.fromEntries(m.map((id: string) => [id, true])) } })
  })
  const nodes = $derived((nodesBy[rid] || []).filter((n: any) => n.node_id !== radio?.me && (chan === '' || !members || members.includes(n.node_id))).sort((a: any, b: any) => (b.last_heard || 0) - (a.last_heard || 0)).slice(0, 80))
  const chosen = $derived(nodes.filter((n: any) => picked[n.node_id]).map((n: any) => n.node_id))
  const probes = $derived(chosen.length * rounds), minutes = $derived(Math.ceil((probes * gap) / 60))
  const load = async () => { v = (await api('/api/stress').catch(() => null)) || v }
  onMount(async () => { load(); allRadios = await meshfu.get('radios').catch(() => []); if (v?.radio) forRadio(v.radio) })
  const off = meshfu.on('changed', () => load())             // taken away when the pane closes
  onDestroy(() => { if (typeof off === 'function') off() })
  async function start() {
    if (!confirm(`Run the test?\n\nIt sends ${probes} probes on ${radio?.label}, one every ${gap} seconds (about ${minutes} minutes).${kind === 'message' ? ' Each probe is a direct message that the recipient will see.' : ' Route requests do not appear in anyone\'s chat.'}`)) return
    const out = await attempt(() => api('/api/stress', 'POST', { radio: rid, nodes: chosen, kind, rounds, gap_s: gap }))
    if (out) v = out
  }
  // the result table sorts by any column, either way; verdicts go from the best to the worst
  const RANK: Record<string, number> = { 'Stable': 0, 'Mostly stable': 1, 'Mostly stable (slow)': 2, 'Unstable': 3, 'Unreliable': 4, 'Unreachable': 5 }
  const resultSort = sorter<any>('stress-results', {
    node: { label: 'Node', get: (n) => nodeName(v?.radio, n.node_id) },
    verdict: { label: 'Verdict', get: (n) => RANK[n.verdict], kind: 'number' },
    answered: { label: 'Answered', get: (n) => n.answered, kind: 'number' },
    rate: { label: 'Rate', get: (n) => n.rate, kind: 'number' },
    median: { label: 'Median', get: (n) => n.median_s, kind: 'number' },
    worst: { label: 'Worst', get: (n) => n.worst_s, kind: 'number' },
    hops: { label: 'Hops', get: (n) => n.hops, kind: 'number' },
  }, 'node')
  const color = (w: string) => (w.startsWith('Stable') ? 'var(--ok)' : w.startsWith('Mostly') ? '#b7950b' : w === 'No data' ? 'var(--soft)' : 'var(--bad)')
  function csv() {
    const q = (x: unknown) => '"' + String(x ?? '').replace(/"/g, '""') + '"'
    const text = 'node,name,sent,answered,rate_percent,median_s,worst_s,hops,verdict\n' + v.nodes.map((n: any) => [n.node_id, nodeName(v.radio, n.node_id), n.sent, n.answered, n.rate, n.median_s, n.worst_s, n.hops, n.verdict].map(q).join(',')).join('\n') + '\n'
    const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([text], { type: 'text/csv' })); a.download = 'network-stress-test.csv'; a.click()
  }
</script>

<div class="page">
  <h2>Network stress test</h2>
  <p class="small soft">Probes the selected nodes round after round and measures how often and how fast they respond. Use it on a private channel's nodes to see how stable that network is. The test transmits, so it is paced and limited to 240 probes.</p>

  {#if can && !v?.running}
    <div class="card">
      <h3>New test</h3>
      <div class="row wrap">
        <label>Radio<select bind:value={rid}>{#each radios as r}<option value={r.id}>{r.label}</option>{:else}<option value="">No connected radio</option>{/each}</select></label>
        <label>Network<select bind:value={chan}><option value="">All nodes heard on this radio</option>{#each chans as c}<option value={String(c.index)}>🔒 {c.name || c.title}</option>{/each}</select></label>
        <label>Probe<select bind:value={kind}><option value="route">Route request (not shown in chats)</option><option value="message">Direct message with delivery receipt</option></select></label>
        <label>Rounds<select bind:value={rounds}>{#each [1, 3, 5, 10, 20] as n}<option value={n}>{n}</option>{/each}</select></label>
        <label>Gap between probes<select bind:value={gap}>{#each [10, 15, 30, 60, 120] as n}<option value={n}>{n} s</option>{/each}</select></label>
      </div>
      <div class="row small" style="margin-top:0.6em"><strong>Nodes ({chosen.length} of {nodes.length})</strong><button onclick={() => (picked = Object.fromEntries(nodes.map((n: any) => [n.node_id, true])))}>All</button><button onclick={() => (picked = {})}>None</button>
        {#if chan !== '' && members && !members.length}<span class="soft">No node has been heard on this channel yet.</span>{/if}</div>
      <div class="nodes">{#each nodes as n (n.node_id)}<label class="tick"><input type="checkbox" bind:checked={picked[n.node_id]} /> <span translate="no">{nodeName(rid, n.node_id)}</span></label>{/each}</div>
      <p class="row"><button class="primary" onclick={start} disabled={!chosen.length || probes > 240 || meshfu.dark()}>Start test</button>
        <span class="small" class:bad={probes > 240}><span>{`${probes === 1 ? '1 probe' : probes + ' probes'}, about ${minutes} min.`}</span>{#if probes > 240} <span>The limit is 240 probes. Use fewer rounds or nodes.</span>{/if}</span></p>
    </div>
  {/if}

  {#if v?.id}
    <div class="card">
      <div class="row wrap">
        <h3 class="grow" style="margin:0">{v.running ? `Running: round ${v.round} of ${v.rounds}` : 'Result'} <span class="small soft">· {v.kind === 'message' ? 'message probes' : 'route requests'} · started {clock(v.started)}</span></h3>
        {#if v.running && can}<button class="danger" onclick={async () => { v = (await attempt(() => api('/api/stress', 'DELETE'))) || v }}>Stop</button>{/if}
        {#if !v.running}<button onclick={csv}>Save as CSV</button>{/if}
      </div>
      <div class="row sum wrap">
        <div><div class="big" style="color:{color(v.verdict)}">{v.verdict}</div><div class="small soft">Network</div></div>
        <div><div class="big">{v.rate ?? '–'}{v.rate != null ? '%' : ''}</div><div class="small soft">Answered ({v.answered} of {v.sent})</div></div>
        <div><div class="big">{v.median_s ?? '–'}{v.median_s != null ? ' s' : ''}</div><div class="small soft">Median response time</div></div>
        <div><div class="big">{v.sent} / {v.total}</div><div class="small soft">Probes sent</div></div>
      </div>
      {#if v.note}<p class="small soft">{v.note}</p>{/if}
      <div class="scroll"><table>
        <thead><tr><SortTh s={resultSort} key="node" /><SortTh s={resultSort} key="verdict" /><SortTh s={resultSort} key="answered" /><SortTh s={resultSort} key="rate" /><SortTh s={resultSort} key="median" /><SortTh s={resultSort} key="worst" /><SortTh s={resultSort} key="hops" /></tr></thead>
        <tbody>
          {#each resultSort.sort(v.nodes) as n (n.node_id)}
            <tr><td><button class="link" onclick={() => meshfu.open({ node: { radio: v.radio, id: n.node_id } })}>{nodeName(v.radio, n.node_id)}</button></td>
              <td style="color:{color(n.verdict)};font-weight:600">{n.verdict}</td><td>{n.answered} of {n.sent}</td><td>{n.rate ?? '–'}{n.rate != null ? '%' : ''}</td>
              <td>{n.median_s ?? '–'}{n.median_s != null ? ' s' : ''}</td><td>{n.worst_s ?? '–'}{n.worst_s != null ? ' s' : ''}</td><td>{n.hops ?? '–'}</td></tr>
          {/each}
        </tbody>
      </table></div>
      <p class="small soft">Stable: at least 95% answered with a median under 20 s. Mostly stable: at least 80%. Unstable: at least 50%. A probe with no answer in 75 s counts as failed.</p>
    </div>
  {:else if !can}<p class="soft">No test has been run yet. Operators and administrators can run one.</p>{/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 64em; }
  .wrap { flex-wrap: wrap; align-items: flex-end; } .card label { margin: 0; min-width: 10em; }
  .nodes { display: flex; flex-wrap: wrap; gap: 0.2em 1em; max-height: 12em; overflow-y: auto; padding: 0.4em 0; }
  .tick { display: inline-flex; gap: 0.3em; align-items: center; color: var(--ink); margin: 0; min-width: 0; } .tick input { width: auto; }
  .sum { gap: 2em; margin: 0.8em 0; } .big { font-size: 1.7em; font-weight: 600; }
  table { border-collapse: collapse; width: 100%; } table :global(th) { text-align: left; font-weight: normal; color: var(--soft); font-size: 0.85em; } td, table :global(th) { padding: 0.3em 0.8em 0.3em 0; border-bottom: 1px solid var(--line); }
  .scroll { overflow-x: auto; min-width: 0; } td { white-space: nowrap; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline; }
</style>
