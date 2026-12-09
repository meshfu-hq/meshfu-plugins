<script lang="ts">
  // The Weather plugin's box in the map's side panel: the weather at the center of the map, the warnings in force,
  // and the next 24 hours at a spot chosen with a right-click (hook.hourly is called by the map menu item).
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
  const hourOf = (iso: string) => { const h = Number(iso.slice(11, 13)), m = iso.slice(14, 16); return meshfu.prefs().hour12 ? `${h % 12 || 12}${m === '00' ? '' : ':' + m} ${h < 12 ? 'AM' : 'PM'}` : `${iso.slice(11, 13)}${m}h` }
</script>

<div class="row">
  <button class="mini" onclick={here} title="Weather now and ahead at the center of the map">🌡 Weather here</button>
  {#if warnings}<button class="mini bad" onclick={() => meshfu.open({ pane: true })}>⚠ {warnings} warning{warnings > 1 ? 's' : ''}</button>{/if}
</div>
{#if spot?.loading}<div class="soft">Loading…</div>
{:else if spot?.current}
  <div class="wx">
    <div class="row"><strong class="grow">{F.temp(spot.current.temperature_2m)}</strong><button class="mini" onclick={() => (spot = null)} aria-label="Close">×</button></div>
    <div>Feels like {F.temp(spot.current.apparent_temperature)} · humidity {spot.current.relative_humidity_2m}%</div>
    <div>Wind {F.wind(spot.current.wind_speed_10m)} from {Math.round(spot.current.wind_direction_10m)}°, gusts {F.wind(spot.current.wind_gusts_10m)}</div>
    <div>Precipitation {F.precip(spot.current.precipitation)}</div>
    {#each spot.daily?.time || [] as day, i}<div class="soft">{day}: {F.temp(spot.daily.temperature_2m_min[i])} to {F.temp(spot.daily.temperature_2m_max[i])}, {F.precip(spot.daily.precipitation_sum[i])}, wind to {F.wind(spot.daily.wind_speed_10m_max[i])}</div>{/each}
    <div class="soft">Near {spot.lat}, {spot.lon} · {spot.source}</div>
  </div>
{/if}
{#if hours}
  <div class="wx" role="region" aria-label="Hourly forecast">
    <div class="row"><strong class="grow">Next 24 hours{hours.name ? ' · ' : ''}<span translate="no">{hours.name || ''}</span></strong><button class="mini" onclick={() => (hours = null)} aria-label="Close">×</button></div>
    {#if hours.loading}<p class="soft">Loading…</p>
    {:else}
      <div class="soft">Near {hours.lat}, {hours.lon} · {hours.source} · times in {hours.zone || 'local time there'}</div>
      <div class="hscroll"><table>
        <thead><tr><th>Time</th><th>Sky</th><th>Temp</th><th>Rain</th><th>Wind</th></tr></thead>
        <tbody>{#each hours.hours as h, i}
          <tr class:newday={i > 0 && h.time.slice(11, 13) === '00'} title={`Feels ${F.temp(h.feels_c)}, precipitation ${F.precip(h.precip_mm)}, gusts ${F.wind(h.gust_ms)}, humidity ${h.humidity == null ? '–' : Math.round(h.humidity) + '%'}`}>
            <td>{hourOf(h.time)}</td><td>{h.sky}</td><td><strong>{F.temp(h.temp_c)}</strong></td><td>{h.chance == null ? '–' : Math.round(h.chance) + '%'}</td>
            <td>{F.wind(h.wind_ms)}{h.from == null ? '' : ' ' + POINTS[Math.round(h.from / 45) % 8]}</td></tr>
        {/each}</tbody></table></div>
    {/if}
  </div>
{/if}

<style>
  .wx { margin-top: 0.4em; display: flex; flex-direction: column; gap: 0.15em; } .hscroll { overflow-x: auto; max-height: 22em; overflow-y: auto; }
  table { border-collapse: collapse; font-size: 0.9em; } td, th { padding: 0.1em 0.4em; text-align: left; white-space: nowrap; } tr.newday td { border-top: 1px solid var(--line); }
</style>
