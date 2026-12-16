# MeshFu plugins

The official plugins for [MeshFu](https://github.com/meshfu-hq/meshfu), written for plugin interface version 2. The
interface, the manifest and the permissions are described in MeshFu's
[docs/PLUGIN-HOST.md](https://github.com/meshfu-hq/meshfu/blob/main/docs/PLUGIN-HOST.md); a plugin whose screen is one
HTML file in [docs/PLUGINS.md](https://github.com/meshfu-hq/meshfu/blob/main/docs/PLUGINS.md).

One folder per plugin, each versioned on its own:

    <id>/meshfu-plugin.json   the manifest
    <id>/driver/              a radio driver (radio plugins, radio-*)
    <id>/server/              the server part: a Python package with setup(ctx)
    <id>/page-src/            the page part's source (Svelte), built into <id>/page/index.js
    <id>/page/index.html      a one-file screen (kind frame)
    <id>/requirements.txt     its Python dependencies, packed into its plugin file
    <id>/tests/               its tests

`lib/` holds Svelte components shared by the page parts; each plugin's build includes its own copy.

## MeshFu Lite and Super

MeshFu Lite ships with the plugins marked `"lite": true` (the Meshtastic and MeshCore radios); MeshFu Super ships
with all of them. Every MeshFu lists every official plugin, and a Lite install downloads one from this repository's
release for its version when an administrator installs it.

**USB LoRa sticks (Escrima)** (`escrima`) is a companion plugin: it works with the
[MeshFu Escrima](https://github.com/meshfu-hq/meshfu-escrima) container, which runs beside MeshFu.

## Building

    npm ci
    npm run pages                      # every page part, or: node tools/build-pages.mjs <id> ...
    python3 tools/release.py --key KEYFILE --machine x86_64 [ids...]

`tools/release.py` builds each plugin's page part, stages only what ships (no tests, page sources or caches), puts its
Python dependencies for that machine type into its `site/` folder (leaving out what MeshFu itself brings), signs the
folder with the project key and packs it as `dist/<machine>/<id>-<version>-<machine>.mfp` (`any` when nothing in it is
built for one machine). It also makes `dist/<machine>/meshfu-super-pack-<date>-<machine>.tar`: every plugin that is
not part of Lite, with a list of them. Nothing is uploaded.

## Tests

Run with a MeshFu development copy's Python, from this folder:

    ../meshfu/.venv/bin/python -m pytest

`test_contract.py` checks every manifest, and that every radio driver offers what MeshFu calls.

## License

GPL-3.0-only, as MeshFu, unless a plugin's manifest says otherwise.
