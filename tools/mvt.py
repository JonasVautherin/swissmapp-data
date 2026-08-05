"""Minimal Mapbox Vector Tile surgery: list layers, drop layers.

A tile is `Tile { repeated Layer layers = 3 }` and a layer is `Layer { string name = 1;
repeated Feature features = 2; ... }`. Dropping a layer therefore means re-emitting every
top-level field except the ones whose layer name is unwanted. No geometry is decoded and
no field is re-encoded, so anything this file does not understand survives untouched.
"""

import gzip

_LAYER_FIELD = 3
_NAME_FIELD = 1
_FEATURES_FIELD = 2

# Level 6 costs a few percent of size against level 9 but roughly halves the CI rewrite time.
COMPRESS_LEVEL = 6


def _read_varint(buf, i):
    result = shift = 0
    while True:
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7


def _iter_fields(buf):
    """Yield (field_number, payload, raw) where raw includes the key and any length prefix."""
    i, end = 0, len(buf)
    while i < end:
        start = i
        key, i = _read_varint(buf, i)
        field, wire = key >> 3, key & 7
        if wire == 2:
            n, i = _read_varint(buf, i)
            payload = buf[i:i + n]
            i += n
        elif wire == 0:
            payload = None
            _, i = _read_varint(buf, i)
        elif wire == 5:
            payload, i = None, i + 4
        elif wire == 1:
            payload, i = None, i + 8
        else:
            raise ValueError(f"unsupported wire type {wire}")
        yield field, payload, buf[start:i]


def _gunzip(blob):
    """(decompressed bytes, was_gzipped) — MBTiles conventionally stores pbf tiles gzipped."""
    if blob[:2] == b"\x1f\x8b":
        return gzip.decompress(blob), True
    return blob, False


def _layer_name(payload):
    for field, value, _ in _iter_fields(payload):
        if field == _NAME_FIELD:
            return value.decode("utf8")
    return None


def layers(blob):
    """[(name, encoded_size, feature_count)] for one tile."""
    data, _ = _gunzip(blob)
    out = []
    for field, payload, _ in _iter_fields(data):
        if field != _LAYER_FIELD:
            continue
        name, features = None, 0
        for f, value, _ in _iter_fields(payload):
            if f == _NAME_FIELD:
                name = value.decode("utf8")
            elif f == _FEATURES_FIELD:
                features += 1
        out.append((name, len(payload), features))
    return out


def keep_layers(blob, keep):
    """Return the tile with every layer not named in `keep` removed, re-gzipped if it was."""
    data, was_gzipped = _gunzip(blob)
    out = bytearray()
    for field, payload, raw in _iter_fields(data):
        if field == _LAYER_FIELD and _layer_name(payload) not in keep:
            continue
        out += raw
    result = bytes(out)
    # mtime=0 keeps the output byte-identical across runs, so the manifest sha only changes
    # when the data does.
    return gzip.compress(result, compresslevel=COMPRESS_LEVEL, mtime=0) if was_gzipped else result
