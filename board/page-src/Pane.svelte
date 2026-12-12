<script lang="ts">
  // The Bulletin board plugin's pane: named boards of short posts that stay. People post here; nodes on the mesh
  // read and post with direct messages (BB LIST, BB READ board, BB POST board words) to a radio that is opted in.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { meshfu.say(e?.message || String(e)); return null } }
  const clock = (t: number) => meshfu.format.clock(t)
  const admin = meshfu.me().role === 'admin', can = meshfu.me().role !== 'viewer'
  let radios = $state<any[]>([])
  let v = $state<any>(null), name = $state('general'), posts = $state<any[]>([]), text = $state(''), newBoard = $state('')
  async function load() { v = (await attempt(() => api('/api/board'))) || v; if (v && !v.boards.some((b: any) => b.board === name)) name = v.boards[0]?.board || 'general'; posts = (await api('/api/board/' + name).catch(() => [])) || [] }
  onMount(async () => { radios = (await meshfu.get('radios').catch(() => [])) || [] })
  const off = meshfu.on('changed', () => load())
  onDestroy(() => { if (typeof off === 'function') off() })
  $effect(() => { void name; load() })
  async function post() { if (await attempt(() => api('/api/board/' + name, 'POST', { text }))) { text = ''; load() } }
  async function addBoard() { const b = newBoard.trim().toLowerCase().replace(/\s+/g, '-'); if (await attempt(() => api('/api/board', 'PUT', { boards: [...v.conf.boards, b] }))) { newBoard = ''; name = b; load() } }
  // the posts sort by anything they show, either way (newest first, as before)
  const postSort = sorter<any>('board-posts', {
    who: { label: 'Who', get: (p) => p.who },
    t: { label: 'Time', get: (p) => p.t, kind: 'time' },
    mesh: { label: 'Over the mesh', get: (p) => p.via === 'mesh', kind: 'flag' },
    text: { label: 'Text', get: (p) => p.text },
  }, 't')
  const save = async (body: object) => { if (await attempt(() => api('/api/board', 'PUT', body))) load() }
</script>

<div class="page">
  <h2>Bulletin board</h2>
  {#if !v}<p class="soft">Loading…</p>
  {:else}
    <div class="card">
      <div class="row wrap">
        {#each v.boards as b (b.board)}<button class:primary={name === b.board} onclick={() => (name = b.board)}><span translate="no">{b.board}</span> <span class="small">({b.posts})</span></button>{/each}
        {#if admin}<input bind:value={newBoard} placeholder="New board name" maxlength="20" style="width:10em" aria-label="New board name" /><button onclick={addBoard} disabled={!newBoard.trim()}>Add board</button>{/if}
      </div>
      {#if can}
        <div class="row" style="margin-top:0.7em"><input bind:value={text} maxlength="180" placeholder="Post a notice to this board (180 characters)" aria-label="Notice" onkeydown={(e) => e.key === 'Enter' && text.trim() && post()} /><button class="primary" onclick={post} disabled={!text.trim()}>Post</button></div>
      {/if}
      <div class="posts">
        {#if posts.length > 1}<div class="row sortrow"><span class="grow"></span><SortPick s={postSort} /></div>{/if}
        {#each postSort.sort(posts) as p (p.id)}
          <div class="post"><div class="small soft">{#if p.node_id}<button class="link" onclick={() => meshfu.open({ node: { radio: p.radio_id, id: p.node_id } })} translate="no">{p.who}</button>{:else}<span translate="no">{p.who}</span>{/if} · {clock(p.t)}{p.via === 'mesh' ? ' · over the mesh' : ''}{#if can} <button class="mini" onclick={async () => { if (confirm('Delete this post?')) { await attempt(() => api('/api/board/posts/' + p.id, 'DELETE')); load() } }}>Delete</button>{/if}</div><div translate="no">{p.text}</div></div>
        {:else}<p class="soft">Nothing on this board yet.</p>{/each}
      </div>
    </div>
    <div class="card small">
      <h3>From the mesh</h3>
      <p>A node reads and posts by sending a direct message to one of the radios checked below:</p>
      <p class="cmds"><code>BB LIST</code> <code>BB READ board</code> <code>BB POST board words</code></p>
      <p>Answers are automatic messages: at most three for one command, through the radio's airtime limit, and never while MeshFu is dark.</p>
      {#each radios as r (r.id)}<label class="row check"><input type="checkbox" checked={!!v.conf.radios[r.id]} disabled={!admin} onchange={(e) => save({ radios: { ...v.conf.radios, [r.id]: e.currentTarget.checked } })} style="width:auto" /> {r.label}</label>{:else}<p class="soft">No radios yet.</p>{/each}
      <label class="row" style="margin-top:0.5em">Keep posts for <select value={v.conf.keep_days} disabled={!admin} style="width:auto" onchange={(e) => save({ keep_days: Number(e.currentTarget.value) })}>{#each [1, 3, 7, 14, 30, 90, 365] as d}<option value={d}>{d === 1 ? '1 day' : `${d} days`}</option>{/each}</select></label>
    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 56em; min-width: 0; } .wrap { flex-wrap: wrap; }
  .link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline dotted; cursor: pointer; }
  .posts { margin-top: 0.8em; } .sortrow { margin-bottom: 0.3em; } .cmds code { margin-right: 0.8em; } .post { padding: 0.5em 0; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
</style>
