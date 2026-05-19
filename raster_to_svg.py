from __future__ import annotations

import argparse
import importlib.util
import json
import math
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable


SUPPORTED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}

RASTER_DATA_MARKERS = (
    "data:image/png",
    "data:image/jpeg",
    "data:image/jpg",
    "data:image/webp",
)

EMBEDDED_IMAGE_RE = re.compile(r"<\s*(?:[A-Za-z_][\w.-]*:)?image\b", re.IGNORECASE)
PATH_TOKEN_RE = re.compile(
    r"[AaCcHhLlMmQqSsTtVvZz]|[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?"
)
NUMBER_RE = re.compile(r"[-+]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?")
VTRACER_WORKER_CODE = r"""
import faulthandler
import json
import sys
import traceback


def main():
    faulthandler.enable()

    input_path = sys.argv[1]
    output_path = sys.argv[2]
    kwargs = json.loads(sys.argv[3])

    try:
        import vtracer

        try:
            vtracer.convert_image_to_svg_py(input_path, output_path, **kwargs)
        except TypeError as exc:
            message = str(exc).lower()
            if "colormode" not in message or "unexpected" not in message:
                raise

            kwargs["color_mode"] = kwargs.pop("colormode")
            vtracer.convert_image_to_svg_py(input_path, output_path, **kwargs)

    except Exception:
        traceback.print_exc()
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
"""


class ConversionError(RuntimeError):
    """Raised when one image cannot be converted."""


class SvgValidationError(RuntimeError):
    """Raised when generated SVG does not meet the required safety checks."""


@dataclass(frozen=True)
class ConversionOptions:
    drop_bg: bool = False
    color_mode: str = "color"
    filter_speckle: int = 4
    color_precision: int = 6
    layer_difference: int = 16
    mode: str = "spline"
    path_precision: int = 8
    recursive: bool = False
    hierarchical: str = "stacked"
    corner_threshold: int = 60
    length_threshold: float = 4.0
    max_iterations: int = 10
    splice_threshold: int = 45


@dataclass(frozen=True)
class FailedConversion:
    path: Path
    error: str


@dataclass(frozen=True)
class BatchResult:
    total: int
    converted: list[Path] = field(default_factory=list)
    failed: list[FailedConversion] = field(default_factory=list)
    output_dir: Path = Path("output")


@dataclass
class FillStats:
    area: float = 0.0
    border_area: float = 0.0
    count: int = 0


def find_images(input_dir: Path, recursive: bool = False) -> list[Path]:
    input_dir = Path(input_dir)
    if not input_dir.exists() or not input_dir.is_dir():
        return []

    pattern = "**/*" if recursive else "*"
    return sorted(
        (
            path
            for path in input_dir.glob(pattern)
            if path.is_file() and path.suffix.lower() in SUPPORTED_EXTENSIONS
        ),
        key=lambda path: str(path).lower(),
    )


def convert_one(input_path: Path, output_path: Path, options: ConversionOptions) -> Path:
    input_path = Path(input_path)
    output_path = Path(output_path)

    if input_path.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ConversionError(f"Unsupported file type: {input_path.suffix}")
    if not input_path.exists() or not input_path.is_file():
        raise ConversionError(f"Input file does not exist: {input_path}")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    if importlib.util.find_spec("vtracer") is None:
        raise ConversionError(
            "vtracer is not installed. Run: pip install -r requirements.txt"
        )

    temp_file = tempfile.NamedTemporaryFile(
        prefix=f".{output_path.stem}.",
        suffix=".svg",
        dir=output_path.parent,
        delete=False,
    )
    temp_path = Path(temp_file.name)
    temp_file.close()

    try:
        _run_vtracer(input_path, temp_path, options)
        _ensure_responsive_svg(temp_path)
        validate_svg(temp_path)

        if options.drop_bg:
            _drop_dominant_background(temp_path)
            validate_svg(temp_path)

        temp_path.replace(output_path)
        return output_path
    except SvgValidationError as exc:
        raise ConversionError(f"Generated SVG failed validation: {exc}") from exc
    except ConversionError:
        raise
    except Exception as exc:
        raise ConversionError(f"vtracer failed: {exc}") from exc
    finally:
        if temp_path.exists():
            temp_path.unlink()


