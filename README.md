# swissmapp-data

Builds offline data packages for Swissmapp.

## Regions

`regions.json` defines eight download regions: the BFS *Grossregionen*, with Graubünden split
out of Ostschweiz because it carries a disproportionate share of the relief data. Shapes come
from swissBOUNDARIES3D canton polygons (geo.admin, OGD).

A tile belongs to every region it overlaps, sampled at its centre and four corners. Tiles
crossed by a region border therefore land in both packages.

Zooms 0–8 go into every package: one tile there spans several regions.

## Map packages

Source tilesets are the swisstopo MBTiles, which use the deduplicated `map` + `images` layout
(`tiles` is a view, and `tile_id` is a content key shared by identical tiles).

    tools/strip_tiles.py    drop source layers the style never draws (~3.7% of the base tileset)
    tools/split_mbtiles.py  cut one package per region
    tools/verify_merge.py   assert the packages merge back to the source

Because every package is cut from the same parent file, `tile_id` values agree across
packages. Merging all eight reproduces the source byte-for-byte, which CI asserts on every
build.

Measured per region, in MB:

| region | base | relief | total |
|---|---:|---:|---:|
| Graubünden | 189 | 415 | 604 |
| Région lémanique | 202 | 397 | 599 |
| Espace Mittelland | 215 | 241 | 456 |
| Ostschweiz | 124 | 168 | 292 |
| Ticino | 99 | 192 | 291 |
| Zentralschweiz | 116 | 151 | 267 |
| Nordwestschweiz | 58 | 33 | 91 |
| Zürich | 53 | 24 | 77 |

against 956 MB + 1433 MB for the whole country. Splitting costs 1.10x for base and 1.13x for
relief in total download across all packages — the border overlap, and nothing more.

Relief is the expensive half and it is optional: it feeds 7 of the style's 88 layers and the
app already has a toggle for it, so a base-only regional install is 53–215 MB.

### Merge contract for the app

Install a package:

```sql
ATTACH '<downloaded>' AS r;
INSERT OR IGNORE INTO images (tile_id, tile_data) SELECT tile_id, tile_data FROM r.images;
INSERT OR REPLACE INTO map SELECT * FROM r.map;
INSERT OR IGNORE INTO tile_region SELECT zoom_level, tile_column, tile_row, '<region>' FROM r.map;
```

`tile_region` is the app's own provenance table — it is what makes deletion exact without the
app needing any region geometry:

```sql
DELETE FROM tile_region WHERE region = '<region>';
DELETE FROM map WHERE (zoom_level, tile_column, tile_row) NOT IN (
    SELECT zoom_level, tile_column, tile_row FROM tile_region);
DELETE FROM images WHERE tile_id NOT IN (SELECT tile_id FROM map);
VACUUM;
```

The master needs an index on `map(tile_id)` for that last statement; the packages already
carry one.

**Packages of different vintages must not be mixed.** `tile_id` agreement only holds within
one build. The manifest carries a `source_version` per tileset. Installing a package whose
version differs from the master's means refreshing the others too.

## Routing packages

Valhalla's tile hierarchy splits cleanly by size:

| level | span | files | size |
|---|---|---:|---:|
| 0 (motorway) | 4° | 4 | 18 MB |
| 1 (arterial) | 1° | 13 | 47 MB |
| 2 (local) | 0.25° | 118 | 528 MB |

Levels 0 and 1 ship in an always-installed base package (65 MB, alongside `admins.sqlite` and
`timezones.sqlite`, which `valhalla_build_extract` does not pack); level 2 is partitioned per
region. Routing through a region you have not downloaded degrades to the motorway/arterial
network rather than failing, because the upper levels are always present.

    tools/partition_valhalla.py  cut the extract into base + region packages
    tools/tarcat.py              reassemble packages; reference for the app's Kotlin version

The app reassembles `valhalla_tiles.tar` by concatenating the packages it has: for each one,
walk its tar headers to find where the last member ends, append that prefix, then terminate
with two 512-byte zero blocks. Valhalla indexes an extract by scanning tar headers, so member
order is free and `index.bin` is not needed. Overlapping tiles are skipped on the second sight
of a name. `tools/tarcat.py` is the reference implementation, and CI asserts that concatenating
every package reproduces the build byte-for-byte.

## Address pack

`addresses.pack` is a spatially-indexed database of every official Swiss building address,
used for fully-offline reverse geocoding and address search. Source is swisstopo's *Amtliches
Verzeichnis der Gebäudeadressen*. See `tools/addresses/FORMAT.md` for the binary layout.

```sh
curl -O https://data.geo.admin.ch/ch.swisstopo.amtliches-gebaeudeadressverzeichnis/amtliches-gebaeudeadressverzeichnis_ch/amtliches-gebaeudeadressverzeichnis_ch_2056.csv.zip
python3 tools/addresses/build_pack.py amtliches-gebaeudeadressverzeichnis_ch_2056.csv.zip addresses.pack
python3 tools/addresses/read_pack.py addresses.pack   # sanity-check a few points
```

## Manifest

`.github/workflows/build-data.yml` runs on manual dispatch with one checkbox per dataset.
Each dataset gets its own dated release; the manifest is republished under the fixed tag
`manifest`, so the app has one URL that never moves:

```
https://github.com/<owner>/swissmapp-data/releases/download/manifest/manifest.json
```

Build jobs emit a fragment describing only their own dataset, and the manifest job overlays
those onto the previously published manifest. A dispatch that builds one dataset therefore
leaves the others' entries intact — without that, `releases/latest/download` would start
404ing for anything not rebuilt in the most recent run.

Each dataset records the upstream `source_version` it was built from (swisstopo's
`Last-Modified`, the OSM extract date). That is the app's staleness signal, and the build
jobs gate on it too: if upstream has not changed, the job skips before downloading anything.
Do not use the asset hash for this — it also moves when the runner's SQLite version or the
canton polygons change.

```json
{
  "schema": 1,
  "generated": "2026-08-06T...Z",
  "datasets": {
    "maps":      { "source_version": "...", "built": "...", "packages": [ ... ] },
    "routing":   { "source_version": "...", "built": "...", "packages": [ ... ] },
    "addresses": { "source_version": "...", "built": "...", "packages": [ ... ] }
  }
}
```

## Licensing

- Map tiles derived from swisstopo vector tiles — © swisstopo, OGD terms.
- Address pack derived from the swisstopo building-address register — © swisstopo, OGD terms.
- Routing tiles derived from OpenStreetMap — © OpenStreetMap contributors, ODbL.

Any app using these packages must display the attribution "© swisstopo". See `NOTICE`.
