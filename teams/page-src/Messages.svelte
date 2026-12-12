<script lang="ts">
  // ICS-213 general messages: written here, sent over the mesh as short lines and printed; received the same way,
  // part by part, and answered.
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import SendTo from './SendTo.svelte'
  import { print213 } from './print'
  let { meshfu, v, staff, api, attempt, reload, forms = null, incidentName = '' }: { meshfu: any; v: any; staff: boolean; api: any; attempt: any; reload: () => void; forms?: any[] | null; incidentName?: string } = $props()
  const list = $derived(forms || v.forms)
  const live = $derived(!forms)
  const clock = (t: number | null) => (t ? meshfu.format.clock(t) : '—')
  const STATE: Record<string, string> = { draft: 'Not sent', sent: 'Sent', partial: 'Parts missing', received: 'Received', replied: 'Answered' }
  const s = sorter<any>('teams-213', {
    number: { label: 'Number', get: (f) => f.number, kind: 'number' },
    dir: { label: 'Way', get: (f) => (f.dir === 'in' ? 'Received' : 'Sent') },
    t: { label: 'Time', get: (f) => f.sent || f.t, kind: 'time' },
    from: { label: 'From', get: (f) => f.from_ || f.node_name },
    to: { label: 'To', get: (f) => f.to_ },
    subject: { label: 'Subject', get: (f) => f.subject },
    state: { label: 'State', get: (f) => STATE[f.state] },
  }, 't')

  let open = $state<number | null>(null), draft = $state<any>(null), lines = $state<string[]>([]), sending = $state(false), busy = $state(false)
  let reply = $state(''), replyBy = $state('')
  const cur = $derived(list.find((f: any) => f.id === open) || null)
  function write(f: any | null) {
    open = null
    draft = f ? { id: f.id, to: f.to_, from: f.from_, subject: f.subject, message: f.message, approved: { ...(f.approved || {}) } }
              : { id: null, to: '', from: '', subject: '', message: '', approved: { name: '', position: '' } }
  }
  async function save() {
    const out = await attempt(() => (draft.id ? api('/api/teams/forms/' + draft.id, 'PUT', draft) : api('/api/teams/forms', 'POST', draft)))
    if (out) { draft = null; open = out.id; reload() }
  }
  $effect(() => { if (cur && cur.dir === 'out' && staff && live) attempt(() => api(`/api/teams/forms/${cur.id}/lines`)).then((x: any) => (lines = x || [])); else lines = [] })
  async function send(to: any) {
    busy = true
    const out = await attempt(() => api(`/api/teams/forms/${cur.id}/send`, 'POST', to))
    busy = false
    if (out) { sending = false; meshfu.say('Sent.'); reload() }
  }
  async function answer(over: boolean) {
    busy = true
    const out = await attempt(() => api(`/api/teams/forms/${cur.id}/reply`, 'POST', { reply, by: replyBy, send: over }))
    busy = false
    if (out) { reply = ''; reload() }
  }
  async function remove() { if (confirm('Delete this message?') && await attempt(() => api('/api/teams/forms/' + cur.id, 'DELETE'))) { open = null; reload() } }
</script>

