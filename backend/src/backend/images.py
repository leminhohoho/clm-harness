"""Image marker lines (`[[IMAGE .harness/images/<file>]]`): normalize, expand to model parts, estimate tokens."""

import base64
import math
import re
from functools import lru_cache
from pathlib import Path

from harness import image_ext
from PIL import Image, ImageOps

MARKER = re.compile(r"^\[\[IMAGE (\.harness/images/[^/\]\s]+)\]\]$", re.M)
MAX_SIDE, CAP = 1568, 1600
_MIME = {"png": "image/png", "jpg": "image/jpeg", "gif": "image/gif", "webp": "image/webp"}


def split(log: str) -> tuple[str, list[str]]:
    """(log without marker lines, marker lines in order)."""
    marks = [m[0] for m in MARKER.finditer(log)]
    return re.sub(r"^\[\[IMAGE \.harness/images/[^/\]\s]+\]\]$\n?", "", log, flags=re.M), marks


def normalize(path: Path) -> None:
    """In place: EXIF orientation, first GIF frame, long side ≤ MAX_SIDE. Sidecar `.<name>.ok` = done."""
    path = Path(path)
    ok = path.with_name(f".{path.name}.ok")
    if ok.exists() or not path.exists():
        return
    with Image.open(path) as im:
        im.load()  # full decode: unreadable images raise here, before they are ever sent
        fmt, frames = im.format, getattr(im, "n_frames", 1)
        rotated = im.getexif().get(0x0112, 1) != 1
        changed = rotated or frames > 1 or max(im.size) > MAX_SIDE
        if changed:
            out = ImageOps.exif_transpose(im) if rotated else im.copy()
            out.thumbnail((MAX_SIDE, MAX_SIDE))
    if changed:
        out.save(path, fmt, **({"quality": 90} if fmt in ("JPEG", "WEBP") else {}))
    ok.touch()


def _data_url(p: Path) -> str:
    data = p.read_bytes()
    return f"data:{_MIME[image_ext(data[:16]) or 'png']};base64,{base64.b64encode(data).decode()}"


def parts(content: str, base: Path) -> str | list[dict]:
    """Plain string without markers; else text/image_url parts in text order. An image is normalized before it is
    first sent; a missing or unreadable one becomes a text note."""
    if not MARKER.search(content):
        return content
    out: list[dict] = []
    text: list[str] = []

    def flush():
        if t := "\n".join(text).strip("\n"):
            out.append({"type": "text", "text": t})
        text.clear()

    for line in content.split("\n"):
        m = MARKER.fullmatch(line)
        p = Path(base) / m[1] if m else None
        if p is None:
            text.append(line)
            continue
        if not p.exists():
            text.append(f"[image missing: {m[1]}]")
            continue
        try:
            normalize(p)
            url = _data_url(p)
        except Exception:  # noqa: BLE001 — bomb, garbage, truncated: never fail the model call
            text.append(f"[image unreadable: {m[1]}]")
            continue
        flush()
        out.append({"type": "image_url", "image_url": {"url": url}})
    flush()
    return out


@lru_cache(maxsize=4096)
def _cost(path: str, mtime: int) -> int:
    with Image.open(path) as im:  # lazy: reads the header only
        w, h = im.size
    return min(CAP, math.ceil(w * h / 750))


_TURN_OR_MARK = re.compile(r"^(?:\[\[CTX_TURN \d+ role=(\w+)\]\]|" + MARKER.pattern[1:-1] + "$)", re.M)


def estimate(content: str, base: Path) -> int:
    """Image tokens for markers outside assistant turns (those stay text). Unreadable images count 0."""
    n, role = 0, None
    for m in _TURN_OR_MARK.finditer(content):
        if m[1]:
            role = m[1]
            continue
        if role == "assistant":
            continue
        p = Path(base) / m[2]
        try:
            n += _cost(str(p), p.stat().st_mtime_ns)
        except Exception:  # noqa: BLE001
            pass
    return n
