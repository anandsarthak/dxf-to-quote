# DXF-to-Quote

Turns 2D DXF part drawings into a bill of materials (Excel) and a one-page quote (PDF).

- Measures area, cut length, holes and slots with geometry. Measuring and pricing never call an AI model.
- Prices each part from `rates.csv`. A missing rate is flagged, never guessed.
- Flags anything unclear, so a person decides before it reaches the quote.

## Run it

Needs Python 3.11 or newer.

```
pip install -r requirements.txt
streamlit run app.py
```

Run the accuracy checks with `python -m pytest`. Recreate the sample drawings with `python make_samples.py`.

## Accuracy: hand calculation vs. program

| Sample | Value | Hand calculation | By hand | Program |
|---|---|---|---|---|
| a_plate | Net area (mm²) | 300×200 − 4π·5² | 59,685.84 | 59,685.84 |
| | Outer perimeter (mm) | 2×(300+200) | 1,000.00 | 1,000.00 |
| | Holes | 4 of 10 mm, 4π·10 cut | 125.66 | 125.66 |
| b_l_bracket | Net area (mm²) | 120×40 + 40×60 − 2π·4² − (20×10 + π·5²) | 6,820.93 | 6,820.93 |
| | Outer perimeter (mm) | 120+40+80+60+40+100 | 440.00 | 440.00 |
| | Holes | 2 of 8 mm, 2π·8 cut | 50.27 | 50.27 |
| | Slot cut length (mm) | 2×20 + π·10 | 71.42 | 71.42 |
| c_flange | Net area (mm²) | π·75² − 6π·6² | 16,992.87 | 16,992.87 |
| | Outer perimeter (mm) | π·150 | 471.24 | 471.24 |
| | Holes | 6 of 12 mm, 6π·12 cut | 226.19 | 226.19 |
| d_messy | Flags | open outline, zero-length line, no profile, no material, thickness or quantity | 6 flags | 6 flags |

The same table is in the app, measured live, under "Accuracy check".

### Real drawings

The parser was also run on 155 published part drawings from open-hardware projects (NASA JPL Open Source Rover, Voron,
Annex Engineering, Prusa).

- 137 raised no geometry flag. All 137 match a separate Shapely calculation of area and perimeter within 0.01%.
- 18 were flagged for review, for example wrong unit settings, duplicate outlines and nested loops.

Lines, arcs, circles and polylines are measured exactly. Splines and ellipses are approximated within 0.005 mm.

## How the price is built

```
weight        = net area x thickness x density
material cost = weight x price per kg
cutting cost  = (outer perimeter + holes + slots) in metres x cutting rate
hole cost     = (number of holes + slots) x hole charge
unit cost     = material + cutting + hole cost + setup fee / quantity
unit price    = unit cost / (1 - margin %)
line total    = unit price x quantity
```

Margin is a share of the selling price: a cost of 80 at 20% margin sells for 100.
**The numbers in `rates.csv` are placeholders.** Replace them with real shop rates before quoting.
The currency is set at the top of `pricing.py`. The company name and validity period are at the top of `outputs.py`.

## What the drawing needs

- One part per file, in plan view, in model space, at 1:1 scale.
- A note such as `MAT: MS 3mm QTY: 10`, or title-block attributes MATERIAL, THICKNESS and QTY.
- A thickness with no unit is read in the drawing's own unit.
- Geometry on layers or linetypes named CENTER, CONSTRUCTION, HIDDEN, DIM, NOTES, TITLE, BORDER or similar is
  treated as reference. It is not cut or counted. The app lists it and draws it as grey dashes.

## What gets flagged

Open outlines, junctions, duplicates, zero-length lines, unknown units, missing or conflicting notes, missing rates,
unsupported entity types, implausible part sizes, bend lines, shapes outside or crossing the profile, loops inside a cut-out, repaired files,
and dimensions whose printed number disagrees with the geometry.

## DWG files

DWG is not read directly. Convert it to DXF first with the free
[ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter), which handles whole folders:

```
ODAFileConverter "<input folder>" "<output folder>" ACAD2018 DXF 0 1 "*.DWG"
```

The last options are: output version, output type, include subfolders (0/1), repair errors (0/1), file filter.

- Windows: use the full path, for example
  `"C:\Program Files\ODA\ODAFileConverter <version>\ODAFileConverter.exe" "C:\dwg" "C:\dxf" ACAD2018 DXF 0 1 "*.DWG"`
- Linux without a screen: put `xvfb-run -a` in front of the command.

Use different input and output folders. Then upload the DXF files in the app.

## Limits

- 2D only. No 3D models, nested assemblies or multi-part sheets.
- Material is priced on net part area. Scrap, nesting and sheet size are not included.
- Bending, threading, countersinking, finishing, tax and freight are not priced.
- Every hole or slot is charged as one pierce, whatever its size.
- Partly overlapping lines and outlines that cross themselves are not always detected. Check the preview.
- A circle exported as a many-sided polygon is read as a round hole. The app says so.
- Notes must have the label and value in the same text object.

## Files

| File | Purpose |
|---|---|
| `dxf_parser.py` | Reads and measures the drawing, raises flags |
| `pricing.py`, `rates.csv` | Price calculation and price list |
| `outputs.py` | Excel and PDF |
| `app.py` | Review dashboard |
| `make_samples.py`, `samples/` | Sample drawings with known dimensions, hand calculations, one real drawing |
| `tests/` | Accuracy, pricing, output and dashboard checks |
| `example_output/` | BOM and quote made from the four generated samples |

`samples/e_rover_side_plate.dxf` is an unmodified part from the
[NASA JPL Open Source Rover](https://github.com/nasa-jpl/open-source-rover), used under the Apache License 2.0
(copy in `samples/`). It has no material note, so the app flags it until a reviewer fills one in.
