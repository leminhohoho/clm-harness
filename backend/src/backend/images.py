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
        fmt = im.format
        out = ImageOps.exif_transpose(im)
        changed = out is not im or getattr(im, "n_frames", 1) > 1
        if max(out.size) > MAX_SIDE:
            out.thumbnail((MAX_SIDE, MAX_SIDE))
            changed = True
        if changed:
            out.load()
    if changed:
        out.save(path, fmt, **({"quality": 90} if fmt in ("JPEG", "WEBP") else {}))
    ok.touch()


def normalize_markers(marks: list[str], base: Path) -> None:
    for m in marks:
        try:
            normalize(Path(base) / MARKER.match(m)[1])
        except OSError:
            pass  # unreadable image: parts() / tokens() handle it softly


def _data_url(p: Path) -> str:
    data = p.read_bytes()
    return f"data:{_MIME[image_ext(data[:16]) or 'png']};base64,{base64.b64encode(data).decode()}"


def parts(content: str, base: Path) -> str | list[dict]:
    """Plain string without markers; else text/image_url parts in text order. Missing file → text note."""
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
        try:
            url = _data_url(p)
        except OSError:
            text.append(f"[image missing: {m[1]}]")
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


def estimate(content: str, base: Path) -> int:
    n = 0
    for m in MARKER.finditer(content):
        p = Path(base) / m[1]
        try:
            n += _cost(str(p), p.stat().st_mtime_ns)
        except OSError:
            pass
    return n