<div class="card">
  <div class="row wrap">
    <h3 class="grow" style="margin:0">General messages (ICS-213)</h3>
    {#if list.length > 1}<span class="phone"><SortPick {s} /></span>{/if}
    {#if staff && live}<button onclick={() => write(null)}>New message</button>{/if}
  </div>
  {#if live && !v.can.hear}<p class="small soft">Messages sent over the mesh are not read: allow this plugin to read messages (its permissions) and choose radios in Settings.</p>{/if}
  {#if list.length}
    <table class="forms">
      <thead><tr><SortTh {s} key="number" label="#" /><SortTh {s} key="dir" /><SortTh {s} key="t" /><SortTh {s} key="from" /><SortTh {s} key="to" /><SortTh {s} key="subject" /><SortTh {s} key="state" /></tr></thead>
      <tbody>
        {#each s.sort(list) as f (f.id)}
          <tr class:on={open === f.id} onclick={() => { open = open === f.id ? null : f.id; draft = null }}>
            <td>{f.number}</td><td>{f.dir === 'in' ? 'Received' : 'Sent'}</td><td>{clock(f.sent || f.t)}</td>
            <td translate="no">{f.from_ || f.node_name || '—'}</td><td translate="no">{f.to_ || '—'}</td><td translate="no">{f.subject || '—'}</td><td>{STATE[f.state]}</td>
          </tr>
        {/each}
      </tbody>
    </table>
  {:else}<p class="soft">No messages yet.</p>{/if}
</div>

{#if draft}
  <div class="card">
    <h3>{draft.id ? 'Change the message' : 'New message'}</h3>
    <div class="grid">
      <label>To (name and position)<input bind:value={draft.to} maxlength="60" /></label>
      <label>From (name and position)<input bind:value={draft.from} maxlength="60" /></label>
      <label>Subject<input bind:value={draft.subject} maxlength="80" /></label>
    </div>
    <label class="col">Message<textarea bind:value={draft.message} rows="5" maxlength="2000"></textarea></label>
    <div class="grid">
      <label>Approved by (name)<input bind:value={draft.approved.name} maxlength="60" /></label>
      <label>Position or title<input bind:value={draft.approved.position} maxlength="60" /></label>
    </div>
    <div class="row wrap"><button class="primary" onclick={save} disabled={!draft.message.trim()}>Save</button><button onclick={() => (draft = null)}>Cancel</button></div>
  </div>
{/if}

{#if cur}
  <div class="card">
    <div class="row wrap"><h3 class="grow" style="margin:0">#{cur.number}: <span translate="no">{cur.subject || '—'}</span></h3>
      <button onclick={() => print213(cur, incidentName || v.incident?.name || '')}>Print</button>
      {#if staff && live && cur.dir === 'out' && cur.state === 'draft'}<button onclick={() => write(cur)}>Change…</button>{/if}
      {#if staff && live}<button class="danger" onclick={remove}>Delete</button>{/if}
    </div>
    <dl>
      <dt>To</dt><dd translate="no">{cur.to_ || '—'}</dd>
      <dt>From</dt><dd translate="no">{cur.from_ || '—'}{#if cur.node_name} ({cur.node_name}){/if}</dd>
      <dt>Message</dt><dd class="msg" translate="no">{cur.message}</dd>
      {#if cur.approved?.name}<dt>Approved by</dt><dd translate="no">{cur.approved.name}{cur.approved.position ? ', ' + cur.approved.position : ''}</dd>{/if}
      {#if cur.missing?.length}<dt>Not received yet</dt><dd>{`Parts ${cur.missing.join(', ')} of ${cur.nparts}`}</dd>{/if}
      {#if cur.reply}<dt>Reply</dt><dd translate="no">{cur.reply}{cur.reply_by ? ' (' + cur.reply_by + ')' : ''}</dd>{/if}
    </dl>
    {#if staff && live && cur.dir === 'out' && lines.length}
      <p class="small soft">{lines.length === 1 ? 'Goes over the mesh as one message.' : `Goes over the mesh as ${lines.length} messages.`}</p>
      {#if cur.state === 'draft' && cur.sent_parts?.length}<p class="small soft">{`${cur.sent_parts.length} of ${lines.length} parts were sent before sending stopped. Sending again to the same radio and channel or node sends only the rest.`}</p>{/if}
      {#if !sending}<button class="primary" onclick={() => (sending = true)} disabled={!v.can.send}>{cur.state === 'sent' ? 'Send again…' : 'Send over the mesh…'}</button>
        {#if !v.can.send}<span class="small soft">Allow this plugin to send messages first (its permissions).</span>{/if}
      {:else}<SendTo radios={v.radios || []} {busy} go={send} cancel={() => (sending = false)} />{/if}
    {/if}
    {#if staff && live && cur.dir === 'in' && !cur.reply && !cur.missing?.length}
      <h3>Reply</h3>
      <textarea bind:value={reply} rows="2" maxlength="400" aria-label="Reply"></textarea>
      <label class="col" style="max-width:20em">Replied by<input bind:value={replyBy} maxlength="60" /></label>
      <div class="row wrap"><button class="primary" onclick={() => answer(true)} disabled={!reply.trim() || busy || !v.can.send}>Send the reply</button><button onclick={() => answer(false)} disabled={!reply.trim() || busy}>Record it only</button></div>
    {/if}
  </div>
{/if}

<style>
  .wrap { flex-wrap: wrap; } .forms { width: 100%; border-collapse: collapse; margin-top: 0.5em; }
  .forms td, .forms :global(th) { padding: 0.35em 0.4em; border-top: 1px solid var(--line); text-align: left; vertical-align: top; }
  .forms tbody tr { cursor: pointer; } .forms tr.on td { background: color-mix(in srgb, var(--accent) 14%, transparent); }
  .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(13em, 1fr)); gap: 0.5em; margin-bottom: 0.5em; }
  .grid label, .col { display: flex; flex-direction: column; gap: 0.2em; margin-bottom: 0.5em; }
  dl { display: grid; grid-template-columns: max-content 1fr; gap: 0.3em 0.8em; } dt { color: var(--soft); } dd { margin: 0; overflow-wrap: anywhere; } .msg { white-space: pre-wrap; }
  .phone { display: none; }
  @media (max-width: 640px) {
    .phone { display: inline; } .forms thead { display: none; } .forms tr { display: block; border-top: 1px solid var(--line); padding: 0.3em 0; }
    .forms td { display: inline-block; border: 0; padding: 0.1em 0.4em 0.1em 0; }
    dl { grid-template-columns: 1fr; } dt { margin-top: 0.3em; }
  }
</style>
