<script lang="ts">
  // The Teams and incidents plugin's pane: the open incident, its status board, ICS-213 messages, ICS-214 activity
  // log, ICS-205 radio plan and START triage; past incidents; and what is read over the mesh.
  // (it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Board from './Board.svelte'
  import Messages from './Messages.svelte'
  import LogView from './LogView.svelte'
  import RadioPlan from './RadioPlan.svelte'
  import Triage from './Triage.svelte'
  import Settings from './Settings.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { meshfu.say(e?.message || String(e)); return null } }
  const role = meshfu.me().role, staff = role === 'admin' || role === 'operator', admin = role === 'admin'
  const clock = (t: number | null) => (t ? meshfu.format.clock(t) : '—')

  let v = $state<any>(null), tab = $state('board'), timer: any = null
  async function load() { v = (await attempt(() => api('/api/teams'))) || v }
  function reload() { clearTimeout(timer); timer = setTimeout(load, 120) }
  load()
  const off = meshfu.on('changed', () => reload())
  const tick = setInterval(load, 60000)                  // "overdue" and "ago" move on by themselves
  onDestroy(() => { if (typeof off === 'function') off(); clearInterval(tick); clearTimeout(timer) })

  const TABS = $derived([['board', 'Status board'], ['213', 'Messages (ICS-213)'], ['214', 'Activity log (ICS-214)'], ['205', 'Radio plan (ICS-205)'],
    ...(staff ? [['triage', 'Triage']] : []), ['past', 'Past incidents'], ...(admin ? [['settings', 'Settings']] : [])] as [string, string][])

  // starting and closing an incident
  let start = $state<any>(null)
  function newIncident(report: any = null) {
    start = { name: report ? report.words.slice(0, 80) : '', number: '', period_from: '', period_to: '', core_id: report ? report.id : null }
  }
  async function begin() { if (await attempt(() => api('/api/teams/incidents', 'POST', start))) { start = null; load() } }
  async function close() {
    const n = v.patients.length
    const words = n ? `Close the incident? Its ${n} patient records will be deleted. Print or download them first if you must keep them.` : 'Close the incident? Its forms and log stay under Past incidents.'
    if (confirm(words) && await attempt(() => api(`/api/teams/incidents/${v.incident.id}/close`, 'POST'))) { tab = 'board'; load() }
  }
  let period = $state<any>(null)
  async function savePeriod() { if (await attempt(() => api('/api/teams/incidents/' + v.incident.id, 'PUT', period))) { period = null; load() } }

  // past incidents
  const pastSort = sorter<any>('teams-past', {
    name: { label: 'Name', get: (i) => i.name },
    started: { label: 'Started', get: (i) => i.started, kind: 'time' },
    closed: { label: 'Closed', get: (i) => i.closed, kind: 'time' },
  }, 'started')
  let past = $state<any>(null), pastPart = $state('214')
  async function openPast(i: any) { past = await attempt(() => api('/api/teams/incidents/' + i.id)) }
  async function removePast() { if (confirm('Delete this incident with its forms and log?') && await attempt(() => api('/api/teams/incidents/' + past.id, 'DELETE'))) { past = null; load() } }
  const fmtPeriod = (s: string) => (s || '').replace('T', ' ')
</script>

