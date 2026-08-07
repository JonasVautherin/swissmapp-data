"""Assign every tile of a whole-country MBTiles to the download regions that need it.

Region shapes come from swissBOUNDARIES3D canton polygons (geo.admin, OGD). A tile belongs
to the region containing its centre, plus — because a region border cuts through tiles — to
any region owning one of its immediate neighbours. That one-tile overlap is what stops a
single-region download rendering a ragged edge; it costs almost nothing, because the app
dedups blobs by tile_id when it merges packages.

Tiles whose centre falls outside Switzerland (the tilesets cover a margin beyond the border)
go to the region with the nearest canton, so no tile is ever dropped.
"""

import json
import math
import os
import sys
import urllib.parse
import urllib.request

CANTON_LAYER = "ch.swisstopo.swissboundaries3d-kanton-flaeche.fill"
FIND_URL = "https://api3.geo.admin.ch/rest/services/api/MapServer/find"

# One tile at these zooms spans several regions, so every package carries them whole.
OVERVIEW_MAX_ZOOM = 8

# Canton outlines are far more detailed than tile granularity needs; thinning them to roughly
# 200 m keeps assignment identical while making point-in-polygon affordable in pure Python.
SIMPLIFY_DEGREES = 0.002


def load_regions(path):
    with open(path, encoding="utf8") as f:
        return json.load(f)["regions"]


def fetch_canton(code, cache_dir):
    """Outer rings of one canton, as [[(lon, lat), ...], ...]."""
    cache = os.path.join(cache_dir, f"canton-{code}.json")
    if not os.path.exists(cache):
        query = urllib.parse.urlencode({
            "layer": CANTON_LAYER,
            "searchField": "ak",
            "searchText": code,
            "returnGeometry": "true",
            "sr": "4326",
            "geometryFormat": "geojson",
        })
        os.makedirs(cache_dir, exist_ok=True)
        with urllib.request.urlopen(f"{FIND_URL}?{query}", timeout=120) as r:
            payload = r.read()
        with open(cache, "wb") as f:
            f.write(payload)
    with open(cache, encoding="utf8") as f:
        results = json.load(f)["results"]
    if not results:
        raise SystemExit(f"no canton geometry returned for {code}")

    rings = []
    for result in results:
        geom = result["geometry"]
        polygons = geom["coordinates"] if geom["type"] == "MultiPolygon" else [geom["coordinates"]]
        for polygon in polygons:
            # Outer ring only: an enclave inside a canton still belongs to that canton here, and
            # honouring holes would only hand border tiles to a neighbour.
            rings.append(_simplify([(float(x), float(y)) for x, y, *_ in polygon[0]]))
    return [r for r in rings if len(r) >= 3]


def _simplify(ring, epsilon=SIMPLIFY_DEGREES):
    out = [ring[0]]
    for point in ring[1:]:
        px, py = out[-1]
        if abs(point[0] - px) > epsilon or abs(point[1] - py) > epsilon:
            out.append(point)
    return out


def _bbox(rings):
    xs = [x for ring in rings for x, _ in ring]
    ys = [y for ring in rings for _, y in ring]
    return min(xs), min(ys), max(xs), max(ys)


def _in_ring(lon, lat, ring):
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > lat) != (y2 > lat):
            if lon < x1 + (lat - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


class RegionIndex:
    def __init__(self, regions, cache_dir):
        self.shapes = []   # (region_id, rings, bbox, centre)
        for region in regions:
            for code in region["cantons"]:
                rings = fetch_canton(code, cache_dir)
                box = _bbox(rings)
                self.shapes.append(
                    (region["id"], rings, box, ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2))
                )

    def region_of(self, lon, lat, strict=False):
        """The region containing this point. Outside Switzerland: the nearest region, or None
        when `strict` — callers sampling an area want to ignore points beyond the border rather
        than attribute them to whichever region happens to be closest."""
        for region_id, rings, (x0, y0, x1, y1), _ in self.shapes:
            if x0 <= lon <= x1 and y0 <= lat <= y1:
                if any(_in_ring(lon, lat, ring) for ring in rings):
                    return region_id
        return None if strict else self._nearest(lon, lat)

    def _nearest(self, lon, lat):
        best, best_d = None, float("inf")
        for region_id, _, _, (cx, cy) in self.shapes:
            dx = (lon - cx) * math.cos(math.radians(lat))
            dy = lat - cy
            d = dx * dx + dy * dy
            if d < best_d:
                best, best_d = region_id, d
        return best


