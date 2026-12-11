// The Plan and print plugin's page part (interface version 2): its pane, "Route to" and "Route from here…" on a
// node's popup, and "Route to here" in the map's right-click menu.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import maplibreCss from 'maplibre-gl/dist/maplibre-gl.css?inline'
import Pane from './Pane.svelte'
import { nav } from './nav.svelte'
import { drawShown } from './shown.svelte'

let inst: any = null
export function register(meshfu: any) {
  drawShown(meshfu)                                             // saved routes chosen to be shown on the main map
  meshfu.on('granted', () => drawShown())                       // allowed (or withdrawn) in the Plugin manager
  const go = (to: { lon: number; lat: number; name: string }) => {
    nav.target = nav.from ? { ...to, from: nav.from } : to
    nav.from = null
    meshfu.map.uncontrol('from')
    meshfu.open({ pane: true })
  }
  meshfu.map.menu('to', 'Route to here', (at: any) => go({ lon: at.lon, lat: at.lat, name: at.name || 'Map point' }))
  meshfu.map.popup('to', { label: 'Route to', positioned: true }, (n: any) => { if (n.lat != null) go({ lon: n.lon, lat: n.lat, name: n.name }) })
  meshfu.map.popup('from', { label: 'Route from here…', title: 'Then pick "Route to" on another node', positioned: true }, (n: any) => {
    if (n.lat == null) return
    nav.from = { lon: n.lon, lat: n.lat, name: n.name }
    meshfu.map.control('from', { title: 'Route from ' + n.name, rows: [['Next', 'pick "Route to" on another node']] })
  })
}
export function mount(el: HTMLElement, meshfu: any) {
  if (!document.getElementById('mfp-plan-css')) {
    const st = document.createElement('style'); st.id = 'mfp-plan-css'; st.textContent = maplibreCss; document.head.append(st)
  }
  inst = svelteMount(Pane, { target: el, props: { meshfu } })
}
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
