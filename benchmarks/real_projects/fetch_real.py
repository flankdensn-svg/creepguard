"""Verify pinned .epro2 archives offline or fetch only missing files (stdlib)."""

import argparse
import hashlib
import json
import os
import sys
import tempfile
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parent


def check(item, cache, verify_only):
    name = item["filename"]
    size = item["size_bytes"]
    if (Path(name).name != name or not name.endswith(".epro2") or size <= 0
            or not item["url"].startswith("https://raw.githubusercontent.com/")):
        raise ValueError("invalid manifest entry")
    path = cache / name
    if path.is_symlink() or cache.is_symlink():
        raise ValueError("unexpected symlink")
    missing = not path.exists()
    if missing and verify_only:
        raise ValueError("missing from cache")
    if missing:
        with urlopen(item["url"], timeout=30) as response:
            data = response.read(size + 1)
    else:
        with path.open("rb") as stream:
            data = stream.read(size + 1)
    if len(data) != size:
        raise ValueError(f"size mismatch (expected {size} bytes)")
    digest = hashlib.sha256(data).hexdigest()
    if digest != item["sha256"]:
        raise ValueError(f"SHA-256 mismatch ({digest})")
    if missing:
        cache.mkdir(exist_ok=True)
        # Publish a complete, verified file without replacing a concurrent download.
        with tempfile.TemporaryDirectory(dir=cache) as tmp:
            staged = Path(tmp) / name
            staged.write_bytes(data)
            os.link(staged, path)
    print(f"OK {name} {size} bytes sha256={digest}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true",
                        help="read cached files only, without network or writes")
    args = parser.parse_args(argv)
    manifest = json.loads((ROOT / "MANIFEST.json").read_bytes())
    errors = 0
    for item in manifest["projects"]:
        try:
            check(item, ROOT / "cache", args.verify_only)
        except (OSError, HTTPException, ValueError) as exc:
            print(f"ERROR {item['filename']}: {exc}", file=sys.stderr)
            errors += 1
    return int(errors != 0)


if __name__ == "__main__":
    sys.exit(main())
