<script lang="ts">
  // The Public page plugin's pane: what people without an account may see, and the link to hand out.
  // (a plugin now: it reaches MeshFu only through `meshfu`, the page interface, version 2)
  import { onMount } from 'svelte'
  let { meshfu }: { meshfu: any } = $props()
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  async function attempt<T>(fn: () => Promise<T>): Promise<T | null> { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  let radios = $state<any[]>([])
  onMount(async () => { radios = (await meshfu.get('radios').catch(() => [])) || [] })

  let v: any = $state(null)
  const admin = meshfu.me().role === 'admin'
  async function load() { v = (await attempt(() => api('/api/public'))) || v }
  async function put(body: any, done = 'Saved.') { const out = await attempt(() => api('/api/public', 'PUT', body)); if (out) { v = out; say(done) } }
  $effect(() => { if (admin) load() })
  const link = $derived(v ? `${location.origin}/public/${v.conf.token}/` : '')
  const embed = $derived(`<iframe src="${link}" style="width:100%;height:640px;border:0" title="Mesh status"></iframe>`)
  const copy = async (text: string) => { try { await navigator.clipboard.writeText(text); say('Copied.') } catch { say('Select the text and copy it.') } }
  const count = (n: number, one: string, many: string) => (n === 1 ? one : many.replace('{n}', String(n)))
  // one whole sentence, built here, so it can be translated as one
  const preview = $derived(v ? `${count(v.preview.nodes.length, '1 node', '{n} nodes')} (${count(v.preview.nodes.filter((n: any) => n.lat != null).length, '1 with a position', '{n} with a position')}, ${v.preview.places}), ${count(v.preview.boards.length, '1 bulletin board', '{n} bulletin boards')}.` : '')
  const toggle = (list: string[], id: string, on: boolean) => (on ? [...new Set([...list, id])] : list.filter((x) => x !== id))
</script>

<div class="page">
  <h2>Public page</h2>
  {#if !admin}<p class="soft">An administrator sets up the public page.</p>
  {:else if !v}<p class="soft">Loading…</p>
  {:else}
    <p class="small soft">A read-only page for people who have no account here. Anyone who has the link can read it, without signing in. It never shows messages, channels, the home base, notes, people or signal details.</p>
    <div class="card">
      <h3>The link</h3>
      <div class="row"><input readonly value={link} aria-label="Link to the public page" translate="no" onfocus={(e) => e.currentTarget.select()} /><button onclick={() => copy(link)}>Copy</button><a class="button" href={link} target="_blank" rel="noopener">Open</a></div>
      <label for="pe">To put it inside another web page</label>
      <div class="row"><input id="pe" readonly value={embed} translate="no" onfocus={(e) => e.currentTarget.select()} /><button onclick={() => copy(embed)}>Copy</button></div>
      <p class="small soft">The link works only while this plugin is enabled, and only from where this server can be reached. <button class="danger" onclick={() => { if (confirm('Make a new link? The old link stops working at once.')) put({ new_link: true }, 'New link made. The old one no longer works.') }}>Generate new link</button></p>
    </div>
    <div class="card">
      <h3>Shows</h3>
      <label for="pt">Title</label><input id="pt" value={v.conf.title} maxlength="80" onchange={(e) => put({ title: e.currentTarget.value })} />
      <label for="pn">A line under the title (optional)</label><input id="pn" value={v.conf.note} maxlength="300" onchange={(e) => put({ note: e.currentTarget.value })} />
      <label for="pw">Nodes</label>
      <select id="pw" value={v.conf.nodes} onchange={(e) => put({ nodes: e.currentTarget.value })}><option value="none">None</option><option value="ours">Our own nodes and team members</option><option value="all">Every node heard</option></select>
      {#if v.conf.nodes !== 'none'}
        <span class="lbl">Radios (none selected means all)</span>
        {#each radios.filter((r: any) => r.protocol !== 'adsb' && r.protocol !== 'ais') as r (r.id)}
          <label class="row pick"><input type="checkbox" checked={v.conf.radios.includes(r.id)} onchange={(e) => put({ radios: toggle(v.conf.radios, r.id, e.currentTarget.checked) })} /> {r.label || r.id}</label>
        {/each}
        <div class="row wrap">
          <div><label for="ph">Heard within</label><select id="ph" value={v.conf.hours} onchange={(e) => put({ hours: Number(e.currentTarget.value) })}>{#each [[1, '1 hour'], [6, '6 hours'], [24, '24 hours'], [72, '3 days'], [168, '7 days'], [720, '30 days']] as [h, t]}<option value={h}>{t}</option>{/each}</select></div>
          <div><label for="pp">Positions</label><select id="pp" value={v.conf.precision} onchange={(e) => put({ precision: Number(e.currentTarget.value) })}>{#each v.precisions as [p, t]}<option value={p}>{t === 'exact' ? 'Exact, as reported' : 'Rounded to ' + t}</option>{/each}</select></div>
        </div>
        <label class="row pick"><input type="checkbox" checked={v.conf.names} onchange={(e) => put({ names: e.currentTarget.checked })} /> Show node names (and who wrote a bulletin)</label>
        <label class="row pick"><input type="checkbox" checked={v.conf.map} onchange={(e) => put({ map: e.currentTarget.checked })} /> Draw the server's map behind the nodes</label>
      {/if}
      <span class="lbl">Bulletin boards</span>
      {#each v.boards as b (b)}
        <label class="row pick"><input type="checkbox" checked={v.conf.boards.includes(b)} onchange={(e) => put({ boards: toggle(v.conf.boards, b, e.currentTarget.checked) })} /> <span translate="no">{b}</span></label>
      {:else}<p class="soft small">No boards yet (the Bulletin board plugin makes them).</p>{/each}
    </div>
    <div class="card">
      <h3>Current</h3>
      <p class="small">{preview}</p>

    </div>
  {/if}
</div>

<style>
  .page { flex: 1; overflow-y: auto; padding: 1em; display: flex; flex-direction: column; gap: 0.8em; max-width: 46em; }
  .pick { color: var(--ink); margin: 0.25em 0; } .pick input { width: auto; } .wrap { flex-wrap: wrap; gap: 1em; } .lbl { display: block; margin-top: 0.7em; font-size: 0.9em; color: var(--soft, inherit); }
</style>
