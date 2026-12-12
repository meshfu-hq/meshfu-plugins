<script lang="ts">
  // The Games plugin's pane: tic-tac-toe, checkers and chess against another node. It reaches MeshFu only through
  // `meshfu`, the page interface (version 2).
  import { onMount, onDestroy } from 'svelte'
  import { sorter } from '../../lib/sorting.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  let { meshfu }: { meshfu: any } = $props()
  const TITLES: Record<string, string> = { tictactoe: 'Tic-tac-toe', checkers: 'Checkers', chess: 'Chess' }
  let offered = $state<string[]>([]), kind = $state<'tictactoe' | 'checkers' | 'chess'>('tictactoe'), tick = $state(0)
  const title = $derived(TITLES[kind])
  let allRadios = $state<any[]>([]), nodesBy = $state<Record<string, any[]>>({})
  const api = (path: string, method = 'GET', body?: any) => meshfu.api(path, method, body)
  const say = (t: string) => meshfu.say(t)
  async function attempt(fn: () => Promise<any>) { try { return await fn() } catch (e: any) { say(e?.message || String(e)); return null } }
  const nameOf = (radio: string, id: string) => { const n = (nodesBy[radio] || []).find((x: any) => x.node_id === id); return n?.nickname || n?.long_name || n?.short_name || id }
  const nodeName = nameOf
  async function nodesFor(radio: string) { if (radio && !nodesBy[radio]) nodesBy[radio] = await meshfu.get('nodes', { radio }).catch(() => []) }
  const off = meshfu.on('changed', () => { tick++ })          // taken away when the pane closes
  onDestroy(() => { if (typeof off === 'function') off() })
  onMount(async () => {
    offered = (await api('/api/games').catch(() => ({ kinds: [] }))).kinds
    if (offered.length) kind = offered[0] as any
    allRadios = await meshfu.get('radios').catch(() => [])
  })
  let games: any[] = $state([]), openId = $state(0), radio = $state(''), peer = $state(''), path: string[] = $state([]), promo = $state('q'), busy = $state(false)
  const can = meshfu.me().role !== 'viewer'
  const base = $derived('/api/games/' + kind)
  const PIECES: Record<string, string> = { K: '♔', Q: '♕', R: '♖', B: '♗', N: '♘', P: '♙', k: '♚', q: '♛', r: '♜', b: '♝', n: '♞', p: '♟' }
  const SIDE: Record<string, Record<string, string>> = { tictactoe: { X: 'X', O: 'O' }, checkers: { b: 'Dark', w: 'Light' }, chess: { w: 'White', b: 'Black' } }
  const STATUS: Record<string, string> = { invited_out: 'Waiting for an answer', invited_in: 'Invites you to play', playing: 'In play', over: 'Finished' }

  async function load() { const v = await api(base).catch(() => null); if (v) { games = v; if (!games.some((g) => g.id === openId)) openId = games.find((g) => g.status !== 'over')?.id || games[0]?.id || 0 } }
  $effect(() => { tick; kind; load() })
  $effect(() => { for (const x of games) nodesFor(x.radio_id) })
  $effect(() => { openId; path = [] })
  const g = $derived(games.find((x) => x.id === openId))
  const radios = $derived(allRadios.filter((r: any) => r.state === 'connected' && (r.capabilities || []).includes('direct')))
  $effect(() => { nodesFor(radio) })
  const nodes = $derived((nodesBy[radio] || []).filter((n: any) => n.node_id !== allRadios.find((r: any) => r.id === radio)?.me).sort((a: any, b: any) => nodeName(radio, a.node_id).localeCompare(nodeName(radio, b.node_id))))

  async function act(id: number, action: string, body: any = {}) {
    busy = true
    const out = await attempt(() => api(`${base}/${id}/${action}`, 'POST', body))
    busy = false; path = []
    if (out) { await load(); if (out.id) openId = out.id }
    return out
  }
  async function invite() {
    busy = true
    const out = await attempt(() => api(base, 'POST', { radio, peer }))
    busy = false
    if (out) { say('Invitation sent.'); peer = ''; await load(); openId = out.id }
  }

  // ---- the board: which way up, and what a square is called
  const flip = $derived(!!g && ((kind === 'chess' && g.side === 'b') || (kind === 'checkers' && g.side === 'b')))
  const size = $derived(kind === 'tictactoe' ? 3 : 8)
  const order = $derived(Array.from({ length: size }, (_, i) => (flip ? size - 1 - i : i)))
  function name(r: number, c: number): string {
    if (kind === 'tictactoe') return String(r * 3 + c)
    if (kind === 'chess') return 'abcdefgh'[c] + (8 - r)
    return (r + c) % 2 === 1 ? String(r * 4 + Math.floor(c / 2) + 1) : ''
  }
  const squaresOf = (m: string) => (kind === 'chess' ? [m.slice(0, 2), m.slice(2, 4)] : m.split(/[-x]/))
  const fits = $derived(g ? (g.legal as string[]).filter((m) => path.every((p, i) => squaresOf(m)[i] === p)) : [])
  const targets = $derived(new Set(path.length ? fits.map((m) => squaresOf(m)[path.length]) : (g?.legal || []).map((m: string) => squaresOf(m)[0])))
  const lastSquares = $derived(new Set(g?.last ? (kind === 'tictactoe' ? [g.last] : squaresOf(g.last)) : []))

  function click(sq: string) {
    if (!g || !g.my_turn || busy || !can || !sq) return
    if (kind === 'tictactoe') { if (g.legal.includes(sq)) act(g.id, 'move', { move: sq }); return }
    if (path.length && targets.has(sq)) {
      const next = [...path, sq]
      const left = (g.legal as string[]).filter((m) => next.every((p, i) => squaresOf(m)[i] === p))
      const done = left.filter((m) => squaresOf(m).length === next.length)
      if (done.length) {                       // chess: a pawn reaching the last row is the one case with several
        const move = done.length > 1 ? done.find((m) => m.endsWith(promo)) || done[0] : done[0]
        act(g.id, 'move', { move })
      } else path = next
      return
    }
    path = (g.legal as string[]).some((m) => squaresOf(m)[0] === sq) ? [sq] : []
  }
  const who = (x: any) => nodeName(x.radio_id, x.peer)
  const outcome = (x: any) => (x.result === 'draw' ? 'A draw.' : x.result ? (x.result === x.side ? 'You won.' : `${who(x)} won.`) : '')
  const statusText = (x: any) => (x.status === 'playing' ? (x.my_turn ? 'Your move' : 'Their move') : x.status === 'over' ? outcome(x) || STATUS.over : STATUS[x.status])
  // the games sort by anything they show, either way; first the ones not finished, each part newest first, as the server lists them
  const gameSort = sorter<any>('games-list', {
    who: { label: 'Opponent', get: (x) => nameOf(x.radio_id, x.peer) },
    status: { label: 'Status', get: (x) => statusText(x) },
    turn: { label: 'Your move', get: (x) => (x.status === 'playing' ? !!x.my_turn : null), kind: 'flag' },
    over: { label: 'Finished', get: (x) => x.status === 'over', kind: 'flag' },
    updated: { label: 'Updated', get: (x) => x.updated, kind: 'time' },
  }, 'over', 'asc')
