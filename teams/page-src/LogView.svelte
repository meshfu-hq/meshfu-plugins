<script lang="ts">
  // The ICS-214 activity log: kept by itself (status changes, check-ins, messages, casualties, emergency reports),
  // with lines written by hand, and the form's header (who keeps it, the resources assigned).
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import { print214 } from './print'
  let { meshfu, v, staff, api, attempt, reload, incident = null, log = null }: { meshfu: any; v: any; staff: boolean; api: any; attempt: any; reload: () => void; incident?: any; log?: any[] | null } = $props()
  const inc = $derived(incident || v.incident)
  const entries = $derived(log || v.log)
  const live = $derived(!incident)
  const clock = (t: number) => meshfu.format.clock(t)
  const s = sorter<any>('teams-214', {
    t: { label: 'Time', get: (e) => e.t, kind: 'time' },
    text: { label: 'Activity', get: (e) => e.text },
    who: { label: 'By', get: (e) => e.who },
    auto: { label: 'Written by MeshFu', get: (e) => !!e.auto, kind: 'flag' },
  }, 't', 'asc')
  let text = $state(''), head = $state<any>(null)
  async function add() { if (await attempt(() => api('/api/teams/log', 'POST', { text }))) { text = ''; reload() } }
  async function remove(e: any) { if (confirm('Delete this line?') && await attempt(() => api('/api/teams/log/' + e.id, 'DELETE'))) reload() }
  function editHead() {
    const h = inc.header || {}
    head = { name: h.name || '', position: h.position || '', agency: h.agency || '', prepared_by: h.prepared_by || '', prepared_position: h.prepared_position || '',
             resources: (h.resources || []).map((r: any) => ({ ...r })) }
  }
  function fromBoard() {
    const have = new Set(head.resources.map((r: any) => r.name))
    head.resources = [...head.resources, ...v.units.filter((u: any) => u.status === 'deployed' && !have.has(u.name)).map((u: any) => ({ name: u.name, position: u.assignment || '', agency: '' }))]
  }
  async function saveHead() { if (await attempt(() => api('/api/teams/incidents/' + inc.id, 'PUT', { header: head }))) { head = null; reload() } }
</script>

<div class="card">
  <div class="row wrap">
    <h3 class="grow" style="margin:0">Activity log (ICS-214)</h3>
    {#if entries.length > 1}<span class="phone"><SortPick {s} /></span>{/if}
    {#if staff && live}<button onclick={editHead}>Form details…</button>{/if}
    <button onclick={() => print214(inc, [...entries].sort((a, b) => a.t - b.t))}>Print</button>
  </div>
  {#if staff && live}
    <div class="row" style="margin-top:0.5em"><input bind:value={text} maxlength="300" placeholder="Write what happened" aria-label="Write what happened" onkeydown={(e) => e.key === 'Enter' && text.trim() && add()} /><button class="primary" onclick={add} disabled={!text.trim()}>Add</button></div>
  {/if}
  {#if entries.length}
    <table class="log">
      <thead><tr><SortTh {s} key="t" /><SortTh {s} key="text" /><SortTh {s} key="who" />{#if staff && live}<th></th>{/if}</tr></thead>
      <tbody>
        {#each s.sort(entries) as e (e.id)}
          <tr><td class="when">{clock(e.t)}</td><td translate="no">{e.text}</td><td translate="no">{e.who || (e.auto ? 'MeshFu' : '')}</td>
            {#if staff && live}<td>{#if !e.auto}<button class="mini" onclick={() => remove(e)}>Delete</button>{/if}</td>{/if}</tr>
        {/each}
      </tbody>
    </table>
  {:else}<p class="soft">Nothing logged yet.</p>{/if}
</div>

{#if head}
  <div class="card">
    <h3>Form details</h3>
    <div class="grid">
      <label>Name<input bind:value={head.name} maxlength="60" /></label>
      <label>ICS position<input bind:value={head.position} maxlength="60" /></label>
      <label>Home agency (and unit)<input bind:value={head.agency} maxlength="60" /></label>
      <label>Prepared by<input bind:value={head.prepared_by} maxlength="60" /></label>
      <label>Position or title<input bind:value={head.prepared_position} maxlength="60" /></label>
    </div>
    <div class="row wrap"><strong class="grow">Resources assigned</strong><button class="mini" onclick={fromBoard}>Add the deployed from the board</button><button class="mini" onclick={() => (head.resources = [...head.resources, { name: '', position: '', agency: '' }])}>Add a line</button></div>
    {#each head.resources as r, n (n)}
      <div class="grid res">
        <input bind:value={r.name} placeholder="Name" aria-label="Name" maxlength="60" /><input bind:value={r.position} placeholder="ICS position" aria-label="ICS position" maxlength="60" />
        <div class="row"><input bind:value={r.agency} placeholder="Home agency (and unit)" aria-label="Home agency (and unit)" maxlength="60" /><button class="mini" aria-label="Remove" onclick={() => (head.resources = head.resources.filter((_: any, k: number) => k !== n))}>×</button></div>
      </div>
    {/each}
    <div class="row wrap" style="margin-top:0.6em"><button class="primary" onclick={saveHead}>Save</button><button onclick={() => (head = null)}>Cancel</button></div>
  </div>
{/if}

<style>
  .wrap { flex-wrap: wrap; } .log { width: 100%; border-collapse: collapse; margin-top: 0.5em; }
  .log td, .log :global(th) { padding: 0.3em 0.4em; border-top: 1px solid var(--line); text-align: left; vertical-align: top; overflow-wrap: anywhere; } .when { white-space: nowrap; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(13em, 1fr)); gap: 0.5em; margin-bottom: 0.5em; }
  .grid label { display: flex; flex-direction: column; gap: 0.2em; } .res { margin-bottom: 0.3em; }
  .phone { display: none; }
  @media (max-width: 640px) {
    .phone { display: inline; } .log thead { display: none; } .log tr { display: block; border-top: 1px solid var(--line); padding: 0.3em 0; }
    .log td { display: block; border: 0; padding: 0.05em 0; }
  }
</style>
