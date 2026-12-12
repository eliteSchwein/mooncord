"""PNG charts for cards: temperature history, print history donut and the exclude-object map.

The TypeScript bot rendered these as SVG and converted them with sharp; here
they are drawn with Pillow. Colours come from the `[icon ...]` and
`[color ...]` sections of the config.
"""

from collections.abc import Callable
import functools
from io import BytesIO
import logging
import math
from math import ceil
import time

from PIL import Image, ImageDraw, ImageFont

from .config import ASSETS_DIR

logger = logging.getLogger(__name__)

FONT_PATH = ASSETS_DIR / "fonts" / "Arial.ttf"

# How smoothly graphs are drawn ([general] graph_quality): a graph is drawn this many times larger and then
# made small, which smooths its edges and costs time. "balanced" is how each graph was always drawn.
QUALITIES = ("fast", "balanced", "smooth")
quality = "balanced"


def configure(general: dict) -> None:
    global quality
    value = str(general.get("graph_quality", "balanced")).strip().lower()
    quality = value if value in QUALITIES else "balanced"


def _scale(balanced: int) -> int:
    """How much larger to draw a graph that is drawn `balanced` times larger by default."""
    if quality == "fast":
        return 1
    return max(balanced, 2) if quality == "smooth" else balanced


def _small(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return image if image.size == size else image.resize(size, Image.LANCZOS)
GRID = (172, 172, 172, 60)
LABEL = (128, 128, 128, 255)


def _logged(describe: Callable[..., str]):
    """Log each rendered graph: what it shows, its size and how long it took."""
    def decorate(render):
        @functools.wraps(render)
        def wrapper(*args, **kwargs):
            started = time.perf_counter()
            data = render(*args, **kwargs)
            took = (time.perf_counter() - started) * 1000
            if data is None:
                logger.info("Skipped the %s: no data", describe(*args, **kwargs))
            else:
                logger.info("Rendered the %s (%.1f KB in %.0f ms)", describe(*args, **kwargs), len(data) / 1000, took)
            return data
        return wrapper
    return decorate


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype(str(FONT_PATH), size)
    except OSError:
        return ImageFont.load_default(size)


def rgba(value: object, alpha: int = 255) -> tuple[int, int, int, int]:
    text = str(value or "").strip().lstrip("#")
    try:
        if len(text) == 8:
            return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16), int(text[6:8], 16)
        if len(text) == 6:
            return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16), alpha
    except ValueError:
        pass
    return 255, 255, 255, alpha


def _png(image: Image.Image) -> bytes:
    buffer = BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _numbers(values: object) -> list[float]:
    if not isinstance(values, list):
        return []
    return [float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0 for value in values]


@_logged(lambda store, sensors, *args, show_power=True, **kwargs:
         f"temperature graph for {sensors[0] if len(sensors) == 1 else f'{len(sensors)} sensors'}"
         + (" with power" if (args[2] if len(args) > 2 else show_power) else ""))
