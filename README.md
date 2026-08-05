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

Because every package is cut from the same parent file, `tile_id` values agree across
packages. Merging all eight reproduces the source byte-for-byte.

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

Levels 0 and 1 ship in a always-installed base package; level 2 is partitioned per region.
Routing through a region you have not downloaded degrades to the motorway/arterial network
rather than failing, because the upper levels are always present.

The app reassembles `valhalla_tiles.tar` by concatenating the region tars it has (strip each
one's trailing zero blocks, append, terminate). Valhalla indexes the extract by scanning tar
headers, so `index.bin` is optional.

## Licensing

- Map tiles derived from swisstopo vector tiles — © swisstopo, OGD terms.
- Routing tiles derived from OpenStreetMap — © OpenStreetMap contributors, ODbL.

See `NOTICE`.
