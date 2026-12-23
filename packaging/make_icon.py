"""Regenerate assets/app.ico from the supplied assets/logo.png emblem.

The logo is a wide wordmark; an application icon needs the square folder
emblem on the left. This script crops that emblem (by its alpha bounding
box), places the white artwork on the black background it was designed
against, and writes a multi-size Windows icon.

The submitted assets/logo.png itself is never modified. Pillow is only
needed to regenerate the icon, not at runtime or in release builds (they
use the committed .ico):

    python -m pip install pillow
    python packaging/make_icon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "assets" / "logo.png"
TARGET = ROOT / "assets" / "app.ico"

EMBLEM_FRACTION = 0.35  # emblem occupies roughly the left third of the wordmark
CANVAS = 512
PADDING = 36


def main() -> None:
    logo = Image.open(SOURCE).convert("RGBA")
    width, height = logo.size
    alpha = logo.getchannel("A")
    left_alpha = alpha.crop((0, 0, int(width * EMBLEM_FRACTION), height))
    bbox = left_alpha.getbbox()
    if bbox is None:
        raise SystemExit(f"No artwork found in {SOURCE}")
    emblem = logo.crop((bbox[0], bbox[1], bbox[2], bbox[3]))

    # White artwork on black, matching the logo's own presentation.
    artwork = Image.new("RGBA", emblem.size, (0, 0, 0, 255))
    artwork.alpha_composite(emblem)
    scale = min((CANVAS - 2 * PADDING) / artwork.width, (CANVAS - 2 * PADDING) / artwork.height)
    resized = artwork.resize(
        (max(1, round(artwork.width * scale)), max(1, round(artwork.height * scale))),
        Image.LANCZOS,
    )
    canvas = Image.new("RGBA", (CANVAS, CANVAS), (0, 0, 0, 255))
    canvas.alpha_composite(resized, ((CANVAS - resized.width) // 2, (CANVAS - resized.height) // 2))
    canvas.convert("RGB").save(
        TARGET,
        format="ICO",
        sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (40, 40), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    print(f"Wrote {TARGET} ({TARGET.stat().st_size} bytes) from emblem {bbox}")


if __name__ == "__main__":
    main()
