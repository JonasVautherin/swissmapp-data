# Address pack format (`SADB`, v2)

A compact snapshot of the swisstopo official building-address register, used by swissmapp for
on-device **reverse** geocoding (coordinate → nearest address) and **forward** geocoding (fuzzy text
→ addresses). All integers are **little-endian**. Coordinates are **LV95 (EPSG:2056)** in metres.

Two indexes over one shared record array:
- a **grid index** (cell → records) for reverse geocoding (map a point to a cell, scan outward);
- a **street postings index** (street → records) for forward geocoding (fuzzy-match street names,
  then walk their records and filter by town / house number).

Records store **absolute** coordinates (as offsets from the grid origin) so a record reached via the
street index knows its own location. The Kotlin reader is `AddressPack.kt`; the reference reader is
`read_pack.py`.

## Header (56 bytes)

| offset | type   | field                                     |
|-------:|--------|-------------------------------------------|
| 0      | 4×byte | magic `"SADB"`                            |
| 4      | u16    | version (2)                               |
| 6      | u16    | grid cell size, metres (1000)             |
| 8      | i32    | grid origin easting                       |
| 12     | i32    | grid origin northing                      |
| 16     | u16    | grid width in cells (`nx`)                |
| 18     | u16    | grid height in cells (`ny`)               |
| 20     | u32    | street count                              |
| 24     | u32    | locality count                            |
| 28     | u32    | record count                              |
| 32     | u32    | byte offset of street table               |
| 36     | u32    | byte offset of locality table             |
| 40     | u32    | byte offset of grid index                 |
| 44     | u32    | byte offset of records                    |
| 48     | u32    | byte offset of street-postings offsets    |
| 52     | u32    | byte offset of street postings            |

## Sections

- **Street / locality tables**: `count + 1` u32 offsets, then a blob of concatenated UTF-8 strings.
  String `i` is `blob[offset[i] : offset[i+1]]`.
- **Grid index**: `nx*ny + 1` u32 — cumulative **byte** offsets into the records section. Cell
  `c = cy*nx + cx` owns records `[grid[c], grid[c+1])`.
- **Records** (variable length, grouped by grid cell): per record —
  `u32 dEast`, `u32 dNorth` (metres east/north of the grid origin), `u32 street_id`,
  `u16 locality_id`, `u8 number_len`, then `number_len` UTF-8 bytes. Absolute LV95 =
  `(origin_e + dEast, origin_n + dNorth)`.
- **Street-postings offsets**: `street_count + 1` u32 — cumulative counts into the postings array;
  street `s` owns postings `[po[s], po[s+1])`.
- **Street postings**: `record_count` u32 — **record byte-offsets** (relative to the records
  section), grouped by `street_id`.

## Forward search (see `read_pack.py`)

Deaccent + lowercase the query, split into tokens (4-digit = ZIP, `\d+[a-z]?` = house number, rest =
words). Score streets by how many query words prefix a name token; for the top candidates, walk their
postings, and boost by ZIP/town match, house-number match, and proximity to the map centre. Return
the top ~8 deduped addresses, converting LV95 → WGS84 for display.

## Current numbers (July 2026 data)

~3.24M addresses, ~113k streets → **~72 MB** uncompressed, **~34 MB** gzipped.
