"""Remove source layers the style never draws from a whole-country MBTiles.

MapLibre only builds buckets for source layers the style references, so these layers cost
download size and disk rather than frame time. Still, they are easy to remove because we are
rewriting the tiles anyway.

Blobs keep their original tile_id. The id is a content hash upstream, but nothing validates
it, and keeping it means identical source tiles still collapse to one row when the app merges
several region packages.

Usage: strip_tiles.py --src IN.mbtiles --out OUT.mbtiles --source-name base_v1.0.0
                     [--style-url URL] [--compress-level N]
"""

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import mvt  # noqa: E402

DEFAULT_STYLE_URL = "https://vectortiles.geo.admin.ch/styles/ch.swisstopo.basemap.vt/style.json"


def style_source_layers(style_url, source_name):
    with urllib.request.urlopen(style_url, timeout=120) as r:
        style = json.load(r)
    used = {
        layer["source-layer"]
        for layer in style["layers"]
        if layer.get("source") == source_name and layer.get("source-layer")
    }
    if not used:
        raise SystemExit(f"style references no source layers for source '{source_name}'")
    return used, style.get("version"), style


def declared_layers(db):
    meta = dict(db.execute("SELECT name, value FROM metadata"))
    if "json" not in meta:
        return set(), meta
    return {v["id"] for v in json.loads(meta["json"]).get("vector_layers", [])}, meta


def rewrite_metadata_json(meta, keep):
    """Drop stripped layers from the TileJSON `vector_layers` so the file stays self-describing."""
    if "json" not in meta:
        return
    doc = json.loads(meta["json"])
    if "vector_layers" in doc:
        doc["vector_layers"] = [v for v in doc["vector_layers"] if v["id"] in keep]
    meta["json"] = json.dumps(doc, ensure_ascii=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--source-name", required=True)
    ap.add_argument("--style-url", default=DEFAULT_STYLE_URL)
    ap.add_argument("--compress-level", type=int, default=6)
    args = ap.parse_args()

    used, _, _ = style_source_layers(args.style_url, args.source_name)

    src = sqlite3.connect(f"file:{args.src}?mode=ro", uri=True)
    declared, meta = declared_layers(src)
    drop = declared - used
    print(f"style draws {len(used)} of {len(declared)} declared layers; "
          f"dropping {sorted(drop) if drop else 'nothing'}")

    if os.path.exists(args.out):
        os.remove(args.out)
    shutil.copyfile(args.src, args.out)
    out = sqlite3.connect(args.out)
    out.execute("PRAGMA journal_mode = OFF")
    out.execute("PRAGMA synchronous = OFF")

    if not drop:
        print("nothing to strip")
        return

    mvt.COMPRESS_LEVEL = args.compress_level
    total = src.execute("SELECT count(*) FROM images").fetchone()[0]
    before = after = 0
    started = time.time()
    batch = []
    for n, (tile_id, blob) in enumerate(src.execute("SELECT tile_id, tile_data FROM images"), 1):
        stripped = mvt.keep_layers(blob, used)
        before += len(blob)
        after += len(stripped)
        batch.append((stripped, tile_id))
        if len(batch) >= 500:
            out.executemany("UPDATE images SET tile_data = ? WHERE tile_id = ?", batch)
            batch.clear()
            print(f"  {n}/{total} blobs  {time.time() - started:.0f}s", end="\r", flush=True)
    if batch:
        out.executemany("UPDATE images SET tile_data = ? WHERE tile_id = ?", batch)

    rewrite_metadata_json(meta, used)
    out.executemany("UPDATE metadata SET value = ? WHERE name = ?",
                    [(meta["json"], "json")] if "json" in meta else [])
    out.commit()
    out.execute("VACUUM")
    out.close()

    print(f"\nblobs {before / 2**20:.1f} MB -> {after / 2**20:.1f} MB "
          f"({(1 - after / before) * 100:.1f}% smaller) in {time.time() - started:.0f}s")
    print(f"file  {os.path.getsize(args.src) / 2**20:.1f} MB -> "
          f"{os.path.getsize(args.out) / 2**20:.1f} MB")


if __name__ == "__main__":
    main()
