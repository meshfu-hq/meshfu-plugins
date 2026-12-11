<script lang="ts">
  // Net control: a roll call as on a voice net. Who checked in and when, with remarks and traffic; CSV export.
  import { untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { tools } from './util'
  let { meshfu, v, reload }: { meshfu: any; v: any; reload: () => void } = $props()
  const { say, api, attempt, stamp, time } = untrack(() => tools(meshfu))
  let form = $state({ name: '', radio: '', channel: 0, auto: false, circle: '' })
  let entry: Record<number, any> = $state({})
  const open = $derived<any[]>((v.nets || []).filter((n: any) => n.state === 'open'))
  const past = $derived<any[]>((v.nets || []).filter((n: any) => n.state !== 'open'))
  const radio = $derived<any>((v.radios || []).find((r: any) => r.id === form.radio))
  const logSort = sorter<any>('safety-net-log', {
    n: { label: 'Number', get: (e) => e.n, kind: 'order' },
    t: { label: 'Time', get: (e) => e.t, kind: 'time' },
    station: { label: 'Station', get: (e) => e.station },
    name: { label: 'Name', get: (e) => e.name },
    traffic: { label: 'Traffic', get: (e) => e.traffic, kind: 'flag' },
  }, 'n')
  const pastSort = sorter<any>('safety-nets-past', {
    t: { label: 'Opened', get: (n) => n.started, kind: 'time' },
    name: { label: 'Name', get: (n) => n.name },
    count: { label: 'Stations logged', get: (n) => n.log.length, kind: 'number' },
  }, 't')
  const blank = () => ({ station: '', name: '', remarks: '', traffic: false })
  $effect(() => { for (const n of open) if (!entry[n.id]) entry[n.id] = blank() })
  const waiting = (n: any) => (n.expected || []).filter((x: any) => !n.log.some((l: any) => l.person === x.id))
  async function openNet(ev: Event) {
    ev.preventDefault()
    if (await attempt(() => api('/api/safety/nets', 'POST', { ...form, channel: form.radio ? form.channel : null }))) { say('The net is open.'); form.name = ''; reload() }
  }
  async function log(n: any, body: any) { if (await attempt(() => api(`/api/safety/nets/${n.id}/log`, 'POST', body))) { entry[n.id] = blank(); reload() } }
  async function unlog(n: any, x: any) { if (confirm('Take this line out of the log?') && (await attempt(() => api(`/api/safety/nets/${n.id}/log/${x.n}`, 'DELETE')))) reload() }
  async function close(n: any) { if (confirm('Close the net?') && (await attempt(() => api(`/api/safety/nets/${n.id}/close`, 'POST')))) { say('The net is closed.'); reload() } }
</script>

{#each open as n (n.id)}
  <div class="card">
    <div class="row head wrap"><h3 class="grow" translate="no">{n.name}</h3>{#if n.log.length}<SortPick s={logSort} />{/if}</div>
    <p class="small soft">{`Opened at ${time(n.started)} by ${n.by}.`}</p>
    {#if n.auto}<p class="small soft">Messages heard on its channel are logged, once per station.</p>{/if}
    {#if entry[n.id]}<form class="row wrap fields" onsubmit={(ev) => { ev.preventDefault(); log(n, entry[n.id]) }}>
      <input bind:value={entry[n.id].station} placeholder="Call sign or name" aria-label="Station" maxlength="40" required />
      <input bind:value={entry[n.id].name} placeholder="Name (optional)" aria-label="Name" maxlength="60" />
      <input class="wide" bind:value={entry[n.id].remarks} placeholder="Remarks (optional)" aria-label="Remarks" maxlength="200" />
      <label class="tick"><input type="checkbox" bind:checked={entry[n.id].traffic} /> Traffic</label>
      <button class="primary">Log</button>
    </form>{/if}
    {#if waiting(n).length}
      <div class="small soft">Expected, not checked in yet:</div>
      <div class="row wrap">{#each waiting(n) as x (x.id)}<button class="mini" translate="no" onclick={() => log(n, { station: x.name, name: x.name, person: x.id })}>{x.name}</button>{/each}</div>
    {/if}
    {#each logSort.sort(n.log) as x (x.n)}
      <div class="line">
        <div class="row wrap"><span class="soft small">{`${x.n}.`}</span><span class="grow" translate="no">{x.station}{x.name && x.name !== x.station ? ' · ' + x.name : ''}</span><span class="small soft">{time(x.t)}</span></div>
        {#if x.remarks}<div class="small" translate="no">{x.remarks}</div>{/if}
        <div class="row wrap small soft">{#if x.traffic}<span>Has traffic</span>{/if}<span>{x.how === 'message' ? 'by message' : 'by hand'}</span><button class="mini" onclick={() => unlog(n, x)}>Take out</button></div>
      </div>
    {:else}<p class="soft">Nobody logged yet.</p>{/each}
    <div class="row wrap"><a class="button" href={`/api/safety/nets/${n.id}/csv`} download>Export (CSV)</a><button class="danger" onclick={() => close(n)}>Close the net</button></div>
  </div>
{/each}

<div class="card">
  <h3>Open a net</h3>
  <p class="small soft">A roll call as on a voice net: log each station as it checks in. Messages heard on a channel can be logged by themselves.</p>
  <form class="form" onsubmit={openNet}>
    <label>Name<input bind:value={form.name} maxlength="60" required placeholder="for example: Tuesday evening net" /></label>
    <label>Expected (optional)<select bind:value={form.circle}><option value="">Nobody in particular</option>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
    <label>Radio (optional)<select bind:value={form.radio}><option value="">None: voice or by hand only</option>{#each v.radios || [] as r (r.id)}<option value={r.id} translate="no">{r.label}</option>{/each}</select></label>
    {#if radio}
      <label>Channel<select bind:value={form.channel}>{#each radio.channels as c (c.index)}<option value={c.index} translate="no">{c.name || `Channel ${c.index}`}</option>{/each}</select></label>
      <label class="tick"><input type="checkbox" bind:checked={form.auto} /> Log messages heard on this channel</label>
    {/if}
    <div class="row"><button class="primary">Open the net</button></div>
  </form>
</div>

{#if past.length}
  <div class="card">
    <div class="row head wrap"><h3 class="grow">Earlier nets</h3><SortPick s={pastSort} /></div>
    {#each pastSort.sort(past) as n (n.id)}
      <div class="line"><div class="row wrap"><span class="grow" translate="no">{n.name}</span><span class="small soft">{stamp(n.started)}</span></div>
        <div class="small soft">{`${n.log.length} stations logged`}</div><div><a class="small" href={`/api/safety/nets/${n.id}/csv`} download>Export (CSV)</a></div></div>
    {/each}
  </div>
{/if}

<style>
  .mini { padding: 0.1em 0.6em; font-size: 0.85em; }
  .fields input { flex: 1 1 8em; min-width: 0; } .fields input.wide { flex: 3 1 14em; }
  a.button { display: inline-block; padding: 0.35em 0.9em; border: 1px solid var(--line); border-radius: 6px; text-decoration: none; color: inherit; }
</style>
