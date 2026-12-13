from io import BytesIO

from PIL import Image
import pytest

from mooncord import graphs
from mooncord.webcam import _transform


def size(data: bytes) -> tuple[int, int]:
    with Image.open(BytesIO(data)) as image:
        return image.size


@pytest.fixture(autouse=True)
def balanced():
    yield
    graphs.configure({})


STORE = {"extruder": {"temperatures": [20, 80, 150, 210, 215], "targets": [0, 215, 215, 215, 215],
                      "powers": [0, 1, 1, 0.6, 0.4]}}
OBJECTS = [{"name": "part_1", "polygon": [[10, 10], [60, 10], [60, 40], [10, 40]]},
           {"name": "part_2", "polygon": [[100, 100], [150, 100], [125, 160]]}]


def drawings() -> list[bytes]:
    return [
        graphs.temperature_history(STORE, ["extruder"], {"extruder": {"color": "ff0000"}}, {}),
        graphs.history_donut({"completed": 3, "cancelled": 1}, {}),
        graphs.exclude_map(OBJECTS, ["part_2"], "part_1", None, [0, 0], [235, 235], {}),
        graphs.ring_chart([(0.4, "2196f3"), (0.8, "f44336")]),
        graphs.gauge(75, "speed", "Speed"),
    ]


def test_every_graph_quality_gives_the_same_sizes():
    sizes = {}
    for quality in graphs.QUALITIES:
        graphs.configure({"graph_quality": quality})
        assert graphs.quality == quality
        sizes[quality] = [size(data) for data in drawings()]
    assert sizes["fast"] == sizes["balanced"] == sizes["smooth"]
    graphs.configure({"graph_quality": "ultra"})
    assert graphs.quality == "balanced"  # unknown: the default


def jpeg(width: int, height: int) -> bytes:
    output = BytesIO()
    Image.new("RGB", (width, height), (40, 120, 200)).save(output, format="JPEG", quality=95)
    return output.getvalue()


def test_the_webcam_picture_is_made_smaller_only_when_asked_and_needed():
    picture = jpeg(1920, 1080)
    assert _transform(picture, {}, {}) is picture  # nothing to do: as the webcam sent it
    assert _transform(picture, {}, {"max_width": "2560"}) is picture  # narrow enough already
    small = _transform(picture, {}, {"max_width": "640", "quality": "50"})
    assert size(small) == (640, 360) and len(small) < len(picture)
    turned = _transform(picture, {"rotation": 90}, {"max_width": "640"})
    assert size(turned) == (640, 1138)  # turned first, then made smaller
    assert size(_transform(picture, {"flip_horizontal": "true"}, {})) == (1920, 1080)


def test_the_none_renderer_gives_an_empty_pixel_without_asking_the_webcam():
    import asyncio
    from unittest.mock import AsyncMock, patch
    from mooncord.webcam import EMPTY_PIXEL, Webcams

    picture = jpeg(1920, 1080)
    webcams = Webcams(None, {"snapshot": {"backend": "none", "enable_before_snapshot_commands": "true",
                                          "before_snapshot_commands": ["gcode: LIGHT_ON"]}})
    webcams.entries = {"cam": {"name": "cam", "snapshot_url": "http://cam/snapshot", "rotation": 90}}
    webcams.active = "cam"
    fetch, tasks = AsyncMock(return_value=picture), AsyncMock()
    with patch.object(Webcams, "_fetch", fetch), patch.object(Webcams, "_run_tasks", tasks):
        assert asyncio.run(webcams.capture()) == EMPTY_PIXEL
        assert not fetch.called and not tasks.called  # the webcam is not asked, the light stays off
        with Image.open(BytesIO(EMPTY_PIXEL)) as pixel:
            assert pixel.size == (1, 1) and pixel.getpixel((0, 0))[3] == 0
        webcams.snapshot["backend"] = "pillow"  # chosen on the page: the next picture uses it
        assert size(asyncio.run(webcams.capture())) == (1080, 1920)
    assert Webcams(None, {"snapshot": {"backend": "sharp"}}).renderer == "pillow"

