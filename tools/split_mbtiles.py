"""Cut a whole-country MBTiles into one downloadable package per region.

Output packages use the same deduplicated map/images layout as the source, minus the grid
and geocoder tables (empty in the swisstopo tilesets). Because every package is cut from the
same parent, tile_id values agree across packages, so the app can merge any combination of
them and the shared blobs collapse to one row.

Usage: split_mbtiles.py --src IN.mbtiles --out DIR --prefix base_v1.0.0
                       [--regions regions.json] [--cache-dir .cache]
"""

import argparse
import json
import os
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regions as regionlib  # noqa: E402

SCHEMA = """
CREATE TABLE metadata (name text, value text);
CREATE TABLE images (tile_data blob, tile_id text);
CREATE TABLE map (zoom_level integer, tile_column integer, tile_row integer,
                  tile_id text, grid_id text);
CREATE UNIQUE INDEX images_id ON images (tile_id);
CREATE UNIQUE INDEX map_index ON map (zoom_level, tile_column, tile_row);
CREATE INDEX map_tile_id ON map (tile_id);
CREATE VIEW tiles AS
    SELECT map.zoom_level AS zoom_level, map.tile_column AS tile_column,
           map.tile_row AS tile_row, images.tile_data AS tile_data
    FROM map JOIN images ON images.tile_id = map.tile_id;
"""


def write_region(src_path, out_path, tiles):
    if os.path.exists(out_path):
        os.remove(out_path)
    out = sqlite3.connect(out_path)
    out.execute("PRAGMA journal_mode = OFF")
    out.execute("PRAGMA synchronous = OFF")
    out.executescript(SCHEMA)
    out.execute("CREATE TEMP TABLE want (z integer, c integer, r integer, "
                "PRIMARY KEY (z, c, r))")
    out.executemany("INSERT INTO want VALUES (?,?,?)", tiles)
    out.execute("ATTACH ? AS src", (src_path,))
    out.execute(
        "INSERT INTO map SELECT m.* FROM src.map m "
        "JOIN want w ON w.z = m.zoom_level AND w.c = m.tile_column AND w.r = m.tile_row"
    )
    out.execute(
        "INSERT INTO images (tile_id, tile_data) SELECT tile_id, tile_data FROM src.images "
        "WHERE tile_id IN (SELECT tile_id FROM map)"
    )
    out.execute("INSERT INTO metadata SELECT * FROM src.metadata")
    out.commit()
    out.execute("DETACH src")
    out.execute("VACUUM")
    n_map = out.execute("SELECT count(*) FROM map").fetchone()[0]
    n_img = out.execute("SELECT count(*) FROM images").fetchone()[0]
    out.close()
    return n_map, n_img


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", required=True, help="style source name, e.g. base_v1.0.0")
    ap.add_argument("--regions", default=os.path.join(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))), "regions.json"))
    ap.add_argument("--cache-dir", default=".cache")
    args = ap.parse_args()

    region_defs = regionlib.load_regions(args.regions)
    ids = [r["id"] for r in region_defs]

    db = sqlite3.connect(f"file:{args.src}?mode=ro", uri=True)
    started = time.time()
    index = regionlib.RegionIndex(region_defs, args.cache_dir)
    print(f"loaded {len(index.shapes)} canton shapes in {time.time() - started:.0f}s")

    started = time.time()
    assignment = regionlib.assign(db, index, ids)
    print(f"assigned {len(assignment)} tiles in {time.time() - started:.0f}s")

    per_region = {rid: [] for rid in ids}
    for tile, owners in assignment.items():
        for rid in owners:
            per_region[rid].append(tile)

    os.makedirs(args.out, exist_ok=True)
    summary = []
    src_size = os.path.getsize(args.src)
    for region in region_defs:
        rid = region["id"]
        path = os.path.join(args.out, f"{args.prefix}.{rid}.mbtiles")
        started = time.time()
        n_map, n_img = write_region(args.src, path, per_region[rid])
        size = os.path.getsize(path)
        summary.append({
            "region": rid, "label": region["label"], "file": os.path.basename(path),
            "bytes": size, "tiles": n_map, "blobs": n_img,
        })
        print(f"  {rid:12s} {size / 2**20:7.1f} MB  {n_map:7d} tiles  {n_img:6d} blobs  "
              f"{time.time() - started:.0f}s")

    total = sum(s["bytes"] for s in summary)
    print(f"\nsource {src_size / 2**20:.1f} MB -> {len(summary)} packages totalling "
          f"{total / 2**20:.1f} MB ({total / src_size:.2f}x), "
          f"average {total / len(summary) / 2**20:.1f} MB")

    with open(os.path.join(args.out, f"{args.prefix}.split.json"), "w", encoding="utf8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
