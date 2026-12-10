# MeshFu plugins

The official plugins for [MeshFu](https://github.com/meshfu-hq/meshfu), written for interface version 2
(see MeshFu's `docs/PLUGIN-HOST.md`). One folder per plugin, each versioned on its own:

    <id>/meshfu-plugin.json   the manifest
    <id>/driver/              a radio driver (radio plugins)
    <id>/server/, <id>/page/  a server part and a page part (feature plugins)
    <id>/requirements.txt     its Python dependencies, packed as wheels into its plugin file
    <id>/tests/               its tests

MeshFu Lite ships with the plugins marked `"lite": true`; MeshFu Super ships with all of them.

Tests run with a MeshFu development copy's Python:  `../meshfu/.venv/bin/python -m pytest`

GPL-3.0-only, as MeshFu, unless a plugin's manifest says otherwise.
