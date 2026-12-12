<script lang="ts">
  // "Are you OK?": one message to a circle, and the answers as a list (OK, need help, pick me up, no answer yet).
  import { untrack } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { HOW, STATE, tools } from './util'
  let { meshfu, v, reload }: { meshfu: any; v: any; reload: () => void } = $props()
  const { say, api, attempt, stamp, time } = untrack(() => tools(meshfu))
  let form = $state({ circle: '', question: '', drill: false })
  $effect(() => { if (!form.circle && v.circles[0]) form.circle = v.circles[0].id })
  const open = $derived<any[]>(v.sweeps.filter((s: any) => s.state === 'open'))
  const past = $derived<any[]>(v.sweeps.filter((s: any) => s.state !== 'open'))
  const RANK: Record<string, number> = { help: 0, pickup: 1, none: 2, ok: 3 }
  const answers = sorter<any>('safety-sweep', {
    name: { label: 'Name', get: (m) => m.name },
    state: { label: 'Answer', get: (m) => RANK[m.state] ?? 9, kind: 'number' },
    t: { label: 'Time', get: (m) => m.t || null, kind: 'time' },
  }, 'state')
  const pastSort = sorter<any>('safety-sweeps-past', {
    t: { label: 'Started', get: (s) => s.started, kind: 'time' },
    circle: { label: 'Circle', get: (s) => s.circle_name },
    none: { label: 'No answer yet', get: (s) => s.tally.none, kind: 'number' },
  }, 't')
  const list = (s: any) => s.members.map((m: any) => { const a = s.answers[String(m.id)]; return { id: m.id, name: m.name, state: a?.state || 'none', t: a?.t || 0, how: a?.how || '', text: a?.text || '' } })
  async function start(e: Event) {
    e.preventDefault()
    if (await attempt(() => api('/api/safety/sweeps', 'POST', form))) { say('Sweep started.'); form.question = ''; reload() }
  }
  async function mark(s: any, person: number, state: string) { if (await attempt(() => api(`/api/safety/sweeps/${s.id}/mark`, 'POST', { person, state }))) reload() }
  async function again(s: any) { const out: any = await attempt(() => api(`/api/safety/sweeps/${s.id}/again`, 'POST')); if (out) say(`Asked ${out.asked} people again.`) }
  async function close(s: any) { if (confirm('Close this sweep? Answers that come later are not counted.') && (await attempt(() => api(`/api/safety/sweeps/${s.id}/close`, 'POST')))) reload() }
</script>

{#each open as s (s.id)}
  <div class="card">
    <div class="row head wrap"><h3 class="grow">{s.drill ? `Drill sweep of ${s.circle_name}` : `Sweep of ${s.circle_name}`}</h3><SortPick s={answers} /></div>
    <p class="small soft">{`Asked at ${time(s.started)} by ${s.by}.`}</p>
    <p class="tally">{`${s.tally.ok} OK, ${s.tally.help} need help, ${s.tally.pickup} pick me up, ${s.tally.none} no answer yet`}</p>
    {#each answers.sort(list(s)) as m (m.id)}
      <div class="line">
        <div class="row wrap"><span class="grow" translate="no">{m.name}</span><span class="st {m.state}">{STATE[m.state]}</span></div>
        {#if m.t}<div class="small soft row wrap"><span>{time(m.t)}</span><span>{HOW[m.how] || m.how}</span></div>{/if}
        {#if m.text}<div class="small" translate="no">{m.text}</div>{/if}
        <label class="small">Mark manually<select value={m.state === 'none' ? '' : m.state} onchange={(e) => mark(s, m.id, e.currentTarget.value)}>
          <option value="">No answer yet</option><option value="ok">OK</option><option value="help">Needs help</option><option value="pickup">Pick me up</option></select></label>
      </div>
    {/each}
    <div class="row wrap">
      {#if s.tally.none}<button onclick={() => again(s)}>Ask again those who have not answered</button>{/if}
      <a class="button" href={`/api/safety/sweeps/${s.id}/csv`} download>Export (CSV)</a>
      <button class="danger" onclick={() => close(s)}>Close the sweep</button>
    </div>
  </div>
{/each}

<div class="card">
  <h3>Ask a circle "Are you OK?"</h3>
  <p class="small soft">One message to everyone in the circle (on its private channel, or to each person's radio). Answers by message (OK, HELP, PICK UP), on the page or marked by hand are listed here.</p>
  {#if !v.circles.length}<p class="soft">No circles yet. An administrator makes them under Setup.</p>
  {:else}
    <form class="form" onsubmit={start}>
      <label>Circle<select bind:value={form.circle}>{#each v.circles as c (c.id)}<option value={c.id} translate="no">{c.name}</option>{/each}</select></label>
      <label>Question (optional)<input bind:value={form.question} maxlength="140" placeholder="Are you OK? Answer OK, HELP or PICK UP." /></label>
      <label class="tick"><input type="checkbox" bind:checked={form.drill} /> This is a drill</label>
      <div class="row"><button class="primary">Ask</button></div>
    </form>
  {/if}
</div>

{#if past.length}
  <div class="card">
    <div class="row head wrap"><h3 class="grow">Earlier sweeps</h3><SortPick s={pastSort} /></div>
    {#each pastSort.sort(past) as s (s.id)}
      <div class="line">
        <div class="row wrap"><span class="grow" translate="no">{s.circle_name}</span><span class="small soft">{stamp(s.started)}</span></div>
        <div class="small">{`${s.tally.ok} OK, ${s.tally.help} need help, ${s.tally.pickup} pick me up, ${s.tally.none} no answer yet`}</div>
        {#if s.drill}<div class="small soft">Drill</div>{/if}
        <div><a class="small" href={`/api/safety/sweeps/${s.id}/csv`} download>Export (CSV)</a></div>
      </div>
    {/each}
  </div>
{/if}

<style>
  .tally { font-weight: 600; margin: 0.2em 0; }
  .st { font-weight: 600; white-space: nowrap; } .st.help { color: var(--bad, #c0392b); } .st.pickup { color: #d35400; } .st.ok { color: #27ae60; } .st.none { color: var(--soft); }
  a.button { display: inline-block; padding: 0.35em 0.9em; border: 1px solid var(--line); border-radius: 6px; text-decoration: none; color: inherit; }
</style>
