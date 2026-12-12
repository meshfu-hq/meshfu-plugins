// The Safety plugin's page part (interface version 2): its pane, and a strip above the views for each signed-in
// person: an urgent notice not seen yet, their own check-in, and a sweep asking them "Are you OK?".
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'
import { here, noticeWords, sendsPosition, tools } from './util'

let inst: any = null
export function mount(el: HTMLElement, meshfu: any) { inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }

export function register(meshfu: any) {
  const { api, say } = tools(meshfu)
  let shown = new Set<string>(), wait: any = null, stop = false

  async function status(state: string, drill = false) {
    const pos = sendsPosition() ? await here(5000) : null
    try {
      await api('/api/safety/status', 'POST', { state, drill, ...(pos || {}) })
      say(state === 'ok' ? 'Sent: OK.' : state === 'help' ? 'Sent: you need help.' : 'Sent: please pick me up.')
    } catch (e: any) { say(e?.message || String(e)) }
    refresh()
  }

  async function refresh() {
    if (stop) return
    let b: any
    try { b = await api('/api/safety/bar') } catch { return }
    const now = new Set<string>()
    for (const n of b.notices || []) {
      const id = 'n' + n.id
      now.add(id)
      meshfu.bar.show(id, { text: (n.drill ? 'Drill. ' : '') + noticeWords(n) + (n.note ? ' ' + n.note : ''), tone: n.kind === 'pickup' || n.kind === 'fence' ? 'warn' : 'bad', buttons: [{ id: 'open', label: 'Open' }, { id: 'seen', label: 'Seen' }] },
        async (x: string) => {
          if (x === 'open') meshfu.open({ pane: true })
          try { await api('/api/safety/notices/seen', 'POST', { ids: [n.id] }) } catch {}
          meshfu.bar.hide(id); refresh()
        })
    }
    if (b.timer) {
      now.add('timer')
      const late = b.timer.state === 'missed'
      meshfu.bar.show('timer', { text: late ? 'Your check-in is overdue: the people you chose have been told.' : `Check in by ${meshfu.format.time(b.timer.due)}.`, tone: late ? 'bad' : 'info',
        buttons: [{ id: 'in', label: 'Check in now' }, { id: 'open', label: 'Open' }] },
        async (x: string) => {
          if (x === 'open' || b.ask_code) return meshfu.open({ pane: true })
          const pos = sendsPosition() ? await here(5000) : null
          try { await api(`/api/safety/timers/${b.timer.id}/checkin`, 'POST', pos || {}); say('Checked in.') } catch (e: any) { say(e?.message || String(e)) }
          refresh()
        })
    }
    for (const a of b.asks || []) {
      const id = 's' + a.id
      now.add(id)
      meshfu.bar.show(id, { text: a.drill ? 'Drill: are you OK?' : 'Are you OK?', tone: 'warn', buttons: [{ id: 'ok', label: "I'm OK" }, { id: 'help', label: 'I need help' }, { id: 'pickup', label: 'Pick me up' }] },
        (x: string) => { if (b.ask_code) meshfu.open({ pane: true }); else status(x, a.drill) })
    }
    for (const id of shown) if (!now.has(id)) meshfu.bar.hide(id)
    shown = now
  }

  refresh()
  meshfu.on('changed', () => { clearTimeout(wait); wait = setTimeout(refresh, 500) })
  const every = setInterval(refresh, 60000)
  return () => { stop = true; clearInterval(every); for (const id of shown) meshfu.bar.hide(id) }
}