</script>

<div class="games">
  <aside>
    <h2>Games</h2>
    {#if offered.length > 1}<div class="row kinds">{#each offered as k}<button class:primary={k === kind} onclick={() => (kind = k as any)}>{TITLES[k]}</button>{/each}</div>{/if}
    {#if !offered.length}<p class="soft">No games are offered on this server.</p>{/if}
    <h3>{title}</h3>
    {#if can}
      <div class="card">
        <h3>New game</h3>
        <select bind:value={radio} aria-label="Radio" onchange={() => (peer = '')}><option value="">Radio…</option>{#each radios as r (r.id)}<option value={r.id}>{r.label || r.id}</option>{/each}</select>
        <select bind:value={peer} aria-label="Node to play against" disabled={!radio} translate="no"><option value="">Node to play against…</option>{#each nodes as n (n.node_id)}<option value={n.node_id}>{nodeName(radio, n.node_id)}</option>{/each}</select>
        <button class="primary" disabled={!peer || busy} onclick={invite}>Send invitation</button>
        <p class="small soft">{kind === 'tictactoe' ? 'The other player can use MeshFu or the Mesh-Tac-Toe app. That app closes an invitation after one minute. Every move is one direct message.' : 'The other player needs MeshFu with this plugin enabled. Every move is one direct message.'}</p>
      </div>
    {/if}
    {#if games.length > 1}<div class="row"><span class="grow"></span><SortPick s={gameSort} /></div>{/if}
    {#each gameSort.sort(games) as x (x.id)}
      <button class="game" class:on={x.id === openId} onclick={() => (openId = x.id)}>
        <strong translate="no">{nameOf(x.radio_id, x.peer)}</strong>
        <span class="small soft"><span>{statusText(x)}</span> · <span>{meshfu.format.ago(x.updated)}</span></span>
      </button>
    {:else}<p class="soft">No games yet.</p>{/each}
  </aside>
  <section>
    {#if !g}<p class="soft">Send an invitation, or wait for one, to start a game.</p>
    {:else}
      <h3><button class="nl" translate="no" onclick={() => meshfu.open({ node: { radio: g.radio_id, id: g.peer } })}>{nameOf(g.radio_id, g.peer)}</button> <span class="small soft">· {allRadios.find((r: any) => r.id === g.radio_id)?.label || g.radio_id}{#if g.side} · <span>{`you play ${SIDE[kind][g.side]}`}</span>{/if}</span></h3>
      {#if g.status === 'invited_in'}
        <p>{`${who(g)} invites you to a game.`}</p>
        {#if can}<div class="row wrap">
          {#if kind === 'chess'}<button class="primary" disabled={busy} onclick={() => act(g.id, 'accept', { side: 'w' })}>Accept as White</button><button disabled={busy} onclick={() => act(g.id, 'accept', { side: 'b' })}>Accept as Black</button>
          {:else if kind === 'checkers'}<button class="primary" disabled={busy} onclick={() => act(g.id, 'accept', { side: 'b' })}>Accept as Dark (moves first)</button><button disabled={busy} onclick={() => act(g.id, 'accept', { side: 'w' })}>Accept as Light</button>
          {:else}<button class="primary" disabled={busy} onclick={() => act(g.id, 'accept')}>Accept</button>{/if}
          <button disabled={busy} onclick={() => act(g.id, 'decline')}>Decline</button></div>{/if}
      {:else if g.status === 'invited_out'}
        <p class="soft">Invitation sent. Waiting for an answer.</p>
        {#if can}<button onclick={() => act(g.id, 'leave')}>Withdraw</button>{/if}
      {:else}
        <p class="state" aria-live="polite">
          {#if g.status === 'over'}<strong>{outcome(g) || 'Finished.'}</strong>
          {:else if g.my_turn}<strong>Your move.</strong>{#if g.check} You are in check.{/if}
          {:else}<span>{`Waiting for ${who(g)}.`}</span>{#if g.check} <span>They are in check.</span>{/if}{/if}
          {#if g.note}<span class="soft"> {g.note}</span>{/if}
        </p>
        <div class="board {kind}" style="--n:{size}" role="grid" aria-label="Board">
          {#each order as r}
            {#each order as c}
              {@const sq = name(r, c)}
              {@const piece = g.grid?.[r]?.[c] || ''}
              <button class="sq" class:dark={kind !== 'tictactoe' && (r + c) % 2 === 1} class:from={path.includes(sq) && !!sq} class:to={!!sq && g.my_turn && targets.has(sq)} class:last={!!sq && lastSquares.has(sq)}
                disabled={!sq} aria-label={sq ? `Square ${sq}${piece ? ', ' + piece : ''}` : 'Not used'} onclick={() => click(sq)}>
                {#if kind === 'chess'}<span class="pc" class:white={piece >= 'A' && piece <= 'Z'}>{PIECES[piece.toLowerCase()] || ''}</span>
                {:else if kind === 'checkers'}{#if piece}<span class="man" class:light={piece.toLowerCase() === 'w'}>{piece === piece.toUpperCase() ? '♛' : ''}</span>{/if}
                {:else}<span class="mark">{piece}</span>{/if}
                {#if kind !== 'tictactoe' && sq}<span class="num">{sq}</span>{/if}
              </button>
            {/each}
          {/each}
        </div>
        {#if kind === 'chess' && g.my_turn}<label class="row small pick">A pawn reaching the last row becomes: <select bind:value={promo} style="width:auto"><option value="q">queen</option><option value="r">rook</option><option value="b">bishop</option><option value="n">knight</option></select></label>{/if}
        <p class="small soft"><span>{g.last ? `Move ${g.n} · last: ${g.last}.` : `Move ${g.n}.`}</span>{#if g.my_turn} <span>{kind === 'tictactoe' ? 'Click a free cell.' : 'Click a piece, then where it goes. A marked square can be chosen.'}</span>{/if}</p>
        {#if can}<div class="row wrap">
          {#if g.status === 'playing'}<button onclick={() => act(g.id, 'leave')}>Leave the game</button>
            {#if kind !== 'tictactoe'}<button onclick={() => act(g.id, 'sync')} title="When a move was lost and the two boards disagree, send yours for the other side to take over">Send my position</button>{/if}
          {:else}
            {#if kind === 'tictactoe' && g.side}<button class="primary" onclick={() => act(g.id, 'again')}>Play again</button>{/if}
            <button onclick={() => act(g.id, 'remove')}>Remove from the list</button>
          {/if}</div>{/if}
      {/if}
      {#if g.status === 'over' && g.note && !g.grid?.length}<p class="soft">{g.note}</p>{/if}
    {/if}
    {#if kind === 'tictactoe'}<p class="small soft credit">Plays with the Mesh-Tac-Toe app by SpecFive.com, whose published message format this follows. <a href="https://specfive.com/" target="_blank" rel="noreferrer">specfive.com</a></p>{/if}
  </section>
</div>

<style>
  .games { flex: 1; display: flex; gap: 1em; padding: 1em; min-height: 0; overflow: auto; flex-wrap: wrap; align-items: flex-start; }
  aside { width: 19em; display: flex; flex-direction: column; gap: 0.5em; }
  aside select, aside .card button { margin-top: 0.4em; }
  section { flex: 1; min-width: 18em; }
  .game { display: flex; flex-direction: column; align-items: flex-start; text-align: left; gap: 0.1em; }
  .game.on { border-color: var(--accent); }
  .wrap { flex-wrap: wrap; }
  .state { margin: 0.4em 0; }
  .board { display: grid; grid-template-columns: repeat(var(--n), 1fr); grid-template-rows: repeat(var(--n), 1fr); width: min(30em, 100%); aspect-ratio: 1; border: 2px solid var(--line); margin: 0.6em 0; }
  .board.tictactoe { width: min(18em, 100%); gap: 4px; border: 0; background: var(--line); }
  .sq { position: relative; overflow: hidden; border: 0; border-radius: 0; padding: 0; background: #e9dcc3; display: flex; align-items: center; justify-content: center; min-width: 0; color: #111; }
  .tictactoe .sq { background: var(--panel); color: var(--ink); }
  .sq.dark { background: #a57b54; }
  .sq:disabled { opacity: 1; cursor: default; }
  .sq.last { box-shadow: inset 0 0 0 3px #e0b020; }
  .sq.to { box-shadow: inset 0 0 0 3px #2e9d4f; cursor: pointer; }
  .sq.from { box-shadow: inset 0 0 0 4px #1f6fd0; }
  .pc { font-size: clamp(1.4em, 4.6vw, 2.6em); line-height: 1; color: #111; }
  .pc.white { color: #fff; text-shadow: 0 0 2px #000, 0 0 2px #000, 0 0 1px #000; }
  .man { width: 72%; aspect-ratio: 1; border-radius: 50%; background: #1b1b1b; border: 2px solid #000; display: flex; align-items: center; justify-content: center; color: #e0b020; font-size: 1.2em; }
  .man.light { background: #f3ead8; border-color: #8a7a5c; color: #a06a00; }
  .mark { font-size: 3em; font-weight: 700; }
  .num { position: absolute; left: 2px; top: 1px; font-size: 0.6em; opacity: 0.6; color: #111; }
  .pick { color: var(--ink); } .credit { margin-top: 1.5em; }
  .nl { border: 0; background: none; padding: 0; color: var(--accent); font: inherit; cursor: pointer; } .kinds { gap: 0.4em; }
</style>
