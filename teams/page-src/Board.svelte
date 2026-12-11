<script lang="ts">
  // The status board: people, vehicles and teams with their status, assignment, last check-in and where their node
  // was last heard. Sorts by any column; on a phone each member is a card, sorted with the Sort menu.
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu, v, staff, api, attempt, reload }: { meshfu: any; v: any; staff: boolean; api: any; attempt: any; reload: () => void } = $props()
  const ago = (t: number | null) => (t ? meshfu.format.ago(t) : '—')
  const KIND: Record<string, string> = { person: 'Person', vehicle: 'Vehicle', team: 'Team' }
  const STATUS: Record<string, string> = { available: 'Available', deployed: 'Deployed', out: 'Out of service' }
  const s = sorter<any>('teams-board', {
    name: { label: 'Name', get: (u) => u.name },
    kind: { label: 'Kind', get: (u) => KIND[u.kind] },
    status: { label: 'Status', get: (u) => STATUS[u.status] },
    assignment: { label: 'Assignment', get: (u) => u.assignment },
    checkin: { label: 'Last check-in', get: (u) => u.checkin, kind: 'time' },
    heard: { label: 'Last heard', get: (u) => u.heard, kind: 'time' },
    overdue: { label: 'Overdue', get: (u) => !!u.overdue, kind: 'flag' },
  }, 'name')
  const counts = $derived(['available', 'deployed', 'out'].map((k) => [k, v.units.filter((u: any) => u.status === k).length] as [string, number]))

  // adding and changing a member
  let edit = $state<any>(null), nodes = $state<any[]>([]), nodeQ = $state('')
  async function openEdit(u: any | null) {
    edit = u ? { id: u.id, name: u.name, kind: u.kind, status: u.status, assignment: u.assignment || '', contact_id: u.contact_id ? String(u.contact_id) : '', nodes: [...u.nodes], note: u.note || '' }
             : { id: null, name: '', kind: 'person', status: 'available', assignment: '', contact_id: '', nodes: [], note: '' }
    if (!nodes.length) nodes = (await attempt(() => api('/api/teams/nodes'))) || []
  }
  const nodeHits = $derived(nodeQ.trim().length < 2 ? [] : nodes.filter((n) => (n.name + ' ' + n.id).toLowerCase().includes(nodeQ.trim().toLowerCase())).slice(0, 8))
  const nodeName = (ref: string[]) => nodes.find((n) => n.radio === ref[0] && n.id === ref[1])?.name || ref[1]
  async function saveEdit() {
    const body = { ...edit, contact_id: edit.contact_id ? Number(edit.contact_id) : null }
    const out = await attempt(() => (edit.id ? api('/api/teams/units/' + edit.id, 'PUT', body) : api('/api/teams/units', 'POST', body)))
    if (out) { edit = null; reload() }
  }
  async function setStatus(u: any, status: string) {
    let assignment = u.assignment
    if (status === 'deployed') { const a = prompt('Assignment (where or what):', u.assignment || ''); if (a === null) return; assignment = a }
    if (await attempt(() => api('/api/teams/units/' + u.id, 'PUT', { status, assignment }))) reload()
  }
  async function checkin(u: any) { if (await attempt(() => api(`/api/teams/units/${u.id}/checkin`, 'POST', {}))) { meshfu.say('Checked in.'); reload() } }
  async function remove(u: any) { if (confirm('Take this one off the board?') && await attempt(() => api('/api/teams/units/' + u.id, 'DELETE'))) { edit = null; reload() } }
</script>

