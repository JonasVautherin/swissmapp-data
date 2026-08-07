"""Build and merge the manifest the app reads to discover downloadable packages.

Each build job emits a fragment describing only its own dataset. The manifest job overlays
those fragments onto the previously published manifest, so a dispatch that builds only one
dataset leaves the others' entries intact — which is what makes the per-dataset checkboxes
safe. Assets live in per-dataset releases; the manifest itself is republished under a fixed
tag so the app has one permanently stable URL.

Usage:
  manifest.py describe --dataset maps --source-version "<etag or date>" --base-url URL
                       --package file=X,id=Y,label=Z[,key=value...] ...   > fragment.json
  manifest.py merge --previous prev.json --fragments DIR --out manifest.json
"""

import argparse
import datetime
import glob
import hashlib
import json
import os
import sys

SCHEMA = 1


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_package(spec, base_url):
    fields = {}
    for part in spec.split(","):
        key, _, value = part.partition("=")
        if not _:
            raise SystemExit(f"package field '{part}' is not key=value")
        fields[key.strip()] = value.strip()
    path = fields.pop("file", None)
    if not path:
        raise SystemExit(f"package '{spec}' has no file=")
    if not os.path.exists(path):
        raise SystemExit(f"package file not found: {path}")
    name = os.path.basename(path)
    return {
        **fields,
        "file": name,
        "url": f"{base_url.rstrip('/')}/{name}",
        "bytes": os.path.getsize(path),
        "sha256": sha256(path),
    }


def cmd_describe(args):
    extra = {}
    for field in args.field:
        key, _, value = field.partition("=")
        if not _:
            raise SystemExit(f"field '{field}' is not key=value")
        extra[key.strip()] = value.strip()
    for field in args.field_json:
        key, _, path = field.partition("=")
        if not _:
            raise SystemExit(f"field '{field}' is not key=path")
        with open(path.strip(), encoding="utf8") as f:
            extra[key.strip()] = json.load(f)
    for field in args.field_bool:
        key, _, value = field.partition("=")
        if value.strip() not in ("true", "false"):
            raise SystemExit(f"field '{field}' is not key=true|false")
        extra[key.strip()] = value.strip() == "true"
    fragment = {
        args.dataset: {
            "source_version": args.source_version,
            "built": datetime.datetime.now(datetime.timezone.utc)
                .strftime("%Y-%m-%dT%H:%M:%SZ"),
            **extra,
            "packages": [parse_package(p, args.base_url) for p in args.package],
        }
    }
    json.dump(fragment, sys.stdout, indent=2, ensure_ascii=False)
    print()


def cmd_merge(args):
    manifest = {"schema": SCHEMA, "datasets": {}}
    previous = {}
    if args.previous and os.path.exists(args.previous):
        try:
            previous = json.load(open(args.previous, encoding="utf8"))
            manifest["datasets"] = previous.get("datasets", {})
        except (json.JSONDecodeError, OSError) as e:
            print(f"warning: ignoring unreadable previous manifest ({e})", file=sys.stderr)

    # Region outlines sit outside `datasets` because they are the shared vocabulary the datasets
    # key by, not a dataset of their own. Carried over when this run did not recompute them, so a
    # merge that only republishes the previous manifest does not drop them.
    if args.regions:
        manifest["regions"] = json.load(open(args.regions, encoding="utf8"))
    elif "regions" in previous:
        manifest["regions"] = previous["regions"]

    for path in sorted(glob.glob(os.path.join(args.fragments, "**/*.json"), recursive=True)):
        fragment = json.load(open(path, encoding="utf8"))
        for dataset, body in fragment.items():
            manifest["datasets"][dataset] = body
            print(f"  {dataset}: {len(body.get('packages', []))} packages "
                  f"from {os.path.basename(path)}", file=sys.stderr)

    manifest["generated"] = datetime.datetime.now(datetime.timezone.utc) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(args.out, "w", encoding="utf8") as f:
        f.write(_dump(manifest))
        f.write("\n")
    print(f"wrote {args.out} with datasets: {sorted(manifest['datasets'])}", file=sys.stderr)


def _dump(manifest):
    """Indented, except for the region rings — indenting those triples the file for nothing."""
    rings = {}
    for region in manifest.get("regions", []):
        token = f"__rings_{len(rings)}__"
        rings[token] = json.dumps(region["rings"], separators=(",", ":"))
        region = dict(region, rings=token)
        manifest["regions"][len(rings) - 1] = region
    text = json.dumps(manifest, indent=2, ensure_ascii=False)
    for token, compact in rings.items():
        text = text.replace(f'"{token}"', compact)
    return text


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("describe")
    d.add_argument("--dataset", required=True)
    d.add_argument("--source-version", required=True,
                   help="upstream version this build came from; the app's staleness signal")
    d.add_argument("--base-url", required=True, help="release download base URL")
    d.add_argument("--package", action="append", default=[], required=True)
    d.add_argument("--field", action="append", default=[], metavar="KEY=VALUE",
                   help="extra dataset-level fact, e.g. builder=valhalla-3.7.0")
    d.add_argument("--field-json", action="append", default=[], metavar="KEY=PATH",
                   help="extra dataset-level fact read from a JSON file, for values that would "
                        "not survive being substituted into a shell command")
    d.add_argument("--field-bool", action="append", default=[], metavar="KEY=true|false",
                   help="extra dataset-level fact emitted as a JSON boolean rather than a string")
    d.set_defaults(func=cmd_describe)

    m = sub.add_parser("merge")
    m.add_argument("--previous")
    m.add_argument("--fragments", required=True)
    m.add_argument("--regions", help="region outlines from regions.py, published as-is")
    m.add_argument("--out", required=True)
    m.set_defaults(func=cmd_merge)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
