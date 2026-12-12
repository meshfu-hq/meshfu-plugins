<script lang="ts">
  // The Weather plugin's box in the map's side panel: the weather at the center of the map, the warnings in force,
  // the next 24 hours at a spot chosen with a right-click (hook.hourly is called by the map menu item), and a loop of
  // the past hours of an added weather map (Loop.svelte).
  import { sorter } from '../../lib/sorting.svelte'
  import SortTh from '../../lib/SortTh.svelte'
  import SortPick from '../../lib/SortPick.svelte'
  import Loop from './Loop.svelte'
  let { meshfu, view, hook }: { meshfu: any; view: any; hook: any } = $props()
  const F = meshfu.format
  let spot = $state<any>(null), hours = $state<any>(null), warnings = $state(0)
  meshfu.api('/api/weather').then((w: any) => (warnings = w?.alerts?.length || 0)).catch(() => {})
  async function here() {
    const c = view.center()
    if (!c) return
    spot = { loading: true }
    spot = await meshfu.api(`/api/weather/point?lat=${c.lat.toFixed(2)}&lon=${c.lon.toFixed(2)}`).catch((e: any) => { meshfu.say(e?.message || String(e)); return null })
  }
  hook.hourly = async (at: { lat: number; lon: number; name: string }) => {
    hours = { loading: true, name: at.name }
    const got = await meshfu.api(`/api/weather/hourly?lat=${at.lat.toFixed(4)}&lon=${at.lon.toFixed(4)}`).catch((e: any) => { meshfu.say(e?.message || String(e)); return null })
    hours = got ? { ...got, name: at.name } : null
  }
  const POINTS = ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']
  // the days and the hours sort by anything they show, either way; their own order is time going forward
  const days = $derived((spot?.daily?.time || []).map((day: string, i: number) => ({ i, day, min: spot.daily.temperature_2m_min[i], max: spot.daily.temperature_2m_max[i],
    precip: spot.daily.precipitation_sum[i], wind: spot.daily.wind_speed_10m_max[i] })))
  const daySort = sorter<any>('weather-daily', {
    day: { label: 'Day', get: (d) => d.i, kind: 'order' },
    min: { label: 'Low', get: (d) => d.min, kind: 'number' },
    max: { label: 'High', get: (d) => d.max, kind: 'number' },
    precip: { label: 'Precipitation', get: (d) => d.precip, kind: 'number' },
    wind: { label: 'Wind', get: (d) => d.wind, kind: 'number' },
  }, 'day')
  const hourSort = sorter<any>('weather-hourly', {
    time: { label: 'Time', get: (h) => Date.parse(h.time), kind: 'order' },
    sky: { label: 'Sky', get: (h) => h.sky },
    temp: { label: 'Temp', get: (h) => h.temp_c, kind: 'number' },
    rain: { label: 'Rain', get: (h) => h.chance, kind: 'number' },
    wind: { label: 'Wind', get: (h) => h.wind_ms, kind: 'number' },
  }, 'time')
  const hourOf = (iso: string) => { const h = Number(iso.slice(11, 13)), m = iso.slice(14, 16); return meshfu.prefs().hour12 ? `${h % 12 || 12}${m === '00' ? '' : ':' + m} ${h < 12 ? 'AM' : 'PM'}` : `${iso.slice(11, 13)}${m}h` }
</script>

<div class="row">
  <button class="mini" onclick={here} title="Weather now and ahead at the center of the map">🌡 Weather here</button>
  {#if warnings}<button class="mini bad" onclick={() => meshfu.open({ pane: true })}>{warnings > 1 ? `⚠ ${warnings} warnings` : '⚠ 1 warning'}</button>{/if}
</div>
<Loop {meshfu} {view} />
{#if spot?.loading}<div class="soft">Loading…</div>
{:else if spot?.current}
  <div class="wx">
    <div class="row"><strong class="grow">{F.temp(spot.current.temperature_2m)}</strong><button class="mini" onclick={() => (spot = null)} aria-label="Close">×</button></div>
    <div><span>Feels like:</span> {F.temp(spot.current.apparent_temperature)} · <span>Humidity:</span> {spot.current.relative_humidity_2m}%</div>
    <div><span>Wind:</span> {F.wind(spot.current.wind_speed_10m)} · <span>From:</span> {Math.round(spot.current.wind_direction_10m)}° · <span>Gusts:</span> {F.wind(spot.current.wind_gusts_10m)}</div>
    <div><span>Precipitation:</span> {F.precip(spot.current.precipitation)}</div>
    {#if days.length > 1}<div class="row"><span class="grow"></span><SortPick s={daySort} /></div>{/if}
    {#each daySort.sort(days) as d (d.i)}<div class="soft">{d.day} · <span>Low:</span> {F.temp(d.min)} · <span>High:</span> {F.temp(d.max)} · <span>Precipitation:</span> {F.precip(d.precip)} · <span>Wind up to:</span> {F.wind(d.wind)}</div>{/each}
    <div class="soft">Near {spot.lat}, {spot.lon} · {spot.source}</div>
  </div>
{/if}
{#if hours}
  <div class="wx" role="region" aria-label="Hourly forecast">
    <div class="row"><strong class="grow"><span>Next 24 hours</span>{#if hours.name} · <span translate="no">{hours.name}</span>{/if}</strong><button class="mini" onclick={() => (hours = null)} aria-label="Close">×</button></div>
    {#if hours.loading}<p class="soft">Loading…</p>
    {:else}
      <div class="soft">Near {hours.lat}, {hours.lon} · {hours.source} · times in {hours.zone || 'local time there'}</div>
      <div class="hscroll"><table>
        <thead><tr><SortTh s={hourSort} key="time" /><SortTh s={hourSort} key="sky" /><SortTh s={hourSort} key="temp" /><SortTh s={hourSort} key="rain" /><SortTh s={hourSort} key="wind" /></tr></thead>
        <tbody>{#each hourSort.sort(hours.hours) as h, i}
          <tr class:newday={hourSort.natural() && i > 0 && h.time.slice(11, 13) === '00'} title={`Feels ${F.temp(h.feels_c)}, precipitation ${F.precip(h.precip_mm)}, gusts ${F.wind(h.gust_ms)}, humidity ${h.humidity == null ? '–' : Math.round(h.humidity) + '%'}`}>
            <td>{hourOf(h.time)}</td><td>{h.sky}</td><td><strong>{F.temp(h.temp_c)}</strong></td><td>{h.chance == null ? '–' : Math.round(h.chance) + '%'}</td>
            <td>{F.wind(h.wind_ms)}{h.from == null ? '' : ' ' + POINTS[Math.round(h.from / 45) % 8]}</td></tr>
        {/each}</tbody></table></div>
    {/if}
  </div>
{/if}

<style>
  .wx { margin-top: 0.4em; display: flex; flex-direction: column; gap: 0.15em; } .hscroll { overflow-x: auto; max-height: 22em; overflow-y: auto; }
  table { border-collapse: collapse; font-size: 0.9em; } td, table :global(th) { padding: 0.1em 0.4em; text-align: left; white-space: nowrap; } tr.newday td { border-top: 1px solid var(--line); }
</style>
