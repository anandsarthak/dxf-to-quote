"""Expected values below are worked out by hand from the drawing dimensions, not copied from the program."""
from __future__ import annotations

from pathlib import Path

import ezdxf
import pytest
from ezdxf.document import Drawing

from dxf_parser import PartData, parse_dxf, read_note
from make_samples import make_all, new_drawing

# name: (net area, outer perimeter, holes by diameter, hole cut length, slots, material, thickness, qty)
EXPECTED = {
    # 300*200 - 4*pi*5^2 | 2*(300+200) | 4*pi*10
    "a_plate": (59685.84, 1000.0, {10.0: 4}, 125.66, 0, "MS", 3.0, 10),
    # 120*40 + 40*60 - 2*pi*4^2 - (20*10 + pi*5^2) | 120+40+80+60+40+100 | 2*pi*8
    "b_l_bracket": (6820.93, 440.0, {8.0: 2}, 50.27, 1, "SS304", 2.0, 25),
    # pi*75^2 - 6*pi*6^2 | pi*150 | 6*pi*12
    "c_flange": (16992.87, 471.24, {12.0: 6}, 226.19, 0, "MS", 10.0, 4),
}


@pytest.fixture(scope="session")
def samples(tmp_path_factory: pytest.TempPathFactory) -> dict[str, PartData]:
    return {p.stem: parse_dxf(p) for p in make_all(tmp_path_factory.mktemp("samples"))}


def parse(doc: Drawing, tmp_path: Path) -> PartData:
    path = tmp_path / "part.dxf"
    doc.saveas(path)
    return parse_dxf(path)


def codes(part: PartData) -> set[str]:
    return {flag.code for flag in part.flags}


def square(size: float = 100) -> Drawing:
    doc = new_drawing()
    doc.modelspace().add_lwpolyline([(0, 0), (size, 0), (size, size), (0, size)], close=True)
    doc.modelspace().add_text("MAT: MS 3mm QTY: 1")
    return doc


@pytest.mark.parametrize("name", EXPECTED)
def test_sample_matches_hand_calculation(samples: dict[str, PartData], name: str) -> None:
    area, perimeter, holes, hole_cut, slots, material, thickness, qty = EXPECTED[name]
    part = samples[name]
    assert part.net_area_mm2 == pytest.approx(area, rel=0.005)
    assert part.perimeter_mm == pytest.approx(perimeter, rel=0.005)
    assert part.hole_cut_mm == pytest.approx(hole_cut, rel=0.005)
    assert (part.holes, part.slot_count) == (holes, slots)
    assert (part.material, part.thickness_mm, part.quantity) == (material, thickness, qty)
    assert part.flags == []


def test_slot_cut_length_and_bounding_box(samples: dict[str, PartData]) -> None:
    part = samples["b_l_bracket"]
    assert part.slot_cut_mm == pytest.approx(71.42, rel=0.005)  # 2*20 + pi*10
    assert (part.width_mm, part.height_mm) == pytest.approx((120, 100))


def test_pitch_circle_is_noted_not_counted(samples: dict[str, PartData]) -> None:
    assert any("CENTER" in note for note in samples["c_flange"].notes)


def test_messy_file_is_flagged(samples: dict[str, PartData]) -> None:
    part = samples["d_messy"]
    assert codes(part) == {"OPEN_CONTOUR", "ZERO_LENGTH", "NO_PROFILE", "MISSING_MATERIAL",
                           "MISSING_THICKNESS", "MISSING_QUANTITY"}
    assert part.net_area_mm2 is None


def test_inch_drawing_is_converted_to_mm(tmp_path: Path) -> None:
    doc = square(4)
    doc.units = ezdxf.units.IN
    part = parse(doc, tmp_path)
    assert part.net_area_mm2 == pytest.approx(101.6**2)
    assert part.thickness_mm == 3


def test_missing_units_are_flagged(tmp_path: Path) -> None:
    doc = square()
    doc.units = 0
    assert codes(parse(doc, tmp_path)) == {"UNKNOWN_UNITS"}


def test_mirrored_scaled_block_keeps_true_size(tmp_path: Path) -> None:
    doc = new_drawing()
    block = doc.blocks.new("D_SHAPE")
    block.add_lwpolyline([(0, 0, 0), (10, 0, 1), (10, 10, 0), (0, 10, 0)], format="xyb", close=True)
    doc.modelspace().add_blockref("D_SHAPE", (5, 5), {"xscale": -2, "yscale": 2, "rotation": 30})
    part = parse(doc, tmp_path)
    assert part.net_area_mm2 == pytest.approx(400 + 157.08, rel=1e-4)  # 20x20 + half disc r10
    assert part.perimeter_mm == pytest.approx(60 + 31.416, rel=1e-4)


