"""Assert that merging every region package reproduces the tileset they were cut from.

This is the map equivalent of `tarcat.py --verify`: it runs the exact SQL the app runs when
installing a package, then compares the resulting `tiles` view against the source byte for
byte. If this ever fails, the app would render holes or stale tiles in ways no unit test on
either side would catch.

Usage: verify_merge.py --source stripped.mbtiles PACKAGE.mbtiles...
"""

import argparse
import hashlib
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from split_mbtiles import SCHEMA  # noqa: E402


def merge_all(packages, target):
    db = sqlite3.connect(target)
    db.execute("PRAGMA journal_mode = OFF")
    db.execute("PRAGMA synchronous = OFF")
    db.executescript(SCHEMA)
    db.execute("CREATE TABLE tile_region (zoom_level int, tile_column int, tile_row int, "
               "region text, PRIMARY KEY (zoom_level, tile_column, tile_row, region))")
    for path in packages:
        region = os.path.basename(path).split(".")[-2]
        db.execute("ATTACH ? AS r", (path,))
        db.execute("BEGIN")
        db.execute("INSERT OR IGNORE INTO images (tile_id, tile_data) "
                   "SELECT tile_id, tile_data FROM r.images")
        db.execute("INSERT OR REPLACE INTO map SELECT * FROM r.map")
        db.execute("INSERT OR IGNORE INTO metadata SELECT * FROM r.metadata")
        db.execute("INSERT OR IGNORE INTO tile_region "
                   "SELECT zoom_level, tile_column, tile_row, ? FROM r.map", (region,))
        db.commit()
        db.execute("DETACH r")
    return db


def digest(db):
    h = hashlib.sha256()
    for z, c, r, data in db.execute(
        "SELECT zoom_level, tile_column, tile_row, tile_data FROM tiles "
        "ORDER BY zoom_level, tile_column, tile_row"
    ):
        h.update(f"{z}/{c}/{r}".encode())
        h.update(data)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("packages", nargs="+")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory() as tmp:
        merged = merge_all(args.packages, os.path.join(tmp, "merged.mbtiles"))
        source = sqlite3.connect(f"file:{args.source}?mode=ro", uri=True)

        ok = True
        for label, query in [
            ("map rows", "SELECT count(*) FROM map"),
            ("distinct blobs", "SELECT count(*) FROM images"),
            ("blob bytes", "SELECT sum(length(tile_data)) FROM images"),
        ]:
            a = source.execute(query).fetchone()[0]
            b = merged.execute(query).fetchone()[0]
            ok &= a == b
            print(f"  {label:16s} source={a:<14} merged={b:<14} {'OK' if a == b else 'MISMATCH'}")

        da, db_ = digest(source), digest(merged)
        ok &= da == db_
        print(f"  tiles view sha256 {da[:16]} vs {db_[:16]} "
              f"{'IDENTICAL' if da == db_ else 'DIFFERENT'}")
        print("VERDICT:", "OK" if ok else "MISMATCH")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
