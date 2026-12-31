"""Build the MIT CreepGuard companion with the Python standard library."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zipfile
import zlib

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions" / "creepguard-eext"
sys.path.insert(0, str(ROOT / "src"))
try:
    from creepguard import __version__
finally:
    sys.path.pop(0)

DEFAULT_OUT = ROOT / "dist" / f"creepguard-companion-{__version__}.eext"


def _logo_png() -> bytes:
    """Draw two copper pads, an air gap and a surface detour around a slot."""
    def color(x, y):
        dx = abs(x - 64)
        if max(dx - 40, 0) ** 2 + max(abs(y - 64) - 40, 0) ** 2 > 24 ** 2:
            return (0, 0, 0, 0)
        pad = (dx - 37) ** 2 + (y - 75) ** 2
        if pad <= 7 ** 2:
            return (14, 44, 57, 255)
        if pad <= 14 ** 2 or (dx >= 37 and abs(y - 75) < 4):
            return (255, 195, 82, 255)
        if dx ** 2 + max(abs(y - 75) - 21, 0) ** 2 <= 8 ** 2:
            return (237, 249, 250, 255)
        if y <= 75 and 33 ** 2 <= dx ** 2 + min(y - 63, 0) ** 2 <= 41 ** 2:
            return (63, 228, 190, 255)
        if abs(y - 75) < 3 and 12 <= dx <= 23:
            return (100, 185, 255, 255)
        return (12, 38 + int(y / 9), 52 + int(y / 9), 255)

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = bytearray()
    for y in range(128):
        rows.append(0)  # PNG filter type 0
        for x in range(128):
            samples = [color(x + u, y + v) for u in (0.25, 0.75) for v in (0.25, 0.75)]
            rows.extend(sum(channel) // 4 for channel in zip(*samples))
    header = struct.pack(">IIBBBBB", 128, 128, 8, 6, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


def _validate(manifest, script):
    if manifest.get("name") != "creepguard-companion" or manifest.get("entry") != "./dist/index":
        raise ValueError("Invalid extension name or entry")
    uuid = manifest.get("uuid")
    if not isinstance(uuid, str) or len(uuid) != 32 or any(c not in "0123456789abcdef" for c in uuid):
        raise ValueError("Expected a lowercase 32-digit hexadecimal uuid")
    if manifest.get("version") != __version__:
        raise ValueError(f"Expected CreepGuard {__version__}")
    menus = manifest.get("headerMenus", {}).get("pcb")
    if not isinstance(menus, list) or len(menus) != 1 or not menus[0].get("menuItems"):
        raise ValueError("Missing headerMenus.pcb menu")
    for item in menus[0]["menuItems"]:
        name = item.get("registerFn")
        if not name or f"function {name}(" not in script:
            raise ValueError(f"Missing registerFn in dist/index.js: {name}")


def build_eext(out_path: Path, *, regen_logo=False) -> Path:
    """Generate the ignored entry point and pack only the six distributable files."""
    out_path = Path(out_path)
    if out_path.resolve().suffix.lower() in {".epcb2", ".eprj3", ".toml"}:
        raise ValueError("Refusing to overwrite project files")

    def read(name):
        # Normalize Windows checkouts to LF for reproducible package bytes.
        return (EXTENSION / name).read_text(encoding="utf-8")

    manifest = read("extension.json")
    script = read("index.js")
    _validate(json.loads(manifest), script)
    entry = EXTENSION / "dist/index.js"
    entry.parent.mkdir(exist_ok=True)
    entry.write_bytes(script.encode("utf-8"))

    # The iframe has its own JS context. Inline the same helpers so the host
    # needs no relative resource resolution and no network access to load it.
    panel = read("iframe/panel.html")
    reference = '<script src="../index.js"></script>'
    if panel.count(reference) != 1 or "</script" in script.lower():
        raise ValueError("Cannot embed the local panel script")
    if node := shutil.which("node"):
        subprocess.run([node, "--check", str(entry)], check=True)
        inline = panel.split("<script>", 1)[1].split("</script>", 1)[0]
        subprocess.run([node, "--check"], input=inline.encode("utf-8"), check=True)
    panel = panel.replace(reference, "<script>\n" + script + "</script>")
    logo = EXTENSION / "images/logo.png"
    if regen_logo or not logo.is_file():
        logo.parent.mkdir(exist_ok=True)
        logo.write_bytes(_logo_png())
    files = {
        "extension.json": manifest,
        "dist/index.js": script,
        "iframe/panel.html": panel,
        "images/logo.png": logo.read_bytes(),
        "LICENSE": read("LICENSE"),
        "README.md": read("README.md"),
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w") as package:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            package.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    return out_path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--regen-logo", action="store_true")
    args = parser.parse_args()
    path = build_eext(args.out, regen_logo=args.regen_logo)
    data = path.read_bytes()
    print(f"{path}  SHA-256={hashlib.sha256(data).hexdigest()}  {len(data)} bytes")


if __name__ == "__main__":
    main()
