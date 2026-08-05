"""Split a Valhalla tile extract into an always-installed base plus one package per region.

Valhalla's hierarchy partitions by size almost perfectly: levels 0 (motorway, 4° tiles) and 1
(arterial, 1°) are small enough to ship with every install, while level 2 (local, 0.25°)
carries the bulk and is cut by region. Keeping the upper levels everywhere means routing
through a region the user has not downloaded degrades to the through-road network instead of
failing outright.

A level-2 tile is about 28 x 19 km, so it is assigned to every region it overlaps, sampled on
a grid across the tile. Overlap between neighbouring packages is deliberate: it keeps routing
continuous across a region border.

The app rebuilds `valhalla_tiles.tar` by concatenating the packages it has installed. Each
package is itself a valid tar, so concatenation means: for every package, walk its headers to
find where the last member ends, append that prefix, and terminate the result with two 512-byte
zero blocks. Valhalla indexes an extract by scanning tar headers, so no index.bin is needed.

Usage: partition_valhalla.py --tar valhalla_tiles.tar --out DIR
                            [--regions regions.json] [--cache-dir .cache]
"""

import argparse
import io
import json
import os
import sys
import tarfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import regions as regionlib  # noqa: E402

BASE = "base"

# Degrees per tile at each hierarchy level, and how many tiles span the globe horizontally.
LEVEL_DEGREES = {0: 4.0, 1: 1.0, 2: 0.25}

# Levels shipped with every install.
BASE_LEVELS = {0, 1}

# Sample points across a level-2 tile when deciding which regions it overlaps. The tile is far
# larger than a region border is precise, so a grid beats testing the centre alone.
SAMPLES_PER_AXIS = 8


def tile_bounds(level, tile_id):
    """(lon0, lat0, lon1, lat1) of a Valhalla tile, from its level and id."""
    size = LEVEL_DEGREES[level]
    columns = int(round(360.0 / size))
    row, column = divmod(tile_id, columns)
    lon0 = -180.0 + column * size
    lat0 = -90.0 + row * size
    return lon0, lat0, lon0 + size, lat0 + size


def parse_member(name):
    """('2/000/791/314.gph') -> (level, tile_id), or None for anything that is not a tile."""
    if not name.endswith(".gph"):
        return None
    parts = name[:-len(".gph")].split("/")
    if len(parts) < 2:
        return None
    try:
        level = int(parts[0])
        tile_id = int("".join(parts[1:]))
    except ValueError:
        return None
    if level not in LEVEL_DEGREES:
        return None
    return level, tile_id


def regions_for(level, tile_id, index):
    """Every region the tile overlaps. Sample points beyond the Swiss border are ignored: a
    tile that merely clips the country would otherwise be attributed to several regions at
    once by nearest-region fallback, duplicating tens of megabytes per package."""
    lon0, lat0, lon1, lat1 = tile_bounds(level, tile_id)
    found = set()
    for i in range(SAMPLES_PER_AXIS):
        for j in range(SAMPLES_PER_AXIS):
            lon = lon0 + (i + 0.5) / SAMPLES_PER_AXIS * (lon1 - lon0)
            lat = lat0 + (j + 0.5) / SAMPLES_PER_AXIS * (lat1 - lat0)
            region = index.region_of(lon, lat, strict=True)
            if region is not None:
                found.add(region)
    # A tile lying entirely outside Switzerland still has to live somewhere, or routing across
    # the border loses its connecting tiles.
    return found or {index.region_of(*_centre(lon0, lat0, lon1, lat1))}


def _centre(lon0, lat0, lon1, lat1):
    return (lon0 + lon1) / 2, (lat0 + lat1) / 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tar", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", default="valhalla")
    ap.add_argument("--regions", default=os.path.join(os.path.dirname(
        os.path.dirname(os.path.abspath(__file__))), "regions.json"))
    ap.add_argument("--cache-dir", default=".cache")
    args = ap.parse_args()

    region_defs = regionlib.load_regions(args.regions)
    index = regionlib.RegionIndex(region_defs, args.cache_dir)
    ids = [r["id"] for r in region_defs]

    os.makedirs(args.out, exist_ok=True)
    writers = {}
    for name in [BASE] + ids:
        path = os.path.join(args.out, f"{args.prefix}.{name}.tar")
        writers[name] = (path, tarfile.open(path, "w", format=tarfile.USTAR_FORMAT))

    counts = {name: [0, 0] for name in writers}   # name -> [tiles, bytes]
    skipped = []
    source = tarfile.open(args.tar, "r")
    for member in source:
        if not member.isfile():
            continue
        parsed = parse_member(member.name)
        if parsed is None:
            # index.bin and anything else non-tile: Valhalla rebuilds its index by scanning, so
            # dropping these keeps the packages purely additive.
            skipped.append(member.name)
            continue
        level, tile_id = parsed
        data = source.extractfile(member).read()
        targets = [BASE] if level in BASE_LEVELS else sorted(regions_for(level, tile_id, index))
        for target in targets:
            info = tarfile.TarInfo(member.name)
            info.size = len(data)
            info.mtime = 0            # reproducible packages across rebuilds
            info.mode = 0o644
            writers[target][1].addfile(info, io.BytesIO(data))
            counts[target][0] += 1
            counts[target][1] += len(data)
    source.close()

    summary = []
    labels = {r["id"]: r["label"] for r in region_defs}
    labels[BASE] = "Routing base (motorway + arterial)"
    for name, (path, writer) in writers.items():
        writer.close()
        tiles, payload = counts[name]
        summary.append({
            "region": name, "label": labels[name], "file": os.path.basename(path),
            "bytes": os.path.getsize(path), "tiles": tiles,
        })

    order = [BASE] + ids
    summary.sort(key=lambda s: order.index(s["region"]))
    for entry in summary:
        print(f"  {entry['region']:12s} {entry['bytes'] / 2**20:7.1f} MB  {entry['tiles']:4d} tiles")

    total = sum(e["bytes"] for e in summary)
    src_size = os.path.getsize(args.tar)
    print(f"\nsource {src_size / 2**20:.1f} MB -> {len(summary)} packages totalling "
          f"{total / 2**20:.1f} MB ({total / src_size:.2f}x)")
    base = next(e for e in summary if e["region"] == BASE)
    per_region = [e["bytes"] for e in summary if e["region"] != BASE]
    print(f"a user installing one region downloads "
          f"{(base['bytes'] + sum(per_region) / len(per_region)) / 2**20:.0f} MB on average")
    if skipped:
        print(f"skipped non-tile members: {skipped}")

    with open(os.path.join(args.out, f"{args.prefix}.split.json"), "w", encoding="utf8") as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)


if __name__ == "__main__":
    main()
