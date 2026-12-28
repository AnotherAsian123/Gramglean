"""Gallery thumbnails: small WebP copies of downloaded photos.

A decoded 1080x1350 photo costs the browser ~6 MB of RAM however small it is
drawn, so the gallery rows and the carousel's side images use these instead
(~40 KB on disk each, under CONFIG_DIR/thumbs). They are made on first
request and removed when the photo is deleted.
"""
from __future__ import annotations

import logging
import os
import tempfile
import threading
from pathlib import Path
from typing import Optional

from . import config

log = logging.getLogger(__name__)

SIZE = 512  # longest side, px — sharp at 2x for the ~250 px tiles
QUALITY = 78

# Scrolling into new photos asks for many thumbnails at once; each one being
# made holds a decoded bitmap plus the WebP encoder's buffers. Two at a time
# keeps that burst small, and the rest wait their turn.
_making = threading.BoundedSemaphore(2)


def path_for(media_id: int) -> Path:
    return config.THUMBS_DIR / f"{media_id}.webp"


def get_or_create(media_id: int, source: Path) -> Optional[Path]:
    """Path of the thumbnail, creating it if needed; None if the source
    can't be read as an image (the caller then serves the original)."""
    thumb = path_for(media_id)
    if thumb.exists():
        return thumb
    with _making:
        if thumb.exists():  # another request made it while this one waited
            return thumb
        return _create(media_id, source, thumb)


def _create(media_id: int, source: Path, thumb: Path) -> Optional[Path]:
    # Pillow is imported on the first thumbnail made, not at startup (~5 MB).
    from PIL import Image, ImageOps

    try:
        with Image.open(source) as im:
            # JPEG: decode straight at a reduced scale (DCT scaling), so the
            # server never holds the full-size bitmap in memory.
            im.draft("RGB", (SIZE, SIZE))
            im = ImageOps.exif_transpose(im)
            im.thumbnail((SIZE, SIZE), Image.Resampling.LANCZOS)
            if im.mode not in ("RGB", "RGBA"):
                im = im.convert("RGB")
            config.THUMBS_DIR.mkdir(parents=True, exist_ok=True)
            # Write to a temp file and rename, so a half-written thumbnail is
            # never served when several requests race for the same photo.
            fd, tmp = tempfile.mkstemp(dir=config.THUMBS_DIR, suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as fh:
                    im.save(fh, "WEBP", quality=QUALITY, method=4)
                os.replace(tmp, thumb)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        log.warning("Thumbnail for media %d from %s failed (%s: %s); serving original",
                    media_id, source, type(exc).__name__, exc)
        return None
    return thumb


def remove(media_id: int) -> None:
    path_for(media_id).unlink(missing_ok=True)