def convert_batch(
    input_dir: Path, output_dir: Path, options: ConversionOptions
) -> BatchResult:
    input_dir = Path(input_dir)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    images = find_images(input_dir, recursive=options.recursive)
    converted: list[Path] = []
    failed: list[FailedConversion] = []

    for image_path in images:
        relative_path = image_path.relative_to(input_dir)
        svg_path = (output_dir / relative_path).with_suffix(".svg")

        try:
            converted.append(convert_one(image_path, svg_path, options))
        except ConversionError as exc:
            failed.append(FailedConversion(path=image_path, error=str(exc)))

    return BatchResult(
        total=len(images),
        converted=converted,
        failed=failed,
        output_dir=output_dir,
    )


def validate_svg(svg_path: Path) -> bool:
    svg_path = Path(svg_path)

    if not svg_path.exists():
        raise SvgValidationError("file does not exist")
    if svg_path.stat().st_size == 0:
        raise SvgValidationError("file is empty")

    text = svg_path.read_text(encoding="utf-8", errors="ignore")
    lowered = text.lower()

    if "<svg" not in lowered:
        raise SvgValidationError("missing <svg tag")
    if "viewbox" not in lowered and not _has_width_and_height(text):
        raise SvgValidationError("missing viewBox or width/height")
    if any(marker in lowered for marker in RASTER_DATA_MARKERS):
        raise SvgValidationError("contains embedded raster data URI")
    if EMBEDDED_IMAGE_RE.search(text):
        raise SvgValidationError("contains an <image> tag")

    return True


