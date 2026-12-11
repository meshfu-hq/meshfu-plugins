# Places builder

Makes the place files the Places plugin (plugin id `structures`) reads: one gzip JSON file for each US state or
Canadian province, with each place's kind, name, position and, where the source has them, phone number, address,
website and id. The plugin matches the same place across sources when it shows them, so this builder keeps every
source's rows as they are, each with its own licence.

## Running it

pyosmium (OpenStreetMap `.osm.pbf`), DuckDB (Overture's GeoParquet), pyshp (the NCES private-school shapefile) and
openpyxl (the EIA-860 spreadsheets) are installed only in the builder's own environment, never in MeshFu:

    python3 -m venv venv
    venv/bin/pip install -r requirements.txt
    venv/bin/python build_places.py --area US-VT --fetch work/ --overture --gauges --out out/
    venv/bin/python build_places.py --area CA-NB --fetch work/ --overture --gauges --out out/

`--fetch work/` downloads into `work/` what is not there yet: the Geofabrik extract, and for a US state the HRSA list,
the NCES school files, the state's GNIS names, the IMLS library survey, the National Inventory of Dams (the national
CSV, about 70 MB) and EIA-860; for a province, Statistics Canada's three databases. Files at hand can be named instead
(`--osm`, `--hrsa`, `--nces DIR`, `--gnis`, `--imls`, `--nid`, `--eia860`, `--odhf`, `--odef`, `--odcaf`). `--state VT` is the same
as `--area US-VT`. The result is `out/places-US-VT.json.gz`, and `out/index.json` lists every file built into that
folder (the plugin reads that index from the MeshFu project's releases).

- `--overture` adds Overture's places at confidence 0.90 or more (not permanently closed), inside Overture's own outline
  of the area, read from Overture's public GeoParquet by bounding box (the newest release, or `--overture-release`).
  The threshold was chosen from the data: from 0.90 up, half or more of Overture's emergency, health, food and fuel
  places in Vermont were confirmed by an OpenStreetMap or HRSA place of the same kind within 200 m; below 0.65 under a
  third were. Places shows them only when an administrator ticks "Use Overture's places".
- `--gauges` adds the stream gauges: USGS gauges that reported a gauge height or flow in the last 60 days
  (api.waterdata.usgs.gov), NOAA's NWS forecast gauges (api.water.noaa.gov; one at a USGS gauge is the same gauge, with
  both ids), or the Water Survey of Canada's real-time stations (api.weather.gc.ca). Their readings are fetched by
  MeshFu itself, when online and allowed.
- `--afdc FILE.csv` adds NREL's public alternative fuel and EV charging stations from the bulk CSV downloaded at
  afdc.energy.gov/data_download (it asks for a name and email); `--afdc-key KEY` (or `NREL_API_KEY`) asks NREL's API
  instead. `DEMO_KEY` works for a few areas a day.
- Archived HIFLD files (CSV or GeoJSON, downloaded by hand) are added with `--hifld-police`, `--hifld-hospitals` and
  `--hifld-urgent-care`, and labelled with `--hifld-date`.
- `--fema` adds FEMA's shelter locations for the state (places that can be opened as shelters: schools, churches, halls),
  asked from FEMA's public ESF#6 Shelter System service, with capacity, wheelchair access, pets, generator and
  floodplain where FEMA lists them, and the organization's main number. The contact people's names, emails and phones
  are never asked for, nor any status: the files say where shelters can be, never whether one is open, and every
  shelter carries "Unknown status, may not be open." In Places an administrator can get the latest list of locations
  from FEMA ("Get the latest shelter list from FEMA", only when allowed to reach gis.fema.gov and never by itself).
- Libraries (IMLS), dams (National Inventory of Dams: each dam's hazard potential, which is what a failure would cost
  and not the dam's condition, with height, river, purpose and condition where given) and power plants (EIA-860: plants
  with operating generators, their total nameplate capacity and main fuel) come with `--fetch`, or `--imls`, `--nid`
  and `--eia860` with files at hand.
- `--padus` also makes the state's public lands file, `out/padus-US-VT.pmtiles`: PAD-US 4.1 fee lands (forests, parks,
  refuges, conservation land) with their name, manager, designation, public access and acres, asked from USGS's own
  PAD-US feature service (the per-state downloads on ScienceBase now ask for a sign-in). It needs tippecanoe;
  `--tippecanoe` gives the command, which can be a Docker one (the output folder must then be mounted at the same path):

      venv/bin/python build_places.py --area US-VT --padus --out /abs/out \
          --tippecanoe "docker run --rm -u 1000:1000 -v /abs/out:/abs/out IMAGE tippecanoe"

  The tiles are made without clipping (zooms 5 to 12), so Places draws each area whole; Vermont's is about 4 MB.
  `index.json` lists it under `"lands"` (place files are under `"files"`: Places 1.1.1 reads only those).
