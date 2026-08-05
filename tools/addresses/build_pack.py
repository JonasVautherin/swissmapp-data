#!/usr/bin/env python3
"""Build the v2 address pack: spatial grid index (reverse) + street postings index (forward)."""
import struct, csv, io, zipfile, sys, os

MAGIC = b"SADB"
VERSION = 2
CELL = 1000  # metres

def build(zip_path, out_path):
    z = zipfile.ZipFile(zip_path)
    name = z.namelist()[0]

    streets, localities, street_list, locality_list = {}, {}, [], []
    recs = []  # (e, n, sid, lid, num_bytes)
    emin = nmin = 10**9
    emax = nmax = 0
    kept = skipped = 0
    with z.open(name) as fh:
        r = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig"), delimiter=";")
        for row in r:
            if row["ADR_STATUS"] != "real":
                skipped += 1; continue
            try:
                e = int(round(float(row["ADR_EASTING"])))
                n = int(round(float(row["ADR_NORTHING"])))
            except ValueError:
                skipped += 1; continue
            stn = row["STN_LABEL"] or ""
            sid = streets.get(stn)
            if sid is None:
                sid = len(street_list); streets[stn] = sid; street_list.append(stn)
            loc = row["ZIP_LABEL"] or ""
            lid = localities.get(loc)
            if lid is None:
                lid = len(locality_list); localities[loc] = lid; locality_list.append(loc)
            num = (row["ADR_NUMBER"] or "").encode("utf-8")[:255]
            recs.append((e, n, sid, lid, num))
            emin = min(emin, e); emax = max(emax, e)
            nmin = min(nmin, n); nmax = max(nmax, n)
            kept += 1

    origin_e = (emin // CELL) * CELL
    origin_n = (nmin // CELL) * CELL
    nx = (emax - origin_e) // CELL + 1
    ny = (nmax - origin_n) // CELL + 1
    print(f"kept={kept} skipped={skipped} streets={len(street_list)} localities={len(locality_list)}")
    print(f"origin=({origin_e},{origin_n}) grid={nx}x{ny} = {nx*ny} cells")

    # Bucket records by cell (row-major).
    buckets = [[] for _ in range(nx * ny)]
    for (e, n, sid, lid, num) in recs:
        cx = (e - origin_e) // CELL
        cy = (n - origin_n) // CELL
        buckets[cy * nx + cx].append((e - origin_e, n - origin_n, sid, lid, num))

    def string_section(items):
        blob = bytearray(); offs = [0]
        for s in items:
            blob += s.encode("utf-8"); offs.append(len(blob))
        return struct.pack(f"<{len(offs)}I", *offs), bytes(blob)

    street_idx, street_blob = string_section(street_list)
    loc_idx, loc_blob = string_section(locality_list)

    # Records grouped by cell; track each record's byte offset + street_id for the postings index.
    rec_blob = bytearray()
    grid_offsets = [0]
    postings_by_street = [[] for _ in range(len(street_list))]
    for cell in buckets:
        for (de, dn, sid, lid, num) in cell:
            postings_by_street[sid].append(len(rec_blob))
            rec_blob += struct.pack("<IIIHB", de, dn, sid, lid, len(num)) + num
        grid_offsets.append(len(rec_blob))
    grid = struct.pack(f"<{len(grid_offsets)}I", *grid_offsets)

    # Street postings: cumulative offsets (streetCount+1) into a flat array of record byte-offsets.
    post_offsets = [0]
    postings = bytearray()
    for lst in postings_by_street:
        for off in lst:
            postings += struct.pack("<I", off)
        post_offsets.append(post_offsets[-1] + len(lst))
    street_post_offsets = struct.pack(f"<{len(post_offsets)}I", *post_offsets)

    header_size = 4 + 2 + 2 + 4 + 4 + 2 + 2 + 4 + 4 + 4 + 6 * 4  # = 56
    off_streets = header_size
    off_localities = off_streets + len(street_idx) + len(street_blob)
    off_grid = off_localities + len(loc_idx) + len(loc_blob)
    off_records = off_grid + len(grid)
    off_street_post_offsets = off_records + len(rec_blob)
    off_street_postings = off_street_post_offsets + len(street_post_offsets)

    header = b"".join([
        MAGIC,
        struct.pack("<H", VERSION), struct.pack("<H", CELL),
        struct.pack("<i", origin_e), struct.pack("<i", origin_n),
        struct.pack("<H", nx), struct.pack("<H", ny),
        struct.pack("<I", len(street_list)), struct.pack("<I", len(locality_list)),
        struct.pack("<I", kept),
        struct.pack("<IIIIII", off_streets, off_localities, off_grid, off_records,
                    off_street_post_offsets, off_street_postings),
    ])
    assert len(header) == header_size, (len(header), header_size)

    with open(out_path, "wb") as f:
        f.write(header)
        f.write(street_idx); f.write(street_blob)
        f.write(loc_idx); f.write(loc_blob)
        f.write(grid)
        f.write(rec_blob)
        f.write(street_post_offsets)
        f.write(postings)
    print(f"wrote {out_path}: {os.path.getsize(out_path)/1e6:.1f} MB")

if __name__ == "__main__":
    build(sys.argv[1], sys.argv[2])