def main(argv: Iterable[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    input_dir = args.input_dir
    output_dir = args.output_dir

    if not input_dir.exists():
        print(f"Input directory does not exist: {input_dir}", file=sys.stderr)
        return 1
    if not input_dir.is_dir():
        print(f"Input path is not a directory: {input_dir}", file=sys.stderr)
        return 1

    options = ConversionOptions(
        drop_bg=args.drop_bg,
        color_mode=args.color_mode,
        filter_speckle=args.filter_speckle,
        color_precision=args.color_precision,
        layer_difference=args.layer_difference,
        mode=args.mode,
        path_precision=args.path_precision,
        recursive=args.recursive,
    )

    result = convert_batch(input_dir=input_dir, output_dir=output_dir, options=options)
    _print_summary(result)

    return 0 if not result.failed else 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Convert raster logo images into real vector SVG files with VTracer."
    )
    parser.add_argument("--input-dir", type=Path, default=Path("input"))
    parser.add_argument("--output-dir", type=Path, default=Path("output"))
    parser.add_argument("--drop-bg", action="store_true")
    parser.add_argument("--color-mode", choices=("color", "binary"), default="color")
    parser.add_argument("--filter-speckle", type=_non_negative_int, default=4)
    parser.add_argument("--color-precision", type=_positive_int, default=6)
    parser.add_argument("--layer-difference", type=_non_negative_int, default=16)
    parser.add_argument("--mode", choices=("spline", "polygon", "pixel"), default="spline")
    parser.add_argument("--path-precision", type=_non_negative_int, default=8)
    parser.add_argument("--recursive", action="store_true")
    return parser


def _run_vtracer(input_path: Path, output_path: Path, options: ConversionOptions) -> None:
    kwargs = {
        "colormode": options.color_mode,
        "hierarchical": options.hierarchical,
        "mode": options.mode,
        "filter_speckle": options.filter_speckle,
        "color_precision": options.color_precision,
        "layer_difference": options.layer_difference,
        "corner_threshold": options.corner_threshold,
        "length_threshold": options.length_threshold,
        "max_iterations": options.max_iterations,
        "splice_threshold": options.splice_threshold,
        "path_precision": options.path_precision,
    }

    # VTracer is a native extension; isolate each conversion so one native crash
    # cannot terminate the whole batch.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            VTRACER_WORKER_CODE,
            str(input_path),
            str(output_path),
            json.dumps(kwargs),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    if result.returncode != 0:
        raise ConversionError(_format_vtracer_failure(result))


def _format_vtracer_failure(result: subprocess.CompletedProcess[str]) -> str:
    if result.returncode in {3221225477, -1073741819}:
        return "vtracer crashed with a native access violation"

    detail = _last_non_empty_line(result.stderr) or _last_non_empty_line(result.stdout)
    message = f"vtracer subprocess failed with exit code {result.returncode}"

    return f"{message}: {detail}" if detail else message


def _last_non_empty_line(text: str) -> str | None:
    for line in reversed(text.splitlines()):
        stripped = line.strip()
        if stripped:
            return stripped
    return None


def _print_summary(result: BatchResult) -> None:
    print()
    print("Summary")
    print(f"  Total files found: {result.total}")
    print(f"  Converted successfully: {len(result.converted)}")
    print(f"  Failed files: {len(result.failed)}")

    if result.failed:
        for failure in result.failed:
            print(f"    - {failure.path}: {failure.error}")

    print(f"  Output folder: {result.output_dir.resolve()}")


def _non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def _has_width_and_height(text: str) -> bool:
    return bool(
        re.search(r"\bwidth\s*=", text, re.IGNORECASE)
        and re.search(r"\bheight\s*=", text, re.IGNORECASE)
    )


def _drop_dominant_background(svg_path: Path) -> None:
    try:
        tree = ET.parse(svg_path)
    except ET.ParseError as exc:
        raise SvgValidationError(f"cannot parse SVG XML: {exc}") from exc

    root = tree.getroot()
    _register_namespaces(root)

    viewbox = _read_viewbox(root)
    dominant_fill = _find_dominant_background_fill(root, viewbox)
    if dominant_fill is None:
        return

    _remove_elements_with_fill(root, dominant_fill)
    _remove_empty_groups(root)
    tree.write(svg_path, encoding="utf-8", xml_declaration=True)


def _ensure_responsive_svg(svg_path: Path) -> None:
    try:
        tree = ET.parse(svg_path)
    except ET.ParseError:
        return

    root = tree.getroot()
    if _local_name(root.tag) != "svg":
        return

    _register_namespaces(root)
    viewbox = _read_viewbox(root)
    if viewbox is None:
        return

    root.set("viewBox", _format_viewbox(viewbox))
    root.attrib.pop("width", None)
    root.attrib.pop("height", None)
    tree.write(svg_path, encoding="utf-8", xml_declaration=True)


def _register_namespaces(root: ET.Element) -> None:
    match = re.match(r"\{([^}]+)\}", root.tag)
    if match:
        ET.register_namespace("", match.group(1))


def _find_dominant_background_fill(
    root: ET.Element, viewbox: tuple[float, float, float, float] | None
) -> str | None:
    stats: dict[str, FillStats] = defaultdict(FillStats)

    def visit(element: ET.Element, inherited_fill: str | None) -> None:
        fill = _effective_fill(element, inherited_fill)
        bbox = _element_bbox(element)

        if fill and bbox:
            area = _bbox_area(bbox, viewbox)
            if area > 0:
                current = stats[fill]
                current.area += area
                current.count += 1
                if viewbox and _touches_viewbox_edge(bbox, viewbox):
                    current.border_area += area

        for child in list(element):
            visit(child, fill)

    visit(root, "#000000")

    if not stats:
        return None

    border_candidates = [
        (fill, fill_stats)
        for fill, fill_stats in stats.items()
        if fill_stats.border_area > 0
    ]
    if border_candidates:
        return max(border_candidates, key=lambda item: item[1].border_area)[0]

    return max(stats.items(), key=lambda item: (item[1].area, item[1].count))[0]


def _remove_elements_with_fill(root: ET.Element, target_fill: str) -> int:
    removed = 0

    def visit(parent: ET.Element, inherited_fill: str | None) -> None:
        nonlocal removed
        parent_fill = _effective_fill(parent, inherited_fill)

        for child in list(parent):
            child_fill = _effective_fill(child, parent_fill)
            if _is_drawable(child) and child_fill == target_fill:
                parent.remove(child)
                removed += 1
                continue
            visit(child, child_fill)

    visit(root, "#000000")
    return removed


def _remove_empty_groups(element: ET.Element) -> bool:
    for child in list(element):
        if _remove_empty_groups(child):
            element.remove(child)

    return _local_name(element.tag) in {"g", "defs"} and len(element) == 0 and not element.text


def _effective_fill(element: ET.Element, inherited_fill: str | None) -> str | None:
    fill_value = _presentation_value(element, "fill")
    if fill_value is None:
        return inherited_fill
    return _normalize_color(fill_value)


def _presentation_value(element: ET.Element, name: str) -> str | None:
    style = element.attrib.get("style")
    if style:
        style_values = _parse_style(style)
        if name in style_values:
            return style_values[name]
    return element.attrib.get(name)


def _parse_style(style: str) -> dict[str, str]:
    result: dict[str, str] = {}
    for declaration in style.split(";"):
        if ":" not in declaration:
            continue
        key, value = declaration.split(":", 1)
        result[key.strip().lower()] = value.strip()
    return result


def _normalize_color(value: str | None) -> str | None:
    if value is None:
        return None

    value = value.strip().lower()
    if not value or value in {"none", "transparent"} or value.startswith("url("):
        return None

    named_colors = {
        "black": "#000000",
        "white": "#ffffff",
        "red": "#ff0000",
        "green": "#008000",
        "blue": "#0000ff",
        "yellow": "#ffff00",
        "cyan": "#00ffff",
        "magenta": "#ff00ff",
        "gray": "#808080",
        "grey": "#808080",
    }
    if value in named_colors:
        return named_colors[value]

    if value.startswith("#"):
        hex_value = value[1:]
        if len(hex_value) == 3:
            return "#" + "".join(char * 2 for char in hex_value)
        if len(hex_value) == 6:
            return "#" + hex_value
        if len(hex_value) == 8:
            if hex_value[6:] == "00":
                return None
            return "#" + hex_value[:6]
        return value

    if value.startswith("rgb"):
        channels = _parse_rgb_channels(value)
        if channels is not None:
            red, green, blue, alpha = channels
            if alpha is not None and alpha <= 0:
                return None
            return f"#{red:02x}{green:02x}{blue:02x}"

    return value


def _parse_rgb_channels(value: str) -> tuple[int, int, int, float | None] | None:
    match = re.search(r"\((.*)\)", value)
    if not match:
        return None

    raw = match.group(1).replace("/", " ")
    parts = [part for part in re.split(r"[\s,]+", raw) if part]
    if len(parts) < 3:
        return None

    try:
        channels = [_parse_rgb_component(part) for part in parts[:3]]
        alpha = float(parts[3].rstrip("%")) if len(parts) >= 4 else None
        if len(parts) >= 4 and parts[3].endswith("%"):
            alpha = alpha / 100
    except ValueError:
        return None

    return (channels[0], channels[1], channels[2], alpha)


def _parse_rgb_component(value: str) -> int:
    if value.endswith("%"):
        return _clamp_int(round(float(value[:-1]) * 2.55), 0, 255)
    return _clamp_int(round(float(value)), 0, 255)


def _clamp_int(value: int, minimum: int, maximum: int) -> int:
    return max(minimum, min(maximum, value))


def _read_viewbox(root: ET.Element) -> tuple[float, float, float, float] | None:
    viewbox = root.attrib.get("viewBox")
    if viewbox:
        values = [float(value) for value in NUMBER_RE.findall(viewbox)]
        if len(values) == 4 and values[2] > 0 and values[3] > 0:
            return (values[0], values[1], values[2], values[3])

    width = _parse_dimension(root.attrib.get("width"))
    height = _parse_dimension(root.attrib.get("height"))
    if width and height:
        return (0.0, 0.0, width, height)

    return None


def _parse_dimension(value: str | None) -> float | None:
    if value is None:
        return None
    match = NUMBER_RE.search(value)
    if not match:
        return None
    parsed = float(match.group(0))
    return parsed if parsed > 0 else None


def _parse_number(value: str | None) -> float | None:
    if value is None:
        return None
    match = NUMBER_RE.search(value)
    return float(match.group(0)) if match else None


def _format_viewbox(viewbox: tuple[float, float, float, float]) -> str:
    return " ".join(f"{value:g}" for value in viewbox)


def _element_bbox(element: ET.Element) -> tuple[float, float, float, float] | None:
    name = _local_name(element.tag)

    if name == "path":
        path_data = element.attrib.get("d")
        return _path_bbox(path_data) if path_data else None
    if name == "rect":
        return _rect_bbox(element)
    if name == "circle":
        return _circle_bbox(element)
    if name == "ellipse":
        return _ellipse_bbox(element)
    if name in {"polygon", "polyline"}:
        return _points_bbox(element.attrib.get("points"))

    return None


def _rect_bbox(element: ET.Element) -> tuple[float, float, float, float] | None:
    x = _parse_number(element.attrib.get("x")) or 0.0
    y = _parse_number(element.attrib.get("y")) or 0.0
    width = _parse_dimension(element.attrib.get("width"))
    height = _parse_dimension(element.attrib.get("height"))
    if width is None or height is None:
        return None
    return (x, y, x + width, y + height)


def _circle_bbox(element: ET.Element) -> tuple[float, float, float, float] | None:
    cx = _parse_number(element.attrib.get("cx")) or 0.0
    cy = _parse_number(element.attrib.get("cy")) or 0.0
    radius = _parse_dimension(element.attrib.get("r"))
    if radius is None:
        return None
    return (cx - radius, cy - radius, cx + radius, cy + radius)


def _ellipse_bbox(element: ET.Element) -> tuple[float, float, float, float] | None:
    cx = _parse_number(element.attrib.get("cx")) or 0.0
    cy = _parse_number(element.attrib.get("cy")) or 0.0
    rx = _parse_dimension(element.attrib.get("rx"))
    ry = _parse_dimension(element.attrib.get("ry"))
    if rx is None or ry is None:
        return None
    return (cx - rx, cy - ry, cx + rx, cy + ry)


def _points_bbox(points: str | None) -> tuple[float, float, float, float] | None:
    if not points:
        return None
    values = [float(value) for value in NUMBER_RE.findall(points)]
    if len(values) < 2:
        return None
    xs = values[0::2]
    ys = values[1::2]
    return (min(xs), min(ys), max(xs), max(ys))


def _path_bbox(path_data: str) -> tuple[float, float, float, float] | None:
    tokens = PATH_TOKEN_RE.findall(path_data)
    if not tokens:
        return None

    index = 0
    command: str | None = None
    current = (0.0, 0.0)
    start = (0.0, 0.0)
    xs: list[float] = []
    ys: list[float] = []

    def add_point(x: float, y: float) -> None:
        if math.isfinite(x) and math.isfinite(y):
            xs.append(x)
            ys.append(y)

    def is_command(token: str) -> bool:
        return len(token) == 1 and token.isalpha()

    def has_number(offset: int = 0) -> bool:
        return index + offset < len(tokens) and not is_command(tokens[index + offset])

    def next_number() -> float:
        nonlocal index
        value = float(tokens[index])
        index += 1
        return value

    def point(x: float, y: float, relative: bool) -> tuple[float, float]:
        if relative:
            return (current[0] + x, current[1] + y)
        return (x, y)

    while index < len(tokens):
        if is_command(tokens[index]):
            command = tokens[index]
            index += 1
        elif command is None:
            break

        if command is None:
            break

        relative = command.islower()
        upper = command.upper()

        if upper == "Z":
            current = start
            add_point(*current)
            continue

        if upper == "M":
            first = True
            while has_number(1):
                current = point(next_number(), next_number(), relative)
                add_point(*current)
                if first:
                    start = current
                    first = False
            command = "l" if relative else "L"
            continue

        if upper == "L":
            while has_number(1):
                current = point(next_number(), next_number(), relative)
                add_point(*current)
            continue

        if upper == "H":
            while has_number():
                x = next_number()
                current = (current[0] + x, current[1]) if relative else (x, current[1])
                add_point(*current)
            continue

        if upper == "V":
            while has_number():
                y = next_number()
                current = (current[0], current[1] + y) if relative else (current[0], y)
                add_point(*current)
            continue

        if upper == "C":
            while has_number(5):
                control_1 = point(next_number(), next_number(), relative)
                control_2 = point(next_number(), next_number(), relative)
                current = point(next_number(), next_number(), relative)
                add_point(*control_1)
                add_point(*control_2)
                add_point(*current)
            continue

        if upper == "S":
            while has_number(3):
                control = point(next_number(), next_number(), relative)
                current = point(next_number(), next_number(), relative)
                add_point(*control)
                add_point(*current)
            continue

        if upper == "Q":
            while has_number(3):
                control = point(next_number(), next_number(), relative)
                current = point(next_number(), next_number(), relative)
                add_point(*control)
                add_point(*current)
            continue

        if upper == "T":
            while has_number(1):
                current = point(next_number(), next_number(), relative)
                add_point(*current)
            continue

        if upper == "A":
            while has_number(6):
                rx = abs(next_number())
                ry = abs(next_number())
                next_number()
                next_number()
                next_number()
                end = point(next_number(), next_number(), relative)
                add_point(current[0] - rx, current[1] - ry)
                add_point(current[0] + rx, current[1] + ry)
                add_point(end[0] - rx, end[1] - ry)
                add_point(end[0] + rx, end[1] + ry)
                current = end
            continue

        break

    if not xs or not ys:
        return None

    return (min(xs), min(ys), max(xs), max(ys))


def _bbox_area(
    bbox: tuple[float, float, float, float],
    viewbox: tuple[float, float, float, float] | None,
) -> float:
    min_x, min_y, max_x, max_y = bbox

    if viewbox:
        view_x, view_y, view_width, view_height = viewbox
        min_x = max(min_x, view_x)
        min_y = max(min_y, view_y)
        max_x = min(max_x, view_x + view_width)
        max_y = min(max_y, view_y + view_height)

    return max(0.0, max_x - min_x) * max(0.0, max_y - min_y)


def _touches_viewbox_edge(
    bbox: tuple[float, float, float, float],
    viewbox: tuple[float, float, float, float],
) -> bool:
    min_x, min_y, max_x, max_y = bbox
    view_x, view_y, view_width, view_height = viewbox
    tolerance = max(1.0, max(view_width, view_height) * 0.01)

    return (
        min_x <= view_x + tolerance
        or min_y <= view_y + tolerance
        or max_x >= view_x + view_width - tolerance
        or max_y >= view_y + view_height - tolerance
    )


def _is_drawable(element: ET.Element) -> bool:
    return _local_name(element.tag) in {
        "path",
        "rect",
        "circle",
        "ellipse",
        "polygon",
        "polyline",
    }


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


if __name__ == "__main__":
    raise SystemExit(main())
