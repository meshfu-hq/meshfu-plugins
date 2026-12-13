// The TAK record and replay plugin's page part (interface version 2): its pane, and, while a replay is shown on
// MeshFu's main map, the replay's own map layer with its controls in the map's side panel.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'
import Controls from './Controls.svelte'
import { use, ready, granted } from './replay.svelte'

let inst: any = null
function start(meshfu: any) {
  if (ready()) return
  use(meshfu, {
    panel: (on: boolean) => {
      if (!on) { meshfu.map.unpanel('replay'); return }
      meshfu.map.panel('replay', (el: HTMLElement) => {
        const box = svelteMount(Controls, { target: el, props: { meshfu, compact: true } })
        return () => { svelteUnmount(box) }
      })
    },
  })
  meshfu.on?.('granted', () => granted())                          // allowed (or withdrawn) in the Plugin manager
}
export function register(meshfu: any) { start(meshfu) }
export function mount(el: HTMLElement, meshfu: any) { start(meshfu); inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