<div class="page">
  <h2>Teams and incidents</h2>
  {#if !v}<p class="soft">Loading…</p>
  {:else}
    <div class="card inc">
      {#if v.incident}
        <div class="row wrap">
          <div class="grow"><strong class="big" translate="no">{v.incident.name}</strong>{#if v.incident.number}<span class="soft gap" translate="no">{v.incident.number}</span>{/if}
            <div class="small soft"><span>{`Started ${clock(v.incident.started)}`}</span>{#if v.incident.period_from || v.incident.period_to}<span class="gap" translate="no">· {fmtPeriod(v.incident.period_from)} – {fmtPeriod(v.incident.period_to)}</span>{/if}</div></div>
          {#if staff}<button onclick={() => (period = { name: v.incident.name, number: v.incident.number || '', period_from: v.incident.period_from || '', period_to: v.incident.period_to || '' })}>Change…</button><button class="danger" onclick={close}>Close the incident…</button>{/if}
        </div>
        {#if period}
          <div class="grid" style="margin-top:0.6em">
            <label>Incident name<input bind:value={period.name} maxlength="80" /></label>
            <label>Incident number<input bind:value={period.number} maxlength="30" /></label>
            <label>Operational period from<input type="datetime-local" bind:value={period.period_from} /></label>
            <label>Operational period to<input type="datetime-local" bind:value={period.period_to} /></label>
          </div>
          <div class="row wrap"><button class="primary" onclick={savePeriod} disabled={!period.name.trim()}>Save</button><button onclick={() => (period = null)}>Cancel</button></div>
        {/if}
      {:else}
        <div class="row wrap"><span class="grow">No incident is open.</span>{#if staff && !start}<button class="primary" onclick={() => newIncident()}>Start an incident</button>{/if}</div>
        {#if staff && !start && v.reports?.length}
          <p class="small soft">Or start from an emergency report that is open:</p>
          {#each v.reports as r (r.id)}<button class="mini" onclick={() => newIncident(r)}>{#if r.drill}<span>Drill</span> · {/if}<span translate="no">{r.words}{r.from_name ? ' (' + r.from_name + ')' : ''}</span></button>{/each}
        {/if}
        {#if start}
          <div class="grid" style="margin-top:0.6em">
            <label>Incident name<input bind:value={start.name} maxlength="80" /></label>
            <label>Incident number (if any)<input bind:value={start.number} maxlength="30" /></label>
            <label>Operational period from<input type="datetime-local" bind:value={start.period_from} /></label>
            <label>Operational period to<input type="datetime-local" bind:value={start.period_to} /></label>
          </div>
          <div class="row wrap"><button class="primary" onclick={begin} disabled={!start.name.trim()}>Start</button><button onclick={() => (start = null)}>Cancel</button></div>
        {/if}
      {/if}
    </div>

    <div class="row wrap tabs wide">{#each TABS as [id, title] (id)}<button class:on={tab === id} onclick={() => { tab = id; past = null }}>{title}</button>{/each}</div>
    <select class="narrow" value={tab} onchange={(e) => { tab = e.currentTarget.value; past = null }} aria-label="Part">{#each TABS as [id, title] (id)}<option value={id}>{title}</option>{/each}</select>

    {#if tab === 'board'}<Board {meshfu} {v} {staff} {api} {attempt} {reload} />
    {:else if tab === 'settings' && admin}<Settings {v} {api} {attempt} {reload} />
    {:else if tab === 'past'}
      <div class="card">
        {#if v.incidents.filter((i: any) => i.closed).length > 1}<div class="row phone"><span class="grow"></span><SortPick s={pastSort} /></div>{/if}
        {#if v.incidents.some((i: any) => i.closed)}
          <table class="past"><thead><tr><SortTh s={pastSort} key="name" /><SortTh s={pastSort} key="started" /><SortTh s={pastSort} key="closed" /></tr></thead>
            <tbody>{#each pastSort.sort(v.incidents.filter((i: any) => i.closed)) as i (i.id)}<tr class:on={past?.id === i.id} onclick={() => openPast(i)}><td translate="no">{i.name}</td><td>{clock(i.started)}</td><td>{clock(i.closed)}</td></tr>{/each}</tbody></table>
        {:else}<p class="soft">No closed incidents yet.</p>{/if}
      </div>
      {#if past}
        <div class="row wrap tabs"><strong class="grow" translate="no">{past.name}</strong>
          {#each [['214', 'Activity log'], ['213', 'Messages'], ['205', 'Radio plan']] as [id, w] (id)}<button class:on={pastPart === id} onclick={() => (pastPart = id)}>{w}</button>{/each}
          {#if admin}<button class="danger" onclick={removePast}>Delete…</button>{/if}</div>
        {#if pastPart === '214'}<LogView {meshfu} {v} {staff} {api} {attempt} {reload} incident={past} log={past.log} />
        {:else if pastPart === '213'}<Messages {meshfu} {v} {staff} {api} {attempt} {reload} forms={past.forms} incidentName={past.name} />
        {:else}<RadioPlan {v} {staff} {api} {attempt} {reload} incident={past} />{/if}
      {/if}
    {:else if !v.incident}<p class="soft">Start an incident to use this.</p>
    {:else if tab === '213'}<Messages {meshfu} {v} {staff} {api} {attempt} {reload} />
    {:else if tab === '214'}<LogView {meshfu} {v} {staff} {api} {attempt} {reload} />
    {:else if tab === '205'}<RadioPlan {v} {staff} {api} {attempt} {reload} />
    {:else if tab === 'triage' && staff}<Triage {meshfu} {v} {api} {attempt} {reload} />{/if}
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 64em; min-width: 0; }
  .page :global(.wrap) { flex-wrap: wrap; } .big { font-size: 1.15em; } .gap { margin-left: 0.5em; } .inc { border-left: 3px solid var(--accent); }
  .tabs button.on { background: var(--accent); border-color: var(--accent); color: #fff; }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(13em, 1fr)); gap: 0.5em; margin-bottom: 0.5em; } .grid label { display: flex; flex-direction: column; gap: 0.2em; }
  .past { width: 100%; border-collapse: collapse; } .past td, .past :global(th) { padding: 0.35em 0.4em; border-top: 1px solid var(--line); text-align: left; }
  .past tbody tr { cursor: pointer; } .past tr.on td { background: color-mix(in srgb, var(--accent) 14%, transparent); }
  .inc .grow { flex: 1 1 14em; min-width: 0; overflow-wrap: anywhere; }
  .phone, .narrow { display: none; }
  @media (max-width: 640px) { .page { padding: 0.6em; } .phone { display: flex; } .wide { display: none; } .narrow { display: block; width: 100%; font-weight: 600; } }
</style>
