"""Concatenate Valhalla region packages into one tile extract.

This is the reference implementation of what the app does on device after downloading region
packages, and the spec the Kotlin side should match. No tar library is needed: each package is
a valid tar, so joining them means copying every package's member area (everything up to where
its last member ends) and terminating the result with the two zero blocks that mark end of
archive.

Valhalla builds its index by scanning tar headers, so member order does not matter and no
index.bin is required. Duplicate members across packages are harmless — regions overlap by
design — but are skipped here so the extract stays the size of its distinct tiles.

Usage: tarcat.py --out valhalla_tiles.tar PACKAGE.tar...
       tarcat.py --verify ORIGINAL.tar PACKAGE.tar...
"""

import argparse
import os
import sys
import tarfile

BLOCK = 512


def member_area(path):
    """Bytes of `path` up to the end of its last member, excluding end-of-archive padding."""
    end = 0
    with open(path, "rb") as f:
        while True:
            header = f.read(BLOCK)
            if len(header) < BLOCK or header[:1] == b"\0":
                break
            size = parse_size(header)
            data_blocks = (size + BLOCK - 1) // BLOCK
            f.seek(data_blocks * BLOCK, os.SEEK_CUR)
            end = f.tell()
    with open(path, "rb") as f:
        return f.read(end)


def parse_size(header):
    """The size field of a ustar header: octal, 12 bytes at offset 124."""
    raw = header[124:136]
    text = raw.split(b"\0")[0].split(b" ")[0]
    return int(text, 8) if text else 0


def member_names(path):
    names = []
    with open(path, "rb") as f:
        while True:
            header = f.read(BLOCK)
            if len(header) < BLOCK or header[:1] == b"\0":
                break
            name = header[:100].split(b"\0")[0].decode()
            size = parse_size(header)
            names.append(name)
            f.seek(((size + BLOCK - 1) // BLOCK) * BLOCK, os.SEEK_CUR)
    return names


def concat(paths, out_path):
    seen = set()
    written = 0
    with open(out_path, "wb") as out:
        for path in paths:
            blob = member_area(path)
            offset = 0
            while offset < len(blob):
                header = blob[offset:offset + BLOCK]
                name = header[:100].split(b"\0")[0].decode()
                size = parse_size(header)
                span = BLOCK + ((size + BLOCK - 1) // BLOCK) * BLOCK
                if name not in seen:
                    seen.add(name)
                    out.write(blob[offset:offset + span])
                    written += 1
                offset += span
        out.write(b"\0" * BLOCK * 2)
    return written


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--verify")
    ap.add_argument("packages", nargs="+")
    args = ap.parse_args()

    out_path = args.out or "concatenated.tar"
    written = concat(args.packages, out_path)
    print(f"{len(args.packages)} packages -> {out_path}: {written} tiles, "
          f"{os.path.getsize(out_path) / 2**20:.1f} MB")

    # A real tar library must accept the result, or Valhalla's header scan will not either.
    with tarfile.open(out_path, "r") as t:
        members = [m for m in t.getmembers() if m.isfile()]
    print(f"readable as a tar: {len(members)} members")

    if not args.verify:
        return
    with tarfile.open(args.verify, "r") as original, tarfile.open(out_path, "r") as rebuilt:
        want = {m.name: m for m in original.getmembers()
                if m.isfile() and m.name.endswith(".gph")}
        got = {m.name: m for m in rebuilt.getmembers() if m.isfile()}
        missing = sorted(set(want) - set(got))
        extra = sorted(set(got) - set(want))
        print(f"tiles: original {len(want)}, rebuilt {len(got)}, "
              f"missing {len(missing)}, extra {len(extra)}")
        mismatched = [n for n in sorted(set(want) & set(got))
                      if original.extractfile(want[n]).read() != rebuilt.extractfile(got[n]).read()]
        print(f"byte-identical tiles: {len(want) - len(mismatched)}/{len(want)}")
        ok = not missing and not extra and not mismatched
        print("VERDICT:", "IDENTICAL" if ok else "MISMATCH")
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
