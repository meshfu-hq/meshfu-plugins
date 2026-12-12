<script lang="ts">
  // The people of your circles: how each is (from the last press, answer or check-in), what happened lately, and the
  // check-ins of others you may see.
  import { untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { HOW, STATE, noticeWords, tools } from './util'
  let { meshfu, v, reload }: { meshfu: any; v: any; reload: () => void } = $props()
  const { api, attempt, stamp, ago } = untrack(() => tools(meshfu))
  const staff = untrack(() => ['operator', 'admin'].includes(meshfu.me().role))
  const KIND: Record<string, string> = { ok: 'OK', help: 'Needs help', pickup: 'Pick me up', missed: 'Check-in missed', late: 'Late check-in', duress: 'Duress', fence: 'Geofence', battery: 'Battery' }
  const RANK: Record<string, number> = { help: 0, pickup: 1, none: 2, ok: 3 }

  const rows = $derived.by(() => {
    const out: any[] = []
    for (const c of v.circles) for (const m of c.members) {
      const st = v.board['c:' + m.id]
      out.push({ key: c.id + ':' + m.id, circle: c.name, id: m.id, name: m.name, state: st?.state || 'none', t: st?.t || 0, how: st?.how || '', drill: !!st?.drill, pos: st?.pos })
    }
    return out
  })
  const board = sorter<any>('safety-board', {
    name: { label: 'Name', get: (r) => r.name },
    circle: { label: 'Circle', get: (r) => r.circle },
    state: { label: 'State', get: (r) => RANK[r.state] ?? 9, kind: 'number' },
    t: { label: 'Time', get: (r) => r.t || null, kind: 'time' },
  }, 'state')
  const notes = sorter<any>('safety-notices', {
    t: { label: 'Time', get: (n) => n.t, kind: 'time' },
    kind: { label: 'What', get: (n) => KIND[n.kind] || n.kind },
    name: { label: 'Who', get: (n) => n.name },
    seen: { label: 'Seen', get: (n) => n.seen, kind: 'flag' },
  }, 't')
  const others = $derived<any[]>((v.timers || []).filter((t: any) => t.account !== v.me.name))
  const timers = sorter<any>('safety-others', {
    name: { label: 'Who', get: (t) => t.name },
    due: { label: 'Due', get: (t) => t.due, kind: 'time' },
    state: { label: 'State', get: (t) => t.state },
  }, 'due')
  const STATE_T: Record<string, string> = { open: 'Waiting', missed: 'Missed', done: 'Checked in', cancelled: 'Cancelled' }
  const show = (p: any, name: string) => p && meshfu.map.focus({ lat: p.lat, lon: p.lon, name })
  async function seen(ids: number[]) { if (await attempt(() => api('/api/safety/notices/seen', 'POST', { ids }))) reload() }
</script>

<div class="card">
  <div class="row head wrap"><h3 class="grow">Everyone's status</h3>{#if rows.length}<SortPick s={board} />{/if}</div>
  {#each board.sort(rows) as r (r.key)}
    <div class="line">
      <div class="row wrap"><span class="grow" translate="no">{r.name}</span><span class="st {r.state}">{STATE[r.state]}</span></div>
      <div class="small soft row wrap"><span translate="no">{r.circle}</span>{#if r.t}<span>{ago(r.t)}</span><span>{HOW[r.how] || r.how}</span>{/if}{#if r.drill}<span>Drill</span>{/if}
        {#if r.pos}<button class="mini" onclick={() => show(r.pos, r.name)}>Map</button>{/if}</div>
    </div>
  {:else}<p class="soft">Nobody to show: you are not in a circle yet.</p>{/each}
</div>

<div class="card">
  <div class="row head wrap"><h3 class="grow">What happened</h3>{#if v.notices.length}<SortPick s={notes} />{#if v.notices.some((n: any) => !n.seen)}<button class="mini" onclick={() => seen(v.notices.filter((n: any) => !n.seen).map((n: any) => n.id))}>All seen</button>{/if}{/if}</div>
  {#each notes.sort(v.notices) as n (n.id)}
    <div class="line" class:unseen={!n.seen}>
      <div class="small soft">{stamp(n.t)}</div>
      <div class:bad={n.urgent}>{(n.drill ? 'Drill. ' : '') + noticeWords(n)}</div>
      {#if n.note}<div translate="no">{n.note}</div>{/if}
      <div class="small soft">{KIND[n.kind] || n.kind}</div>
      {#if staff && n.sent?.length}<div class="small soft">{#each n.sent as x}<div>{x.ok ? `Sent to ${x.to}.` : `Not sent to ${x.to}: ${x.why}.`}</div>{/each}</div>{/if}
      <div class="row wrap">{#if n.pos}<button class="mini" onclick={() => show(n.pos, n.name)}>Map</button>{/if}{#if !n.seen}<button class="mini" onclick={() => seen([n.id])}>Seen</button>{/if}</div>
    </div>
  {:else}<p class="soft">Nothing yet.</p>{/each}
</div>

{#if others.length}
  <div class="card">
    <div class="row head wrap"><h3 class="grow">Others' check-ins</h3><SortPick s={timers} /></div>
    {#each timers.sort(others) as t (t.id)}
      <div class="line">
        <div class="row wrap"><span class="grow" translate="no">{t.name}</span><span class:bad={t.state === 'missed'}>{STATE_T[t.state] || t.state}</span></div>
        <div class="small soft">{`Due by ${stamp(t.due)}`}</div>
        {#if t.what || t.where || t.with}<div class="small soft" translate="no">{[t.what, t.where, t.with].filter(Boolean).join(' · ')}</div>{/if}
        {#if t.drill}<div class="small soft">Drill</div>{/if}
        {#if meshfu.me().role === 'admin' && (t.state === 'open' || t.state === 'missed')}
          <div class="row wrap"><button class="mini" onclick={async () => { if (confirm('Check in for them? Do this only when you know they are safe.') && (await attempt(() => api(`/api/safety/timers/${t.id}/checkin`, 'POST', {})))) reload() }}>Check in for them</button></div>{/if}
      </div>
    {/each}
  </div>
{/if}

<style>
  .st { font-weight: 600; white-space: nowrap; } .st.help { color: var(--bad, #c0392b); } .st.pickup { color: #d35400; } .st.ok { color: #27ae60; } .st.none { color: var(--soft); }
  .unseen { border-left: 3px solid var(--accent); padding-left: 0.5em; }
  .mini { padding: 0.1em 0.6em; font-size: 0.85em; }
</style>