def corners(width: int = 1280, height: int = 720) -> bytes:
    """A picture with a different colour in each quarter, so turning and mirroring show."""
    image = Image.new("RGB", (width, height))
    for box, colour in (((0, 0), (255, 0, 0)), ((1, 0), (0, 255, 0)), ((0, 1), (0, 0, 255)), ((1, 1), (255, 255, 0))):
        x, y = box
        image.paste(colour, (x * width // 2, y * height // 2, (x + 1) * width // 2, (y + 1) * height // 2))
    output = BytesIO()
    image.save(output, format="JPEG", quality=95)
    return output.getvalue()


def quarters(data: bytes) -> list[tuple[int, int, int]]:
    """The colour in the middle of each quarter, rounded, top left first."""
    with Image.open(BytesIO(data)) as image:
        image = image.convert("RGB")
        w, h = image.size
        return [tuple(round(c / 255) * 255 for c in image.getpixel((x * w // 4, y * h // 4))) for y in (1, 3) for x in (1, 3)]


CAM = {"name": "cam", "rotation": 90, "flip_horizontal": "true"}
SNAPSHOT = {"max_width": "360", "quality": "80"}


def rendered(renderer: str, tmp_path, monkeypatch, program: str | None = None) -> tuple[bytes, str]:
    import asyncio
    from mooncord import webcam
    from mooncord.webcam import Webcams

    if program is not None or renderer in webcam.PROGRAMS:
        monkeypatch.setattr(webcam.shutil, "which", lambda name: program)
    webcams = Webcams(None, {"snapshot": {**SNAPSHOT, "backend": renderer}})
    data = asyncio.run(webcams.render(corners(), CAM))
    return data, webcams.last_renderer


def gm_stand_in(tmp_path, script: str) -> str:
    path = tmp_path / "gm"
    path.write_text(f"#!/bin/sh\n{script}\n")
    path.chmod(0o755)
    return str(path)


def test_pillow_turns_clockwise_after_mirroring(tmp_path, monkeypatch):
    data, used = rendered("pillow", tmp_path, monkeypatch)
    assert used == "pillow" and size(data) == (360, 640)
    # mirrored: green|red / yellow|blue; then a quarter turn clockwise: yellow|green / blue|red
    assert quarters(data) == [(255, 255, 0), (0, 255, 0), (0, 0, 255), (255, 0, 0)]


@pytest.mark.skipif(not __import__("shutil").which("ffmpeg"), reason="ffmpeg is not installed")
def test_ffmpeg_renders_like_pillow(tmp_path, monkeypatch):
    import shutil
    data, used = rendered("ffmpeg", tmp_path, monkeypatch, shutil.which("ffmpeg"))
    assert used == "ffmpeg" and size(data) == (360, 640)
    assert quarters(data) == quarters(rendered("pillow", tmp_path, monkeypatch)[0])


@pytest.mark.skipif(not __import__("shutil").which("magick"), reason="ImageMagick (the stand-in for gm) is not installed")
def test_graphicsmagick_renders_like_pillow(tmp_path, monkeypatch):
    # GraphicsMagick takes the same options here; ImageMagick stands in for it: "gm convert …" → "magick …".
    data, used = rendered("graphicsmagick", tmp_path, monkeypatch, gm_stand_in(tmp_path, 'shift\nexec magick "$@"'))
    assert used == "graphicsmagick" and size(data) == (360, 640)
    assert quarters(data) == quarters(rendered("pillow", tmp_path, monkeypatch)[0])


def test_a_missing_or_failing_program_falls_back_to_pillow(tmp_path, monkeypatch):
    data, used = rendered("graphicsmagick", tmp_path, monkeypatch, None)
    assert used == "pillow (gm is not installed)" and size(data) == (360, 640)
    data, used = rendered("graphicsmagick", tmp_path, monkeypatch, gm_stand_in(tmp_path, 'echo "gm: no JPEG support" >&2\nexit 1'))
    assert used == "pillow (graphicsmagick failed: gm: no JPEG support)" and size(data) == (360, 640)


def test_nothing_to_do_leaves_the_picture_alone(tmp_path, monkeypatch):
    import asyncio
    from mooncord.webcam import Webcams

    picture = corners(320, 180)
    for renderer in ("ffmpeg", "graphicsmagick", "pillow"):
        webcams = Webcams(None, {"snapshot": {"backend": renderer, "max_width": "640"}})
        assert asyncio.run(webcams.render(picture, {"name": "cam"})) is picture
        assert webcams.last_renderer.startswith("untouched")
