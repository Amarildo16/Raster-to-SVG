# Raster to SVG

Convert raster logo images (`PNG`, `JPG`, `JPEG`, `WEBP`) into real vector SVG files using VTracer.

The generated SVG files contain vector paths. They are not SVG wrappers around embedded base64 raster images.

## Best Use Cases

This works best for simple logos, icons, marks, badges, and flat artwork with a small number of colors, usually 2-5.

It does not work as well for real photos, detailed gradients, shadows, textures, and complex illustrations. Those images can produce very large SVG files and may look worse than the original raster image.

## Install

Use Python 3.10 or newer.

```bash
pip install -r requirements.txt
```

## Folder Layout

Place source images in `input/`. Converted SVG files are written to `output/`.

```text
raster-to-svg/
├── input/
├── output/
├── raster_to_svg.py
├── requirements.txt
├── README.md
└── .gitignore
```

Original input images are never modified.

## Usage

Batch convert all supported files in `input/` to `output/`:

```bash
python raster_to_svg.py
```

Specify input and output folders:

```bash
python raster_to_svg.py --input-dir input --output-dir output
```

Remove the dominant background color:

```bash
python raster_to_svg.py --drop-bg
```

Background removal is a vector post-processing heuristic. It chooses the dominant fill that touches the SVG canvas edge, so review the result when the logo uses the same color for both background and foreground details.

Convert images recursively:

```bash
python raster_to_svg.py --recursive
```

Tune VTracer settings:

```bash
python raster_to_svg.py --mode spline --color-precision 6 --path-precision 8
```

## CLI Options

```text
--input-dir input
--output-dir output
--drop-bg
--color-mode color|binary
--filter-speckle
--color-precision
--layer-difference
--mode spline|polygon|pixel
--path-precision
--recursive
```

Defaults are optimized for clean logo conversion:

```text
color mode: color
hierarchical: stacked
mode: spline
filter_speckle: 4
color_precision: 6
layer_difference: 16
corner_threshold: 60
length_threshold: 4.0
max_iterations: 10
splice_threshold: 45
path_precision: 8
```

## SVG Sizing

The SVG output includes a valid `viewBox` or dimensions from VTracer. A fixed pixel `width` or `height` is usually unnecessary because the `viewBox` controls how the SVG scales.

Example HTML:

```html
<img src="output/logo.svg" alt="Logo" class="logo">
```

Example CSS:

```css
.logo {
  width: 160px;
  height: auto;
}
```

## Troubleshooting

VTracer is a native Python package. If it crashes on a very new Python release, run the tool with another Python 3.10+ runtime and reinstall the dependency for that runtime.

## Final Note

For logos/icons, SVG is recommended.

For real photos, WebP/JPG is usually better because vector SVG can become very large and visually worse.
