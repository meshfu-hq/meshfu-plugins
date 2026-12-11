# Places builder

Makes the place files the Places plugin (plugin id `structures`) reads: one gzip JSON file for each US state, with each
place's kind, name, position and, where the source has them, phone number, address and website. The plugin matches
the same place across sources when it shows them, so this builder keeps every source's rows as they are.

## Running it

pyosmium (for OpenStreetMap `.osm.pbf` files) is installed only in the builder's own environment, never in MeshFu:

    python3 -m venv venv
    venv/bin/pip install -r requirements.txt
    venv/bin/python build_places.py --state VT --fetch work/ --out out/

`--fetch work/` downloads the HRSA list and the state's Geofabrik extract into `work/` when they are not there yet.
Files already at hand can be named instead: `--hrsa FILE.csv --osm FILE.osm.pbf`. The result is
`out/places-US-VT.json.gz`, and `out/index.json` lists every file built into that folder (the plugin reads that index
from the MeshFu project's releases).

Archived HIFLD files (CSV or GeoJSON, downloaded by hand) are added with `--hifld-police`, `--hifld-hospitals` and
`--hifld-urgent-care`, and labelled with `--hifld-date` (the date the archive gives for the data).

## Sources and licences

| Source | What | Licence |
|---|---|---|
| HRSA, Health Center Service Delivery and Look-Alike Sites (data.hrsa.gov) | health center sites with phone numbers and positions (mobile vans left out) | Public domain (U.S. Government work) |
| OpenStreetMap, Geofabrik state extract | police, fire, ambulance, hospitals, clinics, doctors, pharmacies, shelters, schools, groceries, fuel, drinking water, town offices, post offices, campgrounds, trailheads and more | ODbL 1.0, © OpenStreetMap contributors |
| HIFLD (archived copies, optional) | local law enforcement, hospitals, urgent care | Public domain (U.S. Government work) |

A place file holding OpenStreetMap data is a database made from OpenStreetMap, so it is offered under the ODbL 1.0
as a whole, with the credit "© OpenStreetMap contributors". Every file names its sources, their dates and licences
(`sources`), and its overall licence and attribution (`licence`, `attribution`); the plugin shows them on its page and
in its map layers' attribution.

## The file

    {"format": "meshfu-places", "version": 1, "area": "Vermont", "code": "US-VT", "built": "YYYY-MM-DD",
     "licence": "...", "attribution": "...",
     "sources": {"osm": {"name", "as_of", "licence", "credit", "url"}, ...},
     "fields": ["kind", "name", "lat", "lon", "phone", "address", "website", "source", "as_of", "er", "note"],
     "places": [["police", "...", 44.0, -72.0, "802-555-0100", "...", "", "osm", "YYYY-MM-DD", null, ""], ...]}

`kind` is one of the kinds in `structures/server/kinds.py`; `er` is true or false for a hospital when the source says
whether it has an emergency department. The plugin also reads a CSV with the same column names.