- Large extracts: `PLACES_OSM_INDEX=sparse_file_array,/disk/nodes.idx` keeps OpenStreetMap's node locations
  on disk instead of in memory.

## Sources and licences

| Source | What | Licence |
|---|---|---|
| OpenStreetMap, Geofabrik extract | police, fire, ambulance, hospitals, clinics, pharmacies, shelters, schools, groceries, fuel, drinking water, defibrillators, fire hydrants and fire-fighting water, sirens, emergency phones, lifeguards, libraries, community centres, food banks, museums, EV charging, named peaks, passes, falls and springs, and more | ODbL 1.0, © OpenStreetMap contributors |
| HRSA health center sites (US) | clinics with phone numbers | Public domain (U.S. Government work) |
| Overture Maps Places (`--overture`) | businesses and services with phone numbers | CDLA-Permissive-2.0, Apache-2.0 or CC0-1.0, by each place's sources; no OpenStreetMap data |
| Statistics Canada: healthcare (ODHF v1.1), educational (ODEF v2.1), cultural and art facilities (ODCAF v1.0) | hospitals, clinics, care homes, schools, colleges, libraries, museums | Open Government Licence - Canada |
| NCES EDGE school locations (US) | public (2024-25), private (2023-24), post-secondary (2025-26) | Public domain (U.S. Government work) |
| USGS GNIS (US) | summits, gaps, falls, springs, cliffs, pillars, arches, ridges, rapids, crossings, glaciers | Public domain (USGS) |
| NREL Alternative Fuels Data Center | public EV charging, propane and other fuel stations, US and Canada | Free to use for any purpose under AFDC's terms; no endorsement implied |
| USGS and NOAA gauges (US) | stream and lake gauges | Public domain (U.S. Government work) |
| Water Survey of Canada | real-time hydrometric stations | Environment and Climate Change Canada Data Servers End-use Licence; "Data Source: Environment and Climate Change Canada" |
| HIFLD (archived copies, optional) | local law enforcement, hospitals, urgent care | Public domain (U.S. Government work) |
| IMLS Public Libraries Survey (US) | central and branch libraries with phone numbers | Public domain (U.S. Government work) |
| FEMA shelter locations (US, `--fema`) | places that can be opened as shelters (where they are, never whether one is open) | Public domain (U.S. Government work) |
| National Inventory of Dams (US) | dams with their hazard potential | Public domain (U.S. Government work) |
| EIA-860 (US) | power plants with capacity and main fuel | Public domain (EIA) |
| PAD-US 4.1 (US, `--padus`) | public lands outlines (a separate .pmtiles file) | Public domain (USGS) |

A file is a collection of independent databases: each source's rows stay as that source gave them, under its own
licence, and nothing is merged here. The OpenStreetMap rows are under the ODbL 1.0 (credit "© OpenStreetMap
contributors"); Overture's places hold no OpenStreetMap data, so they keep Overture's licences. Places matches the same
place across sources only when it shows them, and each value in a popup names its source. Every file names its sources,
their dates and licences (`sources`), and an overall note (`licence`, `attribution`); the plugin shows them on its page
and in its map layers' attribution.

## The file

    {"format": "meshfu-places", "version": 1, "area": "Vermont", "code": "US-VT", "built": "YYYY-MM-DD",
     "licence": "...", "attribution": "...",
     "sources": {"osm": {"name", "as_of", "licence", "credit", "url"}, ...},
     "fields": ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note", "ref"],
     "places": [["police", "...", 44.0, -72.0, "802-555-0100", "...", "", "osm", "YYYY-MM-DD", null, "", ""], ...]}

`kind` is one of the kinds in `structures/server/kinds.py`; `er` is true or false for a hospital when the source says
whether it has an emergency department; `ref` holds ids, such as a gauge's (`usgs:USGS-01135500 nws:ARLV1`,
`wsc:01AD003`). Older Places versions read the file too (they show the newer kinds as other places). The plugin also
reads a CSV with the same column names.

## Rebuilding every day

The place files are built by hand today. A daily rebuild, so that FEMA's shelter locations and the other lists stay
current, would need: a machine or a scheduled job (for example GitHub Actions on a schedule) with this builder's
environment and tippecanoe; a loop over the states and provinces with `--fetch` into a work folder kept between runs
(the national files are downloaded again only when removed); and a step that uploads the new files and `index.json` to
the project's `places-data` release. The FEMA and National Inventory of Dams rows are U.S. Government works in the
public domain.
