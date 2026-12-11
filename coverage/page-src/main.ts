// The Coverage estimate plugin's page part (interface version 2): two heat modes on the main map (signal, and hops),
// Coverage and Hops from here buttons in nodes' popups, and its pane.
import { mount as svelteMount, unmount as svelteUnmount } from 'svelte'
import Pane from './Pane.svelte'

let inst: any = null
let only = '', origin = ''                       // one node's own cloud; hops counted from a node ('' = the home base)
const ABOUT = 'An estimate from terrain and typical hardware figures, for up to 30 nodes nearest the middle of the view. Trees, buildings and antenna placement are not known. Options are under Plugin manager, Coverage estimate.'

function note(est: any, mode: string) {
  if (!est.nodes) return 'No nodes with a position in or near this view.'
  // whole sentences, one per fact, so each can be translated (" · " keeps them apart)
  const from = origin ? origin.split('|').slice(1).join('|') : ''
  const reach = Object.keys(est.hops || {}).length
  return [
    est.nodes === 1 ? '1 node included.' : `${est.nodes} nodes included.`,
    est.unknown_hw ? (est.unknown_hw === 1 ? '1 of them has unknown hardware: 22 dBm and 2 dBi assumed.' : `${est.unknown_hw} of them have unknown hardware: 22 dBm and 2 dBi assumed.`) : '',
    est.no_terrain ? (est.no_terrain === 1 ? '1 of them has no elevation data: flat land assumed.' : `${est.no_terrain} of them have no elevation data: flat land assumed.`) : '',
    mode === 'hops' ? (from ? `Counted from ${from}.` : 'Counted from the home base.') : '',
    mode === 'hops' ? (reach === 1 ? '1 node reachable.' : `${reach} nodes reachable.`) : '',
  ].filter(Boolean).join(' · ')
}

export function register(meshfu: any) {
  const area = async (mode: string, v: any) => {
    const q = new URLSearchParams({ w: v.w.toFixed(4), s: v.s.toFixed(4), e: v.e.toFixed(4), n: v.n.toFixed(4), mode })
    if (mode === 'signal' && only) q.set('only', only)
    if (mode === 'hops' && origin) q.set('origin', origin)
    const est = await meshfu.api('/api/coverage/area?' + q)
    if (est.busy) return { busy: true }
    return { image: est.image, corners: est.corners, legend: est.legend || [], note: (only && mode === 'signal' ? 'One node only. ' : '') + note(est, mode),
             buttons: mode === 'signal' && only ? [{ id: 'all', label: 'Show all nodes' }] : mode === 'hops' && origin ? [{ id: 'home', label: 'Count from the home base' }] : [] }
  }
  meshfu.map.heat('reach', 'Estimated coverage (signal)', (v: any) => area('signal', v), { follow: true, about: ABOUT, press: (id: string) => { if (id === 'all') { only = ''; meshfu.map.refreshHeat('reach') } } })
  meshfu.map.heat('hops', 'Estimated coverage by hops', (v: any) => area('hops', v), { follow: true, about: ABOUT, press: (id: string) => { if (id === 'home') { origin = ''; meshfu.map.refreshHeat('hops') } } })
  const where = { positioned: true, rolesNot: ['aircraft', 'ship'] }
  meshfu.map.popup('coverage', { label: 'Coverage', title: "Estimate where this node's signal reaches", ...where }, (n: any) => {
    const k = n.radio + '|' + n.id
    only = only === k ? '' : k
    meshfu.map.showHeat('reach'); meshfu.map.refreshHeat('reach'); meshfu.map.openLayers()
  })
  meshfu.map.popup('hops', { label: 'Hops from here', title: 'Estimate how many hops each place is from this node', ...where }, (n: any) => {
    only = ''; origin = n.radio + '|' + n.id
    meshfu.map.showHeat('hops'); meshfu.map.refreshHeat('hops'); meshfu.map.openLayers()
  })
}
export function mount(el: HTMLElement, meshfu: any) { inst = svelteMount(Pane, { target: el, props: { meshfu } }) }
export function unmount() { if (inst) { svelteUnmount(inst); inst = null } }
