<script lang="ts">
  // The Casualty and ICS to TAK plugin's pane: the settings of its three parts, the casualty reports TAK devices sent
  // (with the nine lines of one), the patients of Teams and incidents with what each one's marker says on the TAK
  // maps, and the ICS forms shared with the TAK devices as files.
  // (a plugin: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Hint from '../../lib/Hint.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const say = (t: string) => meshfu.say(t)
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  // a moment as this person reads times in MeshFu; in a locked frame (high-security mode) the page has no such helper
  const when = (t: number) => (meshfu.format?.clock ? meshfu.format.clock(t) : new Date(t * 1000).toLocaleString())
  const role = $derived(meshfu.me().role), admin = $derived(role === 'admin'), operator = $derived(admin || role === 'operator')
  const counted = (n: number, one: string, many: string) => (n === 1 ? one : many.replace('{n}', String(n)))

  let v = $state<any>(null), f = $state<any>(null), busy = $state(false), picked = $state<number | null>(null), pickedPatient = $state<number | null>(null)
  // the view from the server; with form, the settings form starts again from what is saved
  function take(view: any, form = false) { v = view; if (form || !f) f = { ...view.conf } }
  async function load(form = false) { const out = await attempt(() => api('/api/tak-casualty')); if (out) take(out, form) }
  onMount(() => {
    load(true)
    let wait: any
    const off = meshfu.on?.('changed', () => { clearTimeout(wait); wait = setTimeout(() => load(), 400) })
    const offGranted = meshfu.on?.('granted', () => load())
    const timer = setInterval(() => { if (document.visibilityState === 'visible') load() }, 60000)
    return () => { clearInterval(timer); clearTimeout(wait); off?.(); offGranted?.() }
  })
  async function act(path: string, method: string, done = '', body?: any) {
    busy = true
    const out: any = await attempt(() => api(path, method, body))
    busy = false
    if (out) { take(out); if (done) say(done) }
    return out
  }
  async function save() {
    if (f.names && !v.conf.names && !confirm('Every TAK device connected to this server will see each patient’s tag number, where they were found and the note. Enable this?')) return
    busy = true
    const out = await attempt(() => api('/api/tak-casualty', 'PUT', { in: !!f.in, to_teams: !!f.to_teams, out: !!f.out, out_as: f.out_as, names: !!f.names, forms: !!f.forms }))
    busy = false
    if (out) { take(out, true); say('Saved.') }
  }

  // ---- casualty reports: the words of the nine lines, as TAK apps show them
  const RANK = ['urgent', 'urgent_surgical', 'priority', 'routine', 'convenience']
  const PRECEDENCE: Record<string, string> = { urgent: 'Urgent', urgent_surgical: 'Urgent surgical', priority: 'Priority', routine: 'Routine', convenience: 'Convenience' }
  const EQUIPMENT: Record<string, string> = { equipment_none: 'None', hoist: 'Hoist', extraction_equipment: 'Extraction equipment', ventilator: 'Ventilator', equipment_other: 'Other' }
  const SECURITY = ['No enemy troops in area', 'Possible enemy troops in area', 'Enemy troops, approach with caution', 'Enemy troops, armed escort required']
  const MARKING = ['Panels', 'Pyrotechnic signal', 'Smoke', 'None', 'Other']
  const NATIONALITY: Record<string, string> = { us_military: 'Coalition military', us_civilian: 'Coalition civilian', nonus_military: 'Non-coalition forces', nonus_civilian: 'Non-coalition citizen', epw: 'Opposing force or detainee', child: 'Child' }
  const TERRAIN: Record<string, string> = { terrain_none: 'None', terrain_slope: 'Sloping terrain', terrain_rough: 'Rough terrain', terrain_loose: 'Loose sand or dirt', terrain_other: 'Other' }
  const LANDING: Record<string, string> = { obstacles: 'Obstacles', winds_are_from: 'Winds are from', friendlies: 'Friendly forces', enemy: 'Enemy forces', hlz_remarks: 'Landing zone remarks',
    zone_prot_selection: 'Protected zone', zone_protected_coord: 'Protected zone position', zone_prot_marker: 'Protected zone marker', marked_by: 'Marked by' }
  const ZMIST: [string, string][] = [['z', 'Zap number'], ['m', 'Mechanism of injury'], ['i', 'Injury sustained'], ['s', 'Symptoms and signs'], ['t', 'Treatment given']]
  const stateOf = (r: any) => (r.state === 'closed' ? 'Closed' : r.stale ? 'Stale' : 'Open')
  const coords = (r: any) => (r.lat == null ? '' : `${r.lat.toFixed(5)}, ${r.lon.toFixed(5)}`)
  const placeName = (r: any) => (r.place ? (r.place.near ? `Close to ${r.place.name}` : r.place.name) : '')
  const rank = (r: any) => (r.top ? RANK.indexOf(r.top) : null)
  const COLS = {
    title: { label: 'Title', get: (r: any) => r.title },
    top: { label: 'Urgency', get: rank, kind: 'number' as const },
    patients: { label: 'Patients', get: (r: any) => r.patients, kind: 'number' as const },
    place: { label: 'Place', get: (r: any) => placeName(r) || coords(r) },
    from: { label: 'From', get: (r: any) => r.from },
    t: { label: 'Updated', get: (r: any) => r.t, kind: 'time' as const },
    state: { label: 'State', get: stateOf },
  }
  // with patients added to the patient list the table has one more column, so that list has a sorter of its own
  const sortPlain = sorter<any>('tak-casualty-reports', COLS, 't')
  const sortListed = sorter<any>('tak-casualty-reports-listed', { ...COLS, added: { label: 'On the patient list', get: (r: any) => r.teams.added.length, kind: 'number' as const } }, 't')
  const listing = $derived(!!v?.conf.to_teams)
  const rs = $derived(listing ? sortListed : sortPlain)
  const reports = $derived(rs.sort(v?.reports || []))
  const one = $derived((v?.reports || []).find((r: any) => r.id === picked) || null)
  const show = (lat: number, lon: number, name: string) => meshfu.map?.focus?.({ lat, lon, name })
  const TEAMS_NOTE: Record<string, string> = {
    teams_off: 'Not added to the patient list: Teams and incidents is not enabled.',
    no_incident: 'Not added to the patient list: no incident is open in Teams and incidents.',
    no_precedence: 'Not added to the patient list: this report gives no precedence, so there is no triage color to assign.',
  }
  async function remove(r: any) { if (confirm('Delete this casualty report from the list?') && (await act('/api/tak-casualty/reports/' + r.id, 'DELETE', 'Deleted.'))) picked = null }
  async function addPatients(r: any) {
    const out = await act(`/api/tak-casualty/reports/${r.id}/patients`, 'POST')
    if (out) say(out.added ? counted(out.added, '1 patient added to the patient list.', '{n} patients added to the patient list.') : 'No patient was added.')
  }

  // ---- patients on the TAK maps
  const TRIAGE: Record<string, string> = { red: 'Red', yellow: 'Yellow', green: 'Green', black: 'Black' }
  const ORDER = ['red', 'yellow', 'green', 'black']
  const ON: Record<string, string> = { shown: 'Yes', pending: 'At the next refresh', dark: 'No: MeshFu is dark', no_place: 'No: no position', taken: 'No: taken away',
    from_tak: 'No: from a TAK device’s report', over: 'No: over the marker limit' }
  const ps = sorter<any>('tak-casualty-patients', {
    id: { label: 'Patient', get: (p: any) => p.id, kind: 'number' as const },
    color: { label: 'Triage', get: (p: any) => ORDER.indexOf(p.color), kind: 'number' as const },
    tag: { label: 'Tag number', get: (p: any) => p.tag },
    on: { label: 'On TAK maps', get: (p: any) => ON[p.on] || p.on },
    name: { label: 'Marker name', get: (p: any) => (p.on === 'shown' || p.on === 'pending' || p.on === 'dark' ? p.name : '') },
  }, 'color')
  const patients = $derived(ps.sort(v?.patients || []))
  const onePatient = $derived((v?.patients || []).find((p: any) => p.id === pickedPatient) || (v?.patients || []).find((p: any) => p.on === 'shown') || null)

  // ---- forms and shared files
  const FORM_STATE: Record<string, string> = { received: 'Received', sent: 'Sent', draft: 'Not sent' }
  const formNote = (x: any) => (x.id === '205' ? counted(x.count ?? 0, '1 channel', '{n} channels') : x.id === '214' ? counted(x.count ?? 0, '1 line', '{n} lines') : FORM_STATE[x.state] || '')
  const fs = sorter<any>('tak-casualty-forms', {
    kind: { label: 'Form', get: (x: any) => x.kind },
    title: { label: 'Title', get: (x: any) => x.title },
    note: { label: 'Status', get: formNote },
    t: { label: 'Date', get: (x: any) => x.t, kind: 'time' as const },
  }, 'kind')
  const forms = $derived(fs.sort(v?.forms?.list || []))
  const size = (n: number) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1048576).toFixed(1)} MB`)
  const ss = sorter<any>('tak-casualty-files', {
    name: { label: 'File', get: (x: any) => x.name },
    incident: { label: 'Incident', get: (x: any) => x.incident },
    size: { label: 'Size', get: (x: any) => x.size, kind: 'number' as const },
    t: { label: 'Shared', get: (x: any) => x.t, kind: 'time' as const },
    by: { label: 'Shared by', get: (x: any) => x.by },
  }, 't')
  const files = $derived(ss.sort(v?.files || []))
  async function share(x: any) {
    if (!confirm('Share this form with the TAK devices? Every device connected to this server can then download it.')) return
    // the form's dates and times are written on this browser's clock
    await act('/api/tak-casualty/files', 'POST', 'Shared with the TAK devices.', { form: x.id, tz: -new Date().getTimezoneOffset() })
  }
  async function unshare(x: any) {
    if (!confirm('Remove this file? TAK devices can no longer download it. A device that already downloaded it keeps its copy.')) return
    const out = await act('/api/tak-casualty/files/' + x.hash, 'DELETE')
    if (out) say(out.removed ? 'Removed.' : 'MeshFu no longer had this file. It was removed from the list.')
  }
</script>

<div class="page">
  <h2>Casualty and ICS to TAK</h2>
  <p class="small soft">Keeps the casualty reports that TAK devices connected to this server send, shows the patients of Teams and incidents on those devices' maps, and shares ICS forms with them as files. Each part has its own setting, and all are disabled at first.</p>
  {#if !v || !f}<p class="soft">Loading…</p>
  {:else}
    {#if v.dark}<p class="note">MeshFu is dark: no patient markers are shown and no forms are shared.</p>{/if}
    {#if !v.teams}<p class="note">Teams and incidents is not enabled. Casualty reports from TAK devices are still listed here. Patients on the TAK maps and ICS forms need Teams and incidents.</p>
    {:else if !v.patients_read}<p class="note">Reading Teams' patients and forms is not allowed yet. An administrator allows it in the Plugin manager (Casualty and ICS to TAK, Permissions).</p>
    {:else if !v.patients_write && v.conf.to_teams}<p class="note">Adding patients to Teams' list is not allowed yet. An administrator allows it in the Plugin manager (Casualty and ICS to TAK, Permissions).</p>{/if}

    <div class="card">
      <h3>Settings</h3>
      {#if !admin}
        <p class="small soft">Only administrators change these settings.</p>
        <ul class="small plain">
          <li>{v.conf.in ? 'Reading casualty reports from TAK devices is enabled.' : 'Reading casualty reports from TAK devices is disabled.'}</li>
          <li>{v.conf.out ? 'Showing patients on the TAK maps is enabled.' : 'Showing patients on the TAK maps is disabled.'}</li>
          <li>{v.conf.forms ? 'Sharing ICS forms with TAK devices is enabled.' : 'Sharing ICS forms with TAK devices is disabled.'}</li>
        </ul>
      {:else}
        <h4>From TAK devices</h4>
        <label class="tick"><input type="checkbox" bind:checked={f.in} /> <span>Enable reading casualty reports from TAK devices</span><Hint text="A casualty report (the 9-line MEDEVAC or CASEVAC request of a TAK app) that a connected device sends to everyone is listed below. A report sent only to selected contacts is not read." /></label>
        <label class="tick"><input type="checkbox" bind:checked={f.to_teams} disabled={!f.in} /> <span>Also add their patients to the patient list of Teams and incidents</span><Hint text="Each patient a report counts is added to the open incident's patient list with a triage color: red for urgent and urgent surgical, yellow for priority, green for routine and convenience. A report only adds patients. It never changes or removes a patient that is on the list." /></label>
        {#if f.to_teams}<p class="small soft indent">Evacuation precedence and triage color are not the same scale. The color given here is a starting point: check each patient and correct the color in Teams and incidents.</p>{/if}
        <h4>To TAK devices</h4>
        <label class="tick"><input type="checkbox" bind:checked={f.out} /> <span>Enable showing patients on the TAK devices' maps</span><Hint text="The patients of the open incident in Teams and incidents that have a position are shown. Patients who were taken away, and patients that came from a TAK device's own report, are not shown." /></label>
        <label class="pickrow"><span>Show each patient as</span><Hint text="A marker is a spot on the map in the triage color. A casualty report opens in the TAK app's own MEDEVAC tool, with one patient in the precedence that matches the triage color. Of the other lines, only security (no enemy troops in area) and marking (none) are filled in, because the app always shows a choice for those two." />
          <select bind:value={f.out_as} disabled={!f.out}><option value="marker">A marker in the triage color</option><option value="report">A casualty report (9-line)</option></select></label>
        <label class="tick"><input type="checkbox" bind:checked={f.names} disabled={!f.out} /> <span>Include tag numbers, places and notes</span></label>
        <p class="warn small indent"><strong>Warning:</strong> <span>A patient's tag number, where they were found and the note are sensitive. When this is enabled, every TAK device connected to this server sees them.</span> <span>When it is disabled, a marker shows only the triage color and the patient's number in the list below.</span></p>
        <h4>ICS forms</h4>
        <label class="tick"><input type="checkbox" bind:checked={f.forms} /> <span>Enable sharing ICS forms with TAK devices</span><Hint text="Operators can then share one form at a time as a PDF file. Every TAK device connected to this server can list and download a shared file." /></label>
        <div class="row wrap" style="margin-top:0.7em"><button class="primary" onclick={save} disabled={busy}>Save</button></div>
      {/if}
    </div>

    <div class="card">
      <h3>Casualty reports from TAK devices</h3>
      {#if !v.staff}
        <p class="small soft">Only operators and administrators see casualty reports and patients.</p>
        <p class="small">{counted(v.counts.open, '1 casualty report is open.', '{n} casualty reports are open.')}</p>
      {:else}
        <p class="small soft">{#if !v.conf.in}<span>Reading is disabled: casualty reports from TAK devices are not listed.</span>
          {:else}<span>{counted(v.counts.open, '1 casualty report is open.', '{n} casualty reports are open.')}</span> <span>{counted(v.counts.closed, '1 report is closed.', '{n} reports are closed.')}</span>{/if}</p>
        {#if v.in_note}<p class="note small">{`The list is full (${v.most} reports), so a new casualty report was not kept. Delete closed reports to make room.`}</p>{/if}
        {#if v.reports.length}
          <div class="narrow"><SortPick s={rs} /></div>
          <div class="scroll"><table class="small">
            <thead><tr><SortTh s={rs} key="title" /><SortTh s={rs} key="top" /><SortTh s={rs} key="patients" /><SortTh s={rs} key="place" /><SortTh s={rs} key="from" /><SortTh s={rs} key="t" /><SortTh s={rs} key="state" />{#if listing}<SortTh s={rs} key="added" />{/if}</tr></thead>
            <tbody>{#each reports as r (r.id)}
              <tr class:picked={one?.id === r.id}>
                <td><button class="link" translate="no" onclick={() => (picked = picked === r.id ? null : r.id)} title="Show this report">{r.title || 'Untitled'}</button></td>
                <td><span class="lab">Urgency</span><span class:urgent={r.top === 'urgent' || r.top === 'urgent_surgical'}>{r.top ? PRECEDENCE[r.top] : 'Not given'}</span></td>
                <td><span class="lab">Patients</span><span>{r.patients}</span></td>
                <td class:none={r.lat == null}><span class="lab">Place</span>{#if r.place?.near}<span>{placeName(r)}</span>{:else}<span translate="no">{placeName(r) || coords(r)}</span>{/if}</td>
                <td class:none={!r.from}><span class="lab">From</span><span translate="no">{r.from}</span></td>
                <td><span class="lab">Updated</span><span class="soft">{when(r.t)}</span></td>
                <td><span class="lab">State</span><span class:closed={r.state === 'closed'}>{stateOf(r)}</span></td>
                {#if listing}<td><span class="lab">On the patient list</span><span>{r.teams.added.length}</span></td>{/if}
              </tr>
            {/each}</tbody>
          </table></div>
        {:else if v.conf.in}<p class="small soft">No casualty report has been received.</p>{/if}
      {/if}
    </div>

    {#if one}
      <div class="card">
        <div class="row wrap">
          <h3 class="head"><span>Casualty report</span> <span translate="no">{one.title}</span></h3>
          {#if one.lat != null && meshfu.map?.focus}<button onclick={() => show(one.lat, one.lon, one.title)}>Show on the map</button>{/if}
          {#if operator}
            {#if one.state === 'open'}<button onclick={() => act(`/api/tak-casualty/reports/${one.id}/close`, 'POST', 'Closed.')} disabled={busy}>Close</button>
            {:else}<button onclick={() => act(`/api/tak-casualty/reports/${one.id}/reopen`, 'POST', 'Reopened.')} disabled={busy}>Reopen</button><button class="danger" onclick={() => remove(one)} disabled={busy}>Delete</button>{/if}
          {/if}
        </div>
        <p class="small soft">
          {#if one.state === 'closed'}<span>{one.closed_how === 'device' ? `Closed: a TAK device (${one.closed_by || '?'}) deleted the report.` : `Closed here by ${one.closed_by || '?'}.`}</span>
          {:else if one.stale}<span>Stale: the report's own expiry time has passed and no TAK device has sent it again.</span>{/if}
          <span>{`First received ${when(one.first)}.`}</span> <span>{`Last received ${when(one.t)}.`}</span>
        </p>
        <dl class="lines small">
          <dt>1. Location</dt>
          <dd>{#if one.lat != null}<span translate="no">{coords(one)}</span>{#if one.place?.near}<span class="soft then">{placeName(one)}</span>{:else if placeName(one)}<span class="soft then" translate="no">{placeName(one)}</span>{/if}{:else}<span class="soft">No position</span>{/if}</dd>
          <dt>2. Call sign and frequency</dt>
          <dd translate="no">{[one.fields.callsign, one.fields.freq].filter(Boolean).join(' · ') || '—'}</dd>
          <dt>3. Patients by precedence</dt>
          <dd>{#each RANK.filter((k) => one.fields.urgency[k]) as k (k)}<span class="item"><span>{PRECEDENCE[k]}</span> <b>{one.fields.urgency[k]}</b></span>{:else}<span class="soft">Not given</span>{/each}</dd>
          <dt>4. Special equipment</dt>
          <dd>{#each one.fields.equipment as k (k)}<span class="item">{EQUIPMENT[k] || k}</span>{:else}<span class="soft">Not given</span>{/each}{#if one.fields.equipment_detail}<span class="then" translate="no">{one.fields.equipment_detail}</span>{/if}</dd>
          <dt>5. Patients by type</dt>
          <dd><span class="item"><span>Litter</span> <b>{one.fields.litter}</b></span><span class="item"><span>Ambulatory</span> <b>{one.fields.ambulatory}</b></span></dd>
          <dt>6. Security at the pick-up site</dt>
          <dd>{#if one.fields.security != null}<span>{SECURITY[one.fields.security]}</span>{:else}<span class="soft">Not given</span>{/if}</dd>
          <dt>7. Marking of the pick-up site</dt>
          <dd>{#if one.fields.marking != null}<span>{MARKING[one.fields.marking]}</span>{:else}<span class="soft">Not given</span>{/if}{#if one.fields.marking_other}<span class="then" translate="no">{one.fields.marking_other}</span>{/if}</dd>
          <dt>8. Patients by nationality</dt>
          <dd>{#each Object.keys(NATIONALITY).filter((k) => one.fields.nationality[k]) as k (k)}<span class="item"><span>{NATIONALITY[k]}</span> <b>{one.fields.nationality[k]}</b></span>{:else}<span class="soft">Not given</span>{/each}</dd>
          <dt>9. Terrain and obstacles</dt>
          <dd>{#each one.fields.terrain as k (k)}<span class="item"><span>{TERRAIN[k] || k}</span>{#if k === 'terrain_slope' && one.fields.slope_dir} <span translate="no">{one.fields.slope_dir}</span>{/if}</span>{:else}<span class="soft">Not given</span>{/each}{#if one.fields.terrain_detail}<span class="then" translate="no">{one.fields.terrain_detail}</span>{/if}</dd>
          {#each Object.keys(LANDING).filter((k) => one.fields.landing[k]) as k (k)}<dt>{LANDING[k]}</dt><dd translate="no">{one.fields.landing[k]}</dd>{/each}
          {#if one.fields.remarks || one.fields.medline_remarks}<dt>Remarks</dt><dd translate="no" class="pre">{[one.fields.remarks, one.fields.medline_remarks].filter(Boolean).join('\n')}</dd>{/if}
        </dl>
        {#each one.fields.zmist as z (z.title)}
          <h4><span translate="no">{z.title}</span></h4>
          <dl class="lines small">{#each ZMIST as [k, label] (k)}{#if z[k]}<dt>{label}</dt><dd translate="no">{z[k]}</dd>{/if}{/each}</dl>
        {/each}
        {#if v.conf.to_teams}
          <h4>Patient list of Teams and incidents</h4>
          {#if one.teams.added.length}
            <p class="small"><span>{counted(one.teams.added.length, '1 patient of this report was added:', '{n} patients of this report were added:')}</span> {#each one.teams.added as a (a.id)}<span class="item"><span class="dot dot-{a.color}"></span><span translate="no">{a.tag}</span></span>{/each}</p>
          {/if}
          {#if one.teams.differs}<p class="note small">This report changed after its patients were added. A TAK device never changes the patient list: check the triage colors in Teams and incidents.</p>{/if}
          {#if TEAMS_NOTE[one.teams.note]}<p class="small soft">{TEAMS_NOTE[one.teams.note]}</p>{/if}
          {#if one.teams.note === 'most'}<p class="small soft">{`Not every patient was added: this plugin adds at most ${v.most_added} patients to one incident.`}</p>{/if}
          {#if one.teams.note === 'refused'}<p class="small soft">{`Teams and incidents did not add a patient: ${one.teams.error}`}</p>{/if}
          {#if one.patients > v.per_report}<p class="small soft">{`Only the first ${v.per_report} patients of a report are added.`}</p>{/if}
          {#if operator && one.teams.missing > 0 && v.teams}<button onclick={() => addPatients(one)} disabled={busy}>Add to the patient list</button>{/if}
        {/if}
      </div>
    {/if}

    {#if v.staff}
      <div class="card">
        <div class="row wrap">
          <h3 class="head">Patients on the TAK maps</h3>
          {#if operator && v.conf.out}<button onclick={() => act('/api/tak-casualty/refresh', 'POST', 'Markers refreshed.')} disabled={busy}>Refresh now</button>{/if}
        </div>
        <p class="small soft">{#if !v.conf.out}<span>Showing patients is disabled: nothing is on the TAK maps.</span>
          {:else if v.why === 'teams_off'}<span>Teams and incidents is not enabled: there are no patients to show.</span>
          {:else if v.why === 'no_incident'}<span>No incident is open in Teams and incidents: there are no patients to show.</span>
          {:else}<span>{counted(v.shown, '1 patient is on the TAK maps.', '{n} patients are on the TAK maps.')}</span> <span>{v.conf.names ? 'Markers include tag numbers, places and notes.' : 'Markers show only the triage color and the patient number.'}</span>{/if}</p>
        {#if v.out_note}<p class="note small">{`Some markers could not be shown: ${v.out_note}`}</p>{/if}
        {#if v.conf.out && v.patients.length}
          <div class="narrow"><SortPick s={ps} /></div>
          <div class="scroll"><table class="small">
            <thead><tr><SortTh s={ps} key="id" /><SortTh s={ps} key="color" /><SortTh s={ps} key="tag" /><SortTh s={ps} key="on" /><SortTh s={ps} key="name" /></tr></thead>
            <tbody>{#each patients as p (p.id)}
              <tr class:picked={onePatient?.id === p.id}>
                <td><button class="link" onclick={() => (pickedPatient = p.id)} title="Preview this marker">{p.id}</button></td>
                <td><span class="lab">Triage</span><span class="dot dot-{p.color}"></span><span>{TRIAGE[p.color]}</span></td>
                <td><span class="lab">Tag number</span><span translate="no">{p.tag}</span></td>
                <td><span class="lab">On TAK maps</span><span class:yes={p.on === 'shown'}>{ON[p.on] || p.on}</span></td>
                <td class:none={!(p.on === 'shown' || p.on === 'pending' || p.on === 'dark')}><span class="lab">Marker name</span><span translate="no">{p.on === 'shown' || p.on === 'pending' || p.on === 'dark' ? p.name : ''}</span></td>
              </tr>
            {/each}</tbody>
          </table></div>
          {#if onePatient && (onePatient.on === 'shown' || onePatient.on === 'pending' || onePatient.on === 'dark')}
            <h4>Marker preview</h4>
            <p class="small soft">{onePatient.on === 'shown' ? 'This is the marker on the TAK maps now.' : 'This patient is not on the TAK maps now. This is what the marker would say.'}</p>
            <p class="small soft">As TAK devices receive it, in English:</p>
            <p class="name" translate="no">{onePatient.name}</p>
            <pre class="remarks" translate="no">{onePatient.remarks}</pre>
            <p class="small soft">{v.conf.out_as === 'report' ? 'Each patient is shown as a casualty report (type b-r-f-h-c) with one patient.' : 'Each patient is shown as a spot marker (type b-m-p-s-m) in the triage color.'}</p>
          {/if}
        {:else if v.conf.out && !v.why}<p class="small soft">No patient is listed in the open incident.</p>{/if}
      </div>
    {/if}

    <div class="card">
      <h3>ICS forms for TAK devices</h3>
      {#if !v.conf.forms}<p class="small soft">Sharing forms is disabled.</p>
      {:else if v.staff}
        {#if v.forms.incident}
          <p class="small soft">{v.forms.incident.closed ? `Forms of the closed incident ${v.forms.incident.name}.` : `Forms of the open incident ${v.forms.incident.name}.`}</p>
          <div class="narrow"><SortPick s={fs} /></div>
          <div class="scroll"><table class="small">
            <thead><tr><SortTh s={fs} key="kind" /><SortTh s={fs} key="title" /><SortTh s={fs} key="note" /><SortTh s={fs} key="t" />{#if operator}<th></th>{/if}</tr></thead>
            <tbody>{#each forms as x (x.id)}
              <tr>
                <td><strong translate="no">{x.kind}</strong></td>
                <td class="long"><span class="lab">Title</span>{#if x.id === '205'}<span>Incident Radio Communications Plan</span>{:else if x.id === '214'}<span>Activity Log</span>{:else}<span translate="no">{x.title}</span>{/if}</td>
                <td class:none={!formNote(x)}><span class="lab">Status</span><span>{formNote(x)}</span></td>
                <td class:none={!x.t}><span class="lab">Date</span><span class="soft">{x.t ? when(x.t) : ''}</span></td>
                {#if operator}<td><button class="mini" onclick={() => share(x)} disabled={busy || v.dark}>Share with TAK devices</button></td>{/if}
              </tr>
            {/each}</tbody>
          </table></div>
          <p class="small soft">A shared form is a PDF in a data package. TAK apps list it among this server's data packages, and each person downloads it from there.</p>
        {:else}<p class="small soft">{v.teams ? 'Teams and incidents has no incident yet, so there are no forms.' : 'Teams and incidents is not enabled, so there are no forms.'}</p>{/if}
      {:else}<p class="small soft">Operators share forms with the TAK devices.</p>{/if}
      {#if v.files.length}
        <h4>Shared files</h4>
        <div class="narrow"><SortPick s={ss} /></div>
        <div class="scroll"><table class="small">
          <thead><tr><SortTh s={ss} key="name" /><SortTh s={ss} key="incident" /><SortTh s={ss} key="size" /><SortTh s={ss} key="t" /><SortTh s={ss} key="by" />{#if operator}<th></th>{/if}</tr></thead>
          <tbody>{#each files as x (x.hash)}
            <tr>
              <td class="long"><span translate="no">{x.name}</span></td>
              <td class="long" class:none={!x.incident}><span class="lab">Incident</span><span translate="no">{x.incident}</span></td>
              <td><span class="lab">Size</span><span translate="no">{size(x.size)}</span></td>
              <td><span class="lab">Shared</span><span class="soft">{when(x.t)}</span></td>
              <td class:none={!x.by}><span class="lab">Shared by</span><span translate="no">{x.by}</span></td>
              {#if operator}<td><button class="mini" onclick={() => unshare(x)} disabled={busy}>Remove</button></td>{/if}
            </tr>
          {/each}</tbody>
        </table></div>
        <p class="small soft">{`MeshFu keeps a shared file for ${v.keep_days} days. Removing a file does not delete copies that devices already downloaded.`}</p>
      {/if}
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; min-width: 0; max-width: 70em; } .wrap { flex-wrap: wrap; }
  h4 { margin: 0.9em 0 0.3em; font-size: 1em; }
  .note { margin: 0.3em 0; padding: 0.4em 0.6em; border-left: 3px solid var(--accent); background: var(--bg); color: var(--ink); }
  .warn { margin: 0.3em 0 0.3em 1.6em; padding: 0.4em 0.6em; border-left: 3px solid var(--bad); background: var(--bg); color: var(--ink); }
  .indent { margin-left: 1.6em; }
  .plain { margin: 0.2em 0; padding-left: 1.2em; }
  .tick { display: flex; flex-wrap: wrap; gap: 0.35em; align-items: center; margin: 0.35em 0; color: var(--ink); } .tick input { width: auto; margin: 0; flex: none; } .tick > span { flex: 0 1 auto; min-width: 0; }
  .pickrow { display: flex; flex-wrap: wrap; gap: 0.35em; align-items: center; margin: 0.35em 0 0.35em 1.6em; color: var(--ink); } .pickrow select { width: auto; max-width: 100%; min-width: 0; }
  select, input { max-width: 100%; }
  .scroll { overflow-x: auto; max-height: 60vh; overflow-y: auto; margin-top: 0.5em; }
  table { width: 100%; border-collapse: collapse; white-space: nowrap; }
  .lab, .narrow { display: none; }
  table :global(th) { text-align: left; position: sticky; top: 0; background: var(--panel); color: var(--soft); }
  table :global(th), td { padding: 0.25em 0.8em 0.25em 0; border-bottom: 1px solid var(--line); }
  table :global(th[aria-sort="ascending"]), table :global(th[aria-sort="descending"]) { color: var(--accent); }
  tr.picked td { background: var(--bg); }
  .urgent { color: var(--bad); font-weight: 600; } .yes { color: var(--ok); } .closed { color: var(--soft); }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-align: left; cursor: pointer; font: inherit; max-width: 100%; overflow-wrap: anywhere; white-space: normal; }
  .lines { display: grid; grid-template-columns: minmax(9em, max-content) 1fr; gap: 0.25em 1em; margin: 0.4em 0; } .lines dt { color: var(--soft); } .lines dd { margin: 0; min-width: 0; overflow-wrap: anywhere; }
  .head { flex: 1 1 12em; min-width: 0; margin: 0; overflow-wrap: anywhere; }
  td.long { white-space: normal; overflow-wrap: anywhere; min-width: 8em; }
  .then { margin-left: 0.4em; }
  .item { display: inline-flex; gap: 0.3em; align-items: center; margin-right: 0.9em; } .pre { white-space: pre-wrap; }
  /* a triage color is shown as a small ring beside its name: the name is the text, in the theme's own color */
  .dot { display: inline-block; width: 0; height: 0; border: 0.38em solid var(--soft); border-radius: 50%; margin-right: 0.35em; vertical-align: middle; outline: 1px solid var(--line); flex: none; }
  .dot-red { border-color: #dc2626; } .dot-yellow { border-color: #eab308; } .dot-green { border-color: #16a34a; } .dot-black { border-color: #111827; }
  .name { margin: 0.4em 0 0.2em; font-weight: 600; overflow-wrap: anywhere; }
  .remarks { margin: 0 0 0.5em; padding: 0.5em 0.7em; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--ink); font: inherit; white-space: pre-wrap; overflow-wrap: anywhere; }
  @media (max-width: 640px) {
    .narrow { display: block; margin-top: 0.5em; } .scroll { overflow: visible; max-height: none; }
    table, tbody, tr, td { display: block; white-space: normal; } thead { display: none; }
    tr { padding: 0.45em 0; border-bottom: 1px solid var(--line); } td { border: 0; padding: 0.1em 0.3em; min-width: 0; overflow-wrap: anywhere; } td.none { display: none; }
    .lab { display: inline; color: var(--soft); margin-right: 0.5em; }
    .lines { grid-template-columns: 1fr; gap: 0; } .lines dd { margin-bottom: 0.4em; }
    .warn, .indent, .pickrow { margin-left: 0; }
  }
</style>