<div class="card">
  <div class="row wrap">
    {#each counts as [k, n] (k)}<span class="chip st-{k}">{STATUS[k]} <b>{n}</b></span>{/each}
    <span class="grow"></span>
    {#if v.units.length > 1}<span class="phone"><SortPick {s} /></span>{/if}
    {#if staff}<button onclick={() => openEdit(null)}>Add to the board</button>{/if}
  </div>
  {#if !v.can.positions}<p class="small soft">Positions are not shown: allow this plugin to see where nodes are (its permissions).</p>{/if}
  {#if v.units.length}
    <table class="board">
      <thead><tr><SortTh {s} key="name" /><SortTh {s} key="kind" /><SortTh {s} key="status" /><SortTh {s} key="assignment" /><SortTh {s} key="checkin" /><SortTh {s} key="heard" />{#if staff}<th></th>{/if}</tr></thead>
      <tbody>
        {#each s.sort(v.units) as u (u.id)}
          <tr class:overdue={u.overdue}>
            <td><strong translate="no">{u.name}</strong>{#if u.contact}<div class="small soft" translate="no">{u.contact}</div>{/if}{#if u.node}<div class="small"><button class="link" onclick={() => meshfu.open({ node: { radio: u.node.radio, id: u.node.id } })} translate="no">{u.node.name || u.node.id}</button></div>{/if}</td>
            <td><span class="lbl">Kind</span>{KIND[u.kind]}</td>
            <td><span class="lbl">Status</span>{#if staff}<select class="st st-{u.status}" value={u.status} onchange={(e) => setStatus(u, e.currentTarget.value)} aria-label="Status">{#each Object.entries(STATUS) as [k, w]}<option value={k}>{w}</option>{/each}</select>{:else}<span class="chip st-{u.status}">{STATUS[u.status]}</span>{/if}{#if u.overdue}<div class="small bad">Overdue for a check-in</div>{/if}</td>
            <td><span class="lbl">Assignment</span><span translate="no">{u.assignment || '—'}</span></td>
            <td><span class="lbl">Last check-in</span>{ago(u.checkin)}</td>
            <td><span class="lbl">Last heard</span>{ago(u.heard)}{#if u.lat != null}<div><button class="link small" onclick={() => meshfu.map.focus({ lat: u.lat, lon: u.lon, name: u.name })}>Show on the map</button></div>{/if}</td>
            {#if staff}<td class="acts"><button class="mini" onclick={() => checkin(u)}>Check in</button><button class="mini" onclick={() => openEdit(u)}>Change…</button></td>{/if}
          </tr>
        {/each}
      </tbody>
    </table>
    <p class="small soft">A member who is deployed is overdue {v.overdue_min} minutes after their last check-in or change.</p>
  {:else}<p class="soft">No one on the board yet.</p>{/if}
</div>

{#if edit}
  <div class="card">
    <h3>{edit.id ? 'Change' : 'Add to the board'}</h3>
    <div class="grid">
      <label>Name<input bind:value={edit.name} maxlength="60" /></label>
      <label>Kind<select bind:value={edit.kind}>{#each Object.entries(KIND) as [k, w]}<option value={k}>{w}</option>{/each}</select></label>
      <label>Status<select bind:value={edit.status}>{#each Object.entries(STATUS) as [k, w]}<option value={k}>{w}</option>{/each}</select></label>
      <label>Assignment<input bind:value={edit.assignment} maxlength="80" /></label>
      {#if v.can.contacts}<label>Contact<select bind:value={edit.contact_id}><option value="">None</option>{#each v.contacts as p (p.id)}<option value={String(p.id)}>{p.name}</option>{/each}</select></label>{/if}
      <label>Note<input bind:value={edit.note} maxlength="200" /></label>
    </div>
    <div class="small">Their nodes (for position, status and check-ins over the mesh):</div>
    <div class="row wrap">
      {#each edit.nodes as ref, n (ref.join('/'))}<span class="chip"><span translate="no">{nodeName(ref)}</span> <button class="x" aria-label="Remove" onclick={() => (edit.nodes = edit.nodes.filter((_: any, k: number) => k !== n))}>×</button></span>{/each}
      <input bind:value={nodeQ} placeholder="Find a node by name or ID" aria-label="Find a node by name or ID" style="max-width:16em" />
    </div>
    {#each nodeHits as n (n.radio + n.id)}<button class="mini" onclick={() => { if (!edit.nodes.some((r: string[]) => r[0] === n.radio && r[1] === n.id)) edit.nodes = [...edit.nodes, [n.radio, n.id]]; nodeQ = '' }}><span translate="no">{n.name}</span> <span class="soft">{n.id}</span></button>{/each}
    <div class="row wrap" style="margin-top:0.6em"><button class="primary" onclick={saveEdit} disabled={!edit.name.trim()}>Save</button><button onclick={() => (edit = null)}>Cancel</button>{#if edit.id}<span class="grow"></span><button class="danger" onclick={() => remove(edit)}>Take off the board</button>{/if}</div>
  </div>
{/if}

<style>
  .wrap { flex-wrap: wrap; } .board { width: 100%; border-collapse: collapse; margin-top: 0.5em; }
  .board td, .board :global(th) { padding: 0.35em 0.4em; border-top: 1px solid var(--line); text-align: left; vertical-align: top; }
  .board tr.overdue td { background: color-mix(in srgb, var(--bad, #c33) 10%, transparent); }
  .acts { display: flex; flex-direction: column; gap: 0.3em; align-items: stretch; } .bad { color: var(--bad, #c33); }
  select.st { width: auto; padding: 0.15em 0.3em; font-weight: 600; border: 0; } select.st option { background: var(--bg); color: var(--ink); }
  select.st-available { background: #16a34a; color: #fff; } select.st-deployed { background: #2563eb; color: #fff; } select.st-out { background: #6b7280; color: #fff; }
  .chip.st-available { background: #16a34a; color: #fff; } .chip.st-deployed { background: #2563eb; color: #fff; } .chip.st-out { background: #6b7280; color: #fff; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline dotted; cursor: pointer; text-align: left; }
  .x { border: 0; background: none; padding: 0 0.2em; cursor: pointer; color: inherit; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(13em, 1fr)); gap: 0.5em; margin-bottom: 0.5em; }
  .grid label { display: flex; flex-direction: column; gap: 0.2em; }
  .lbl, .phone { display: none; }
  @media (max-width: 640px) {
    .phone { display: inline; } .board thead { display: none; } .board tr { display: block; border-top: 1px solid var(--line); padding: 0.4em 0; }
    .board td { display: block; border: 0; padding: 0.15em 0; } .lbl { display: inline-block; min-width: 7.5em; color: var(--soft); font-size: 0.85em; }
    .acts { flex-direction: row; }
  }
</style>