def test_closed_spline_is_approximated(tmp_path: Path) -> None:
    doc = new_drawing()
    circle = ezdxf.math.ConstructionArc((0, 0), 50, 0, 360)
    points = list(circle.vertices(range(0, 361, 10)))
    doc.modelspace().add_spline([(p.x, p.y) for p in points])
    assert parse(doc, tmp_path).net_area_mm2 == pytest.approx(7853.98, rel=0.005)


@pytest.mark.parametrize("code, add", [
    ("DUPLICATE", lambda m: (m.add_circle((50, 50), 5), m.add_circle((50, 50), 5))),
    ("DUPLICATE", lambda m: m.add_lwpolyline([(100, 0), (100, 100), (0, 100), (0, 0)], close=True)),
    ("IGNORED_ENTITY", lambda m: m.add_point((5, 5))),
    ("OUTSIDE_PROFILE", lambda m: m.add_circle((300, 50), 5)),
    ("CROSSES_PROFILE", lambda m: m.add_circle((100, 50), 5)),
    ("NESTED_LOOP", lambda m: (m.add_circle((50, 50), 5), m.add_circle((50, 50), 9))),
    ("BRANCHING", lambda m: [m.add_line(a, b) for a, b in (((10, 10), (20, 10)), ((20, 10), (20, 20)),
                             ((20, 20), (10, 10)), ((20, 10), (30, 10)), ((30, 10), (20, 20)))]),
    ("DIMENSION_MISMATCH", lambda m: m.add_linear_dim((0, -9), (0, 0), (100, 0), text="120").render()),
    ("CONFLICTING_QUANTITY", lambda m: m.add_text("QTY: 7")),
    ("BEND_LINES", lambda m: m.add_line((0, 50), (100, 50), {"layer": "BEND"})),
])
def test_unclear_drawing_raises_flag(tmp_path: Path, code: str, add) -> None:
    doc = square()
    doc.layers.add("BEND")
    add(doc.modelspace())
    assert codes(parse(doc, tmp_path)) == {code}


@pytest.mark.parametrize("text, expected", [
    ("MATERIAL: MILD STEEL\nTHICKNESS: 3\nQUANTITY = 12", ("MS", 3.0, 12)),
    ("Mat: SS 304 2 mm thk, Qty 5 nos", ("SS304", 2.0, 5)),
    ("MATL: AL5052 THK: 0.125 in QTY: 1", ("AL5052", 3.175, 1)),
    ("MAT: MS THK: 1,5 mm", ("MS", 1.5, None)),
    ("MATERIAL: TBD THK: 1/8 QTY: 1,000", (None, None, None)),
    ("MATERIAL:\nREV: B", (None, None, None)),
])
def test_note_reading(text: str, expected: tuple) -> None:
    note = read_note(text, unit_to_mm=1.0)
    assert (note.material, note.thickness_mm, note.quantity) == expected


def test_hidden_entity_is_not_measured(tmp_path: Path) -> None:
    doc = square()
    doc.modelspace().add_circle((50, 50), 10, {"invisible": 1})
    part = parse(doc, tmp_path)
    assert part.net_area_mm2 == pytest.approx(10000) and "hidden" in part.notes[0]


def test_damaged_file_is_repaired_and_flagged(tmp_path: Path) -> None:
    path = tmp_path / "damaged.dxf"
    square().saveas(path)
    path.write_text(path.read_text().replace("  0\nEOF\n", ""))  # an interrupted download looks like this
    assert codes(parse_dxf(path)) == {"DAMAGED_FILE"}


def test_hole_drawn_as_polygon_is_counted_as_a_hole(tmp_path: Path) -> None:
    doc = square()
    circle = ezdxf.math.ConstructionArc((50, 50), 5, 0, 360)
    doc.modelspace().add_lwpolyline([(p.x, p.y) for p in circle.vertices(range(0, 360, 12))], close=True)
    part = parse(doc, tmp_path)
    assert (part.holes, part.slot_count) == ({10.0: 1}, 0)
    assert any("polygon" in note for note in part.notes)


def test_hexagon_is_not_a_round_hole(tmp_path: Path) -> None:
    doc = square()
    circle = ezdxf.math.ConstructionArc((50, 50), 5, 0, 360)
    doc.modelspace().add_lwpolyline([(p.x, p.y) for p in circle.vertices(range(0, 360, 60))], close=True)
    part = parse(doc, tmp_path)
    assert (part.holes, part.slot_count) == ({}, 1)


def test_implausible_size_is_flagged(tmp_path: Path) -> None:
    doc = square(200)
    doc.units = ezdxf.units.M  # a 200 m plate: the unit setting is wrong, not the part
    assert codes(parse(doc, tmp_path)) == {"CHECK_UNITS"}
