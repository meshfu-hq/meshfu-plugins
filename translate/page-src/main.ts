// The Translation plugin's page part (interface version 2): a translation under each received message, a picker beside
// the message box that translates what was written, and its pane.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'

let inst: any = null
const target = (meshfu: any) => { const o = meshfu.options(); return o.to === 'page' || !o.to ? (meshfu.prefs().lang || 'en').slice(0, 2) : o.to }

export async function register(meshfu: any) {
  let st: any = null
  try { st = await meshfu.api('/api/translate') } catch { return }
  if (!st?.engine || !st.pairs?.length) return                 // nothing installed: no notes, no picker
  if (meshfu.options().auto) {
    meshfu.chat.annotate(async (m: any) => {
      if ((m.text || '').length < 6) return null
      const r = await meshfu.api('/api/translate', 'POST', { text: m.text, to: target(meshfu) })
      return r?.text ? { text: r.text + '  (' + (r.from_name || r.from) + ')', title: 'Translated from ' + (r.from_name || r.from) + ' on this server. The original is above.' } : null
    }, '🌐')
  }
  if ((st.languages || []).length > 1) {
    meshfu.chat.tool('translate', { label: 'Translate what you wrote', icon: '🌐', choices: st.languages.map((l: string) => [l, 'Translate into ' + (st.names[l] || l)]) },
      async (draft: string, to: string) => {
        const from = target(meshfu)
        const r = await meshfu.api('/api/translate', 'POST', { text: draft, to, from: from !== to ? from : undefined })
        if (!r?.text) { meshfu.say('Nothing to translate: it already seems to be in that language.'); return null }
        return r.text
      })
  }
}
export function mount(el: HTMLElement, meshfu: any) { inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
