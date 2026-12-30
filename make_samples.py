"""Create the 4 sample drawings. Every dimension is fixed here, so results can be checked by hand."""
from __future__ import annotations

from math import cos, radians, sin
from pathlib import Path

import ezdxf
from ezdxf import units
from ezdxf.document import Drawing

SAMPLES = Path(__file__).parent / "samples"


def new_drawing() -> Drawing:
    doc = ezdxf.new("R2010", setup=True)
    doc.units = units.MM
    for layer, color in (("CUT", 7), ("CENTER", 1), ("DIM", 3), ("NOTES", 2)):
        if layer not in doc.layers:
            doc.layers.add(layer, color=color)
    return doc


def plate() -> Drawing:
    """300 x 200 plate from 4 separate lines, with 4 holes of 10 mm and a TEXT note."""
    doc = new_drawing()
    msp = doc.modelspace()
    corners = [(0, 0), (300, 0), (300, 200), (0, 200)]
    for start, end in zip(corners, corners[1:] + corners[:1]):
        msp.add_line(start, end, {"layer": "CUT"})
    for center in ((20, 20), (280, 20), (280, 180), (20, 180)):
        msp.add_circle(center, 5, {"layer": "CUT"})
    style = {"dimtxt": 8, "dimasz": 6, "dimexe": 3, "dimexo": 3, "dimlfac": 1}
    msp.add_linear_dim((0, -25), (0, 0), (300, 0), override=style, dxfattribs={"layer": "DIM"}).render()
    msp.add_linear_dim((-25, 0), (0, 0), (0, 200), angle=90, override=style, dxfattribs={"layer": "DIM"}).render()
    msp.add_text("MAT: MS 3mm QTY: 10", height=8, dxfattribs={"layer": "NOTES"}).set_placement((0, -60))
    return doc


def l_bracket() -> Drawing:
    """120 x 100 L outline (40 mm legs), 2 holes of 8 mm, one 30 x 10 slot, MTEXT note."""
    doc = new_drawing()
    msp = doc.modelspace()
    outline = [(0, 0), (120, 0), (120, 40), (40, 40), (40, 100), (0, 100)]
    msp.add_lwpolyline(outline, close=True, dxfattribs={"layer": "CUT"})
    msp.add_circle((20, 80), 4, {"layer": "CUT"})
    msp.add_circle((100, 20), 4, {"layer": "CUT"})
    msp.add_line((50, 15), (70, 15), {"layer": "CUT"})
    msp.add_arc((70, 20), 5, 270, 90, dxfattribs={"layer": "CUT"})
    msp.add_line((70, 25), (50, 25), {"layer": "CUT"})
    msp.add_arc((50, 20), 5, 90, 270, dxfattribs={"layer": "CUT"})
    note = msp.add_mtext("MATERIAL: SS304\\PTHK: 2 MM\\PQTY: 25", {"layer": "NOTES", "char_height": 5})
    note.set_location((0, -10))
    return doc


def flange() -> Drawing:
    """150 mm disc, 6 holes of 12 mm (as blocks) on a 110 mm pitch circle, title-block attributes."""
    doc = new_drawing()
    msp = doc.modelspace()
    msp.add_circle((0, 0), 75, {"layer": "CUT"})
    msp.add_circle((0, 0), 55, {"layer": "CENTER", "linetype": "CENTER"})  # reference only, never cut
    doc.blocks.new("BOLT_HOLE").add_circle((0, 0), 6, {"layer": "CUT"})
    for angle in range(0, 360, 60):
        msp.add_blockref("BOLT_HOLE", (55 * cos(radians(angle)), 55 * sin(radians(angle))))
    title = doc.blocks.new("TITLE_BLOCK")
    values = {"MATERIAL": "MS", "THICKNESS": "10 mm", "QTY": "4"}
    for row, tag in enumerate(values):
        title.add_attdef(tag, (0, -8 * row), dxfattribs={"height": 5})
    msp.add_blockref("TITLE_BLOCK", (-75, -95), {"layer": "NOTES"}).add_auto_attribs(values)
    return doc


def messy() -> Drawing:
    """Deliberately bad: open outline, zero-length line, material unknown."""
    doc = new_drawing()
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (100, 0), (100, 80), (0, 80), (0, 5)], dxfattribs={"layer": "CUT"})
    msp.add_line((50, 40), (50, 40), {"layer": "CUT"})
    msp.add_text("MATERIAL: ?", height=5, dxfattribs={"layer": "NOTES"}).set_placement((0, -15))
    return doc


def make_all(folder: Path = SAMPLES) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    drawings = {"a_plate": plate, "b_l_bracket": l_bracket, "c_flange": flange, "d_messy": messy}
    paths = []
    for name, build in drawings.items():
        paths.append(folder / f"{name}.dxf")
        build().saveas(paths[-1])
    return paths


if __name__ == "__main__":
    for path in make_all():
        print("created", path)
