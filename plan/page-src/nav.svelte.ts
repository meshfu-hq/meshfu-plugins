// What the map hands to Plan and print: a destination ("Route to here", "Route to" on a node), and a start chosen
// with "Route from here…" that waits for the second node.
export const nav = $state<{ target: null | { lon: number; lat: number; name: string; from?: { lon: number; lat: number; name: string } }; from: null | { lon: number; lat: number; name: string } }>({ target: null, from: null })