def temperature_history(
    store: dict, sensors: list[str], colors: dict[str, dict], labels: dict[str, str], show_power: bool = True,
) -> bytes | None:
    """Temperature lines, dashed target areas and heater power of Moonraker's temperature store."""
    series = []
    for sensor in sensors:
        data = store.get(sensor)
        if not isinstance(data, dict):
            continue
        temperatures = _numbers(data.get("temperatures"))
        if not temperatures:
            continue
        colour = colors.get(sensor, {}).get("color", "ffffff")
        powers = _numbers(data.get("powers")) if show_power else []
        series.append((sensor, temperatures, _numbers(data.get("targets")), powers, colour))
    if not series:
        return None

    samples = max(len(entry[1]) for entry in series)
    has_power = any(entry[3] for entry in series)
    peak = max([max(entry[1]) for entry in series] + [max(entry[2], default=0) for entry in series])
    top = max(50, ceil((peak + 10) / 50) * 50)

    s = _scale(1)
    left, right, upper, lower = 130 * s, (120 if has_power else 30) * s, 30 * s, 30 * s
    plot_width, plot_height = 1200 * s, 600 * s
    width, height = left + plot_width + right, upper + plot_height + lower
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image, "RGBA")
    label_font, axis_font = _font(32 * s), _font(28 * s)

    def y(value: float, maximum: float) -> float:
        return upper + plot_height - max(0.0, min(value, maximum)) / maximum * plot_height

    def x(index: int, count: int) -> float:
        return left + plot_width * (index + samples - count) / max(1, samples - 1)

    tick = 50 if top <= 400 else 100
    grid_lines: list = []
    for value in range(0, top + 1, tick):
        line_y = y(value, top)
        layer_line = [(left, line_y), (left + plot_width, line_y)]
        grid_lines.append(layer_line)
        draw.text((left - 12 * s, line_y), str(value), font=axis_font, fill=LABEL, anchor="rm")
    if has_power:
        for percent in range(0, 101, 25):
            draw.text((left + plot_width + 12 * s, y(percent / 100, 1.0)), str(percent), font=axis_font, fill=LABEL, anchor="lm")

    def layer(paint) -> None:
        # Pillow replaces pixels instead of blending translucent shapes, so every translucent
        # shape goes on its own layer; otherwise a target area would erase the lines below it.
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        paint(ImageDraw.Draw(overlay))
        image.alpha_composite(overlay)

    layer(lambda canvas: [canvas.line(line, fill=GRID, width=2 * s) for line in grid_lines])
    for _sensor, temperatures, targets, powers, colour in series:
        if targets and max(targets) > 0:
            points = [(x(index, len(targets)), y(value, top)) for index, value in enumerate(targets)]
            area = [(points[0][0], upper + plot_height), *points, (points[-1][0], upper + plot_height)]
            layer(lambda canvas, area=area, colour=colour: canvas.polygon(area, fill=rgba(colour, 24)))

            def dashes(canvas, points=points, colour=colour) -> None:
                for start in range(0, len(points) - 1, 8):
                    canvas.line(points[start:start + 5], fill=rgba(colour, 110), width=3 * s)

            layer(dashes)
        if powers and max(powers) > 0:
            points = [(x(index, len(powers)), y(value, 1.0)) for index, value in enumerate(powers)]
            layer(lambda canvas, points=points, colour=colour: canvas.line(points, fill=rgba(colour, 90), width=2 * s))
    # The temperature lines last, on top of every target area and power line.
    for _sensor, temperatures, _targets, _powers, colour in series:
        points = [(x(index, len(temperatures)), y(value, top)) for index, value in enumerate(temperatures)]
        draw.line(points, fill=rgba(colour), width=5 * s, joint="curve")

    # No legend: each sensor's colour is shown beside it on the card.
    vertical = Image.new("RGBA", (plot_height, 50 * s), (0, 0, 0, 0))
    ImageDraw.Draw(vertical).text((plot_height / 2, 25 * s), labels.get("temperature", "°C"),
                                  font=label_font, fill=LABEL, anchor="mm")
    image.alpha_composite(vertical.rotate(90, expand=True), (0, upper))
    if has_power:
        vertical = Image.new("RGBA", (plot_height, 50 * s), (0, 0, 0, 0))
        ImageDraw.Draw(vertical).text((plot_height / 2, 25 * s), labels.get("power", "%"),
                                      font=label_font, fill=LABEL, anchor="mm")
        image.alpha_composite(vertical.rotate(270, expand=True), (width - 50 * s, upper))
    return _png(_small(image, (width // s, height // s)))


@_logged(lambda stats, *args, **kwargs: f"history graph ({sum(c for c in stats.values() if c > 0)} jobs)")
def history_donut(stats: dict[str, int], colors: dict[str, str]) -> bytes | None:
    """A donut of print job results, one slice per status."""
    total = sum(count for count in stats.values() if count > 0)
    if total <= 0:
        return None
    size, ring, margin = 800, 200, 4  # fills its square: Discord shows it as a small thumbnail
    scale = _scale(2)
    image = Image.new("RGBA", (size * scale, size * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    box = [margin * scale, margin * scale, (size - margin) * scale, (size - margin) * scale]
    angle = -90.0
    # Most frequent first, clockwise from the top: the same order as the legend.
    for status, count in sorted(stats.items(), key=lambda item: -item[1]):
        if count <= 0:
            continue
        sweep = 360 * count / total
        draw.pieslice(box, angle, angle + sweep, fill=rgba(colors.get(status, "686d75")))
        angle += sweep
    inner = (margin + ring) * scale
    draw.ellipse([inner, inner, size * scale - inner, size * scale - inner], fill=(0, 0, 0, 0))
    image = _small(image, (size, size))
    draw = ImageDraw.Draw(image)
    draw.text((size / 2, size / 2), str(total), font=_font(170), fill=LABEL, anchor="mm")
    return _png(image)


@_logged(lambda objects, *args, **kwargs: f"exclude object map ({len(objects)} objects)")
def exclude_map(
    objects: list[dict], excluded: list[str], current: str | None, selected: str | None,
    axis_minimum: list | None, axis_maximum: list | None, colors: dict[str, str],
) -> bytes | None:
    """The bed seen from above with every object's outline coloured by its state."""
    polygons = [
        (obj["name"], [(float(point[0]), float(point[1])) for point in obj["polygon"]
                       if isinstance(point, list) and len(point) >= 2])
        for obj in objects
        if isinstance(obj, dict) and isinstance(obj.get("name"), str) and isinstance(obj.get("polygon"), list)
    ]
    polygons = [(name, points) for name, points in polygons if len(points) >= 3]
    if not polygons:
        return None
    min_x = float(axis_minimum[0]) if axis_minimum else min(x for _, points in polygons for x, _ in points)
    min_y = float(axis_minimum[1]) if axis_minimum else min(y for _, points in polygons for _, y in points)
    max_x = float(axis_maximum[0]) if axis_maximum else max(x for _, points in polygons for x, _ in points)
    max_y = float(axis_maximum[1]) if axis_maximum else max(y for _, points in polygons for _, y in points)
    span_x, span_y = max(1.0, max_x - min_x), max(1.0, max_y - min_y)
    s = _scale(1)
    size = 900
    scale = size * s / max(span_x, span_y)
    out_width, out_height = int(span_x * size / max(span_x, span_y)) + 40, int(span_y * size / max(span_x, span_y)) + 40
    width, height = out_width * s, out_height * s
    image = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle([0, 0, width - 1, height - 1], 24 * s, fill=rgba(colors.get("exclude_background", "3e4147")))
    border = rgba(colors.get("exclude_border", "000000"))
    font = _font(26 * s)
    for name, points in polygons:
        scaled = [(20 * s + (x - min_x) * scale, height - 20 * s - (y - min_y) * scale) for x, y in points]
        if name in excluded:
            fill = colors.get("exclude_excluded", "282a2e")
        elif name in (current, selected):
            fill = colors.get("exclude_active", "0099ff")
        else:
            fill = colors.get("exclude_inactive", "686d75")
        draw.polygon(scaled, fill=rgba(fill), outline=border, width=3 * s)
        if name == selected:
            center = (sum(x for x, _ in scaled) / len(scaled), sum(y for _, y in scaled) / len(scaled))
            draw.text(center, name[:30], font=font, fill=(255, 255, 255, 255), anchor="mm",
                      stroke_width=3 * s, stroke_fill=(0, 0, 0, 255))
    return _png(_small(image, (out_width, out_height)))


RING_TRACK = (128, 128, 128, 70)


@_logged(lambda rings, *args, **kwargs: f"usage ring chart ({len(rings)} rings)")
def ring_chart(rings: list[tuple[float | None, str]]) -> bytes | None:
    """Concentric usage rings like moondash's resources card: one ring per value, outermost first.

    Each ring is a grey track with the used fraction drawn clockwise from the top.
    """
    if not rings:
        return None
    size, scale = 144, max(2, _scale(4))  # shown twice as large: never drawn smaller than that
    image = Image.new("RGBA", (size * scale, size * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    count = len(rings)
    width = 10 if count <= 3 else max(5, int(30 / count))
    gap = width * 1.5
    centre = size / 2
    for index, (fraction, colour) in enumerate(rings):
        outer = centre - 2 - index * gap  # Pillow draws the stroke inwards from the box edge
        if outer - width <= 4:
            break
        box = [(centre - outer) * scale, (centre - outer) * scale, (centre + outer) * scale, (centre + outer) * scale]
        draw.arc(box, 0, 360, fill=RING_TRACK, width=width * scale)
        if fraction is not None and fraction > 0:
            sweep = 360 * min(1.0, fraction)
            draw.arc(box, -90, -90 + sweep, fill=rgba(colour), width=width * scale)
    return _png(_small(image, (size * 2, size * 2)))


GAUGE_ACCENT = (33, 150, 243, 255)  # moondash's accent
GAUGE_RED = (244, 106, 102, 255)
GAUGE_TICK = (150, 150, 150, 255)
GAUGE_MINOR = (150, 150, 150, 140)


@_logged(lambda value, kind="speed", *args, **kwargs: f"{kind} gauge ({value:g} %)")
def gauge(value: float, kind: str = "speed", caption: str = "") -> bytes:
    """A dial like moondash's: `speed` is its PercentGauge (0–500 %, red above 300 %), `flow` its
    RangeGauge (50–150 % around 100 %, red below 80 % and above 120 %)."""
    scale = _scale(4)
    width, height, cx, cy, radius = 320, 230, 160, 125, 109
    start, end = 150.0, 390.0
    image = Image.new("RGBA", (width * scale, height * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    if kind == "flow":
        minimum, maximum, nominal, low, high = 50.0, 150.0, 100.0, 80.0, 120.0

        def angle(percent: float) -> float:
            return start + (end - start) * min(1.0, max(0.0, (percent - minimum) / (maximum - minimum)))

        ticks = [minimum + index * 5 for index in range(21)]
        labels = [50, 75, 100, 125, 150]
        majors = {50.0, 75.0, 100.0, 125.0, 150.0}
        red = lambda tick: tick < low or tick > high  # noqa: E731
    else:
        red_from = 348.0

        def angle(percent: float) -> float:
            return (start + (red_from - start) * min(1.0, max(0.0, percent / 300))
                    + (end - red_from) * min(1.0, max(0.0, (percent - 300) / 200)))

        ticks = [index * 12.5 for index in range(25)] + [350.0, 400.0, 450.0, 500.0]
        labels = [0, 50, 100, 150, 200, 250, 300, 400, 500]
        majors = {0.0, 50.0, 100.0, 150.0, 200.0, 250.0, 300.0, 400.0, 500.0}
        red = lambda tick: tick >= 300  # noqa: E731

    def box(r: float) -> list[float]:
        return [(cx - r) * scale, (cy - r) * scale, (cx + r) * scale, (cy + r) * scale]

    def point(a: float, r: float) -> tuple[float, float]:
        return (cx + r * math.cos(math.radians(a))) * scale, (cy + r * math.sin(math.radians(a))) * scale

    def arc(a: float, b: float, colour: tuple, stroke: float) -> None:
        if b - a > 0.3:
            draw.arc(box(radius + stroke / 2), a, b, fill=colour, width=int(stroke * scale))

    needle = angle(value)
    faded_red = GAUGE_RED[:3] + (140,)
    if kind == "flow":
        arc(angle(low), angle(high), RING_TRACK, 5)
        arc(start, angle(low), faded_red, 5)
        arc(angle(high), end, faded_red, 5)
        normal = min(max(needle, angle(low)), angle(high))
        arc(min(normal, angle(nominal)), max(normal, angle(nominal)), GAUGE_ACCENT, 4)
        arc(needle, angle(low), GAUGE_RED, 4)
        arc(angle(high), needle, GAUGE_RED, 4)
        hot = value < low or value > high
    else:
        arc(start, red_from, RING_TRACK, 5)
        arc(red_from, end, faded_red, 5)
        arc(start, min(needle, red_from), GAUGE_ACCENT, 4)
        arc(red_from, needle, GAUGE_RED, 4)
        hot = value > 300

    for tick in ticks:
        a, major = angle(tick), tick in majors
        colour = GAUGE_RED if red(tick) else (GAUGE_ACCENT if kind == "flow" and tick == 100 else
                                              GAUGE_TICK if major else GAUGE_MINOR)
        draw.line([point(a, 92 if major else 97), point(a, 102)], fill=colour, width=(2 if major else 1) * scale)
    small = _font(13 * scale)
    for label in labels:
        colour = GAUGE_RED if red(label) else GAUGE_ACCENT if kind == "flow" and label == 100 else LABEL
        draw.text(point(angle(label), 77), str(label), font=small, fill=colour, anchor="mm")

    colour = GAUGE_RED if hot else GAUGE_ACCENT
    side = needle + 90
    tip, back = point(needle, 67), point(needle + 180, 7)
    offset = (2.5 * math.cos(math.radians(side)) * scale, 2.5 * math.sin(math.radians(side)) * scale)
    draw.polygon([tip, (back[0] + offset[0], back[1] + offset[1]), (back[0] - offset[0], back[1] - offset[1])], fill=colour)
    draw.ellipse(box(5), fill=colour)
    draw.text((cx * scale, 167 * scale), f"{value:g}%", font=_font(31 * scale), fill=LABEL, anchor="mm")
    if caption:  # which dial this is, below the readout
        draw.text((cx * scale, 205 * scale), caption, font=_font(20 * scale), fill=GAUGE_TICK, anchor="mm")
    return _png(_small(image, (width, height)))


# The file cards' images have no background of their own and mid-grey tiles with white text,
# which read well on Discord's dark and light theme alike.
CARD_WIDTH = 864
TILE = (92, 95, 105, 255)
TILE_LABEL = (214, 217, 224, 255)
TILE_TEXT = (255, 255, 255, 255)
DARK_INK = (24, 25, 28, 255)
TILE_RADIUS = 14


def _fit(draw: ImageDraw.ImageDraw, text: str, font, width: float) -> str:
    """Cut `text` with an ellipsis until it fits `width`."""
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def _ink(colour: tuple) -> tuple:
    """Dark text on light colours, white text on dark ones."""
    red, green, blue = colour[:3]
    return DARK_INK if 0.299 * red + 0.587 * green + 0.114 * blue > 150 else TILE_TEXT


@_logged(lambda thumbnail, facts: f"file preview ({len(facts)} facts)")
def file_preview(thumbnail: bytes, facts: list[tuple[str, str]]) -> bytes | None:
    """A G-code file's preview, big on the left, with its facts (label, value) as tiles in two columns on
    the right: Discord only places a section's thumbnail on the right, and small."""
    try:
        preview = Image.open(BytesIO(thumbnail)).convert("RGBA")
    except Exception:  # noqa: BLE001 - Pillow raises many kinds of errors for broken images
        return None
    scale, side, gap = 2, 300, 12
    facts = facts[:8]
    rows = max(1, ceil(len(facts) / 2))
    column = (CARD_WIDTH - side - 2 * gap) // 2
    row_height = (side - gap * (rows - 1)) / rows
    image = Image.new("RGBA", (CARD_WIDTH * scale, side * scale), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)

    draw.rounded_rectangle([0, 0, side * scale - 1, side * scale - 1], radius=TILE_RADIUS * scale, fill=TILE)
    inner = (side - 24) * scale
    factor = inner / max(preview.width, preview.height)
    preview = preview.resize((max(1, round(preview.width * factor)), max(1, round(preview.height * factor))),
                             Image.Resampling.LANCZOS)
    image.alpha_composite(preview, ((side * scale - preview.width) // 2, (side * scale - preview.height) // 2))

    label_font, value_font = _font(18 * scale), _font(27 * scale)
    for index, (label, value) in enumerate(facts):
        x = side + gap + (index % 2) * (column + gap)
        y = (index // 2) * (row_height + gap)
        draw.rounded_rectangle([x * scale, y * scale, (x + column) * scale - 1, (y + row_height) * scale - 1],
                               radius=TILE_RADIUS * scale, fill=TILE)
        top = y + (row_height - 52) / 2
        width = (column - 32) * scale
        draw.text(((x + 16) * scale, top * scale), _fit(draw, label.upper(), label_font, width),
                  font=label_font, fill=TILE_LABEL)
        draw.text(((x + 16) * scale, (top + 22) * scale), _fit(draw, value, value_font, width),
                  font=value_font, fill=TILE_TEXT, stroke_width=1, stroke_fill=TILE_TEXT)
    return _png(image)


@_logged(lambda tools: f"filament tiles ({len(tools)} tools)")
def filament_tiles(tools: list[dict]) -> bytes | None:
    """Moondash's tool tiles: one per tool of the file in the file's colour with its material and weight,
    and a band below in the colour of the AFC lane it is mapped to.

    Each tool is a dict with `name`, `colour`, `detail` and, with AFC, `lane`, `lane_colour` and
    `lane_detail` (a lane of None: no lane is mapped, the band stays grey with a dash)."""
    if not tools:
        return None
    scale, gap, per_row = 2, 12, 4
    banded = any("lane" in tool for tool in tools)
    width = (CARD_WIDTH - gap * (per_row - 1)) / per_row
    height = 150 if banded else 96
    rows = ceil(len(tools) / per_row)
    image = Image.new("RGBA", (CARD_WIDTH * scale, round((rows * height + (rows - 1) * gap) * scale)), (0, 0, 0, 0))
    name_font, detail_font = _font(30 * scale), _font(18 * scale)
    for index, tool in enumerate(tools):
        x = (index % per_row) * (width + gap)
        y = (index // per_row) * (height + gap)
        tile = Image.new("RGBA", (round(width * scale), round(height * scale)), (0, 0, 0, 0))
        draw = ImageDraw.Draw(tile)
        colour = rgba(tool["colour"]) if tool.get("colour") else TILE
        draw.rounded_rectangle([0, 0, tile.width - 1, tile.height - 1], radius=TILE_RADIUS * scale, fill=colour)
        ink = _ink(colour)
        inner = (width - 28) * scale
        draw.text((14 * scale, 12 * scale), _fit(draw, tool["name"], name_font, inner), font=name_font, fill=ink,
                  stroke_width=1, stroke_fill=ink)
        draw.text((14 * scale, 50 * scale), _fit(draw, tool.get("detail", ""), detail_font, inner), font=detail_font,
                  fill=ink)
        if banded:
            band_top = (height - 56) * scale
            lane_colour = rgba(tool["lane_colour"]) if tool.get("lane") and tool.get("lane_colour") else TILE
            band = Image.new("RGBA", tile.size, (0, 0, 0, 0))
            band_draw = ImageDraw.Draw(band)
            band_draw.rounded_rectangle([0, 0, tile.width - 1, tile.height - 1], radius=TILE_RADIUS * scale,
                                        fill=lane_colour)
            mask = Image.new("L", tile.size, 0)
            ImageDraw.Draw(mask).rectangle([0, band_top, tile.width, tile.height], fill=255)
            tile.paste(band, (0, 0), mask)
            if lane_colour[:3] == colour[:3]:  # same colour as the tool: a thin line between them
                draw.line([(0, band_top), (tile.width, band_top)], fill=(*_ink(colour)[:3], 70), width=scale)
            band_ink = _ink(lane_colour)
            draw.text((14 * scale, band_top + 6 * scale), _fit(draw, tool.get("lane") or "—", detail_font, inner),
                      font=detail_font, fill=band_ink, stroke_width=1, stroke_fill=band_ink)
            draw.text((14 * scale, band_top + 30 * scale), _fit(draw, tool.get("lane_detail", ""), detail_font, inner),
                      font=detail_font, fill=band_ink)
        # A faint outline, so white and black filament keep their edge on Discord's light and dark theme.
        draw.rounded_rectangle([0, 0, tile.width - 1, tile.height - 1], radius=TILE_RADIUS * scale,
                               outline=(128, 128, 128, 110), width=scale)
        image.alpha_composite(tile, (round(x * scale), round(y * scale)))
    return _png(image)
