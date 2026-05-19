py -3.12 -m pip install -r requirements.txt
py -3.12 raster_to_svg.py
py -3.12 raster_to_svg.py --input-dir input --output-dir output
py -3.12 raster_to_svg.py --drop-bg
py -3.12 raster_to_svg.py --recursive
py -3.12 raster_to_svg.py --mode spline --color-precision 6 --path-precision 8