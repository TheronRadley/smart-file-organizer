"""Write a SHA256SUMS.txt for release artifacts.

Hashes must be taken after signing, because signing changes the bytes:

    python scripts/make_checksums.py --output dist/SHA256SUMS.txt dist/*.exe dist/*.zip

Users verify with ``certutil -hashfile <file> SHA256`` on Windows or
``shasum -a 256 -c SHA256SUMS.txt`` elsewhere.
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksums(files: list[Path], output: Path) -> Path:
    lines = []
    for path in files:
        if not path.is_file():
            raise SystemExit(f"Cannot checksum missing file: {path}")
        lines.append(f"{sha256_file(path)}  {path.name}")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--output", type=Path, default=Path("SHA256SUMS.txt"))
    args = parser.parse_args(argv)
    written = write_checksums(args.files, args.output)
    print(f"Wrote {written} ({len(args.files)} file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
