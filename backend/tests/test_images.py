import base64

from PIL import Image

from backend import images
from backend.context import tokens


def img(path, size, fmt="PNG", color="red", **kw):
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, fmt, **kw)
    return path


def test_normalize_downscales_long_side_keeps_format(tmp_path):
    p = img(tmp_path / ".harness/images/1.jpg", (4000, 1000), "JPEG")
    images.normalize(p)
    with Image.open(p) as im:
        assert im.size == (1568, 392) and im.format == "JPEG"
    mtime = p.stat().st_mtime_ns
    images.normalize(p)  # idempotent: not reprocessed
    assert p.stat().st_mtime_ns == mtime


def test_normalize_small_image_untouched_and_gif_flattened(tmp_path):
    p = img(tmp_path / "2.png", (10, 20))
    data = p.read_bytes()
    images.normalize(p)
    assert p.read_bytes() == data
    g = tmp_path / "3.gif"
    frames = [Image.new("RGB", (3000, 30), c) for c in ("red", "blue")]
    frames[0].save(g, "GIF", save_all=True, append_images=frames[1:])
    images.normalize(g)
    with Image.open(g) as im:
        assert im.format == "GIF" and im.size == (1568, 16) and getattr(im, "n_frames", 1) == 1


def test_normalize_applies_exif_orientation(tmp_path):
    exif = Image.Exif()
    exif[0x0112] = 6  # rotate 90°
    p = img(tmp_path / "4.jpg", (40, 10), "JPEG", exif=exif)
    images.normalize(p)
    with Image.open(p) as im:
        assert im.size == (10, 40)


def test_parts_plain_string_without_markers(tmp_path):
    assert images.parts("hello\n[[IMAGE other/x.png]]", tmp_path) == "hello\n[[IMAGE other/x.png]]"


def test_parts_interleaves_text_and_images_and_soft_fails_missing(tmp_path):
    p = img(tmp_path / ".harness/images/1.png", (4, 4))
    content = "before\n[[IMAGE .harness/images/1.png]]\nmid\n[[IMAGE .harness/images/9.png]]\nafter"
    out = images.parts(content, tmp_path)
    assert [x["type"] for x in out] == ["text", "image_url", "text"]
    assert out[0]["text"] == "before"
    url = out[1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == p.read_bytes()
    assert out[2]["text"] == "mid\n[image missing: .harness/images/9.png]\nafter"


def test_parts_mime_from_magic_bytes(tmp_path):
    p = tmp_path / ".harness/images/1.png"
    img(p, (4, 4), "JPEG")  # wrong extension
    out = images.parts("[[IMAGE .harness/images/1.png]]", tmp_path)
    assert out[0]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_tokens_add_image_estimate(tmp_path):
    img(tmp_path / ".harness/images/1.png", (300, 100))  # 30000/750 = 40
    img(tmp_path / ".harness/images/2.png", (1568, 1568))  # capped 1600
    text = "[[IMAGE .harness/images/1.png]]\n[[IMAGE .harness/images/2.png]]\n[[IMAGE .harness/images/3.png]]"
    assert tokens(text, tmp_path) == len(text) // 4 + 40 + 1600
    assert tokens(text) == len(text) // 4


def test_split_markers():
    log = "a\n[[IMAGE .harness/images/1.png]]\nb\n  [[IMAGE .harness/images/2.png]]\n"
    rest, marks = images.split(log)
    assert marks == ["[[IMAGE .harness/images/1.png]]"]
    assert rest == "a\nb\n  [[IMAGE .harness/images/2.png]]\n"


def test_unreadable_images_become_text_and_cost_nothing(tmp_path, monkeypatch):
    img(tmp_path / ".harness/images/1.png", (20, 20))
    (tmp_path / ".harness/images/2.png").write_bytes(b"\x89PNG\r\n\x1a\n garbage")
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    text = "[[IMAGE .harness/images/1.png]]\n[[IMAGE .harness/images/2.png]]"
    assert images.parts(text, tmp_path) == [{"type": "text", "text": "[image unreadable: .harness/images/1.png]\n"
                                                                   "[image unreadable: .harness/images/2.png]"}]
    assert tokens(text, tmp_path) == len(text) // 4


def test_parts_normalizes_before_sending(tmp_path):
    p = img(tmp_path / ".harness/images/1.png", (3000, 100))
    images.parts("[[IMAGE .harness/images/1.png]]", tmp_path)
    with Image.open(p) as im:
        assert im.size == (1568, 52)


def test_jpeg_without_rotation_not_reencoded(tmp_path):
    p = img(tmp_path / "1.jpg", (40, 10), "JPEG")
    data = p.read_bytes()
    images.normalize(p)
    assert p.read_bytes() == data


def test_tokens_ignore_markers_in_assistant_turns(tmp_path):
    from backend.context import Msg, render
    img(tmp_path / ".harness/images/1.png", (300, 100))
    m = "[[IMAGE .harness/images/1.png]]"
    text = render([Msg("user", m), Msg("assistant", m), Msg("tool", m)])
    assert tokens(text, tmp_path) == len(text) // 4 + 80