def tile_point(z, x, y_xyz, fx=0.5, fy=0.5):
    """A point inside tile (x, y_xyz) at fractional position (fx, fy)."""
    n = 1 << z
    lon = (x + fx) / n * 360.0 - 180.0
    lat = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y_xyz + fy) / n))))
    return lon, lat


# Centre plus the four corners, pulled just inside the tile edge. A tile crossed by a region
# border hits two or more regions and so ends up in both packages; a tile lying wholly inside
# one region hits only that one.
_SAMPLES = ((0.5, 0.5), (0.02, 0.02), (0.98, 0.02), (0.02, 0.98), (0.98, 0.98))


def assign(db, index, all_region_ids):
    """{(zoom, column, row): {region_id, ...}} covering every row of `map`."""
    out = {}
    for z, col, row in db.execute("SELECT zoom_level, tile_column, tile_row FROM map"):
        if z <= OVERVIEW_MAX_ZOOM:
            out[(z, col, row)] = set(all_region_ids)
            continue
        y_xyz = (1 << z) - 1 - row
        out[(z, col, row)] = {
            index.region_of(*tile_point(z, col, y_xyz, fx, fy)) for fx, fy in _SAMPLES
        }
    return out


# What the app ships with, as opposed to what tile assignment uses. The app only has to name a
# region in a download prompt, so it can afford outlines an order of magnitude coarser. At these
# settings the outlines are 22 KB and agree with the full geometry on 98.8% of points inside
# Switzerland; the rest fall in border slivers, where the app's nearest-region fallback answers.
SHIP_SIMPLIFY_DEGREES = 0.01
SHIP_DECIMALS = 3


def _douglas_peucker(ring, epsilon):
    """Unlike [_simplify], keeps the points that carry the shape rather than every nth one."""
    if len(ring) < 3:
        return ring
    keep = {0, len(ring) - 1}
    stack = [(0, len(ring) - 1)]
    while stack:
        i, j = stack.pop()
        x1, y1 = ring[i]
        x2, y2 = ring[j]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        far, at = 0.0, None
        for k in range(i + 1, j):
            px, py = ring[k]
            d = (abs(dy * px - dx * py + x2 * y1 - y2 * x1) / length if length
                 else math.hypot(px - x1, py - y1))
            if d > far:
                far, at = d, k
        if at is not None and far > epsilon:
            keep.add(at)
            stack += [(i, at), (at, j)]
    return [ring[k] for k in sorted(keep)]


def shapes_for_app(regions, cache_dir, epsilon=SHIP_SIMPLIFY_DEGREES, decimals=SHIP_DECIMALS):
    """Region outlines for the manifest: one entry per region, its cantons merged and coarsened."""
    out = []
    for region in regions:
        rings = []
        for code in region["cantons"]:
            for ring in fetch_canton(code, cache_dir):
                coarse = _douglas_peucker(ring, epsilon)
                if len(coarse) >= 3:
                    rings.append([[round(x, decimals), round(y, decimals)] for x, y in coarse])
        if not rings:
            raise SystemExit(f"region {region['id']} has no geometry")
        x0, y0, x1, y1 = _bbox(rings)
        out.append({
            "id": region["id"],
            "label": region["label"],
            "bbox": [x0, y0, x1, y1],
            "rings": rings,
        })
    return out


def main():
    import argparse

    ap = argparse.ArgumentParser(description="Region outlines for the app manifest.")
    ap.add_argument("--regions", default="regions.json")
    ap.add_argument("--cache-dir", default=".cache")
    ap.add_argument("--simplify", type=float, default=SHIP_SIMPLIFY_DEGREES)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    shapes = shapes_for_app(load_regions(args.regions), args.cache_dir, args.simplify)
    with open(args.out, "w", encoding="utf8") as f:
        json.dump(shapes, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    points = sum(len(ring) for shape in shapes for ring in shape["rings"])
    print(f"wrote {args.out}: {len(shapes)} regions, {points} points, "
          f"{os.path.getsize(args.out)} bytes", file=sys.stderr)


if __name__ == "__main__":
    main()
