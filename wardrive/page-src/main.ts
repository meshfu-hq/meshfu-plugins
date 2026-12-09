// The Wardrive plugin's page part (interface version 2): a coverage heat map on the main map, and its pane.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'

let inst: any = null
export function register(meshfu: any) {
  // every logged point, weighted by signal: a strong packet counts fully, one at the edge of reception only a little
  meshfu.map.heat('coverage', 'Measured coverage (wardrive)', async () => {
    const fc = await meshfu.api('/api/wardrive/points')
    fc.features = fc.features.map((f: any) => ({ ...f, properties: { w: f.properties.snr == null ? 0.5 : Math.max(0.1, Math.min(1, (f.properties.snr + 20) / 30)) } }))
    return fc
  })
}
export function mount(el: HTMLElement, meshfu: any) { inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
