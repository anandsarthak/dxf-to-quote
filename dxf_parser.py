"""Read a 2D DXF part drawing and measure it with plain geometry. No AI, no guessing.

Every line, arc and polyline becomes a Contour: a list of (x, y, bulge) vertices in mm. A bulge is the
DXF way to store an arc between two vertices, so area and length stay exact instead of approximated.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from math import atan, cos, dist, hypot, pi, radians, sin, tan
from pathlib import Path
from typing import Iterable, Iterator, NamedTuple

import ezdxf
from ezdxf import recover, units
from ezdxf.document import Drawing
from ezdxf.entities import DXFEntity
from ezdxf.math import Vec2, Vec3, is_point_in_polygon_2d

JOIN_TOLERANCE_MM = 0.01  # end points closer than this count as connected
MAX_PART_MM = 6000  # longer than a standard sheet: more likely a wrong unit setting
REFERENCE_NAME = re.compile(
    r"(^|[^A-Z])(CENT(ER|RE)|CONSTRUCTION|HIDDEN|DASHED|PHANTOM|DIM|DIMENSIONS?|NOTES?|TEXT|TITLE|BORDER|FRAME|"
    r"DEFPOINTS|BEND)", re.I)
MATERIAL_ALIASES = {"MILDSTEEL": "MS", "AISI304": "SS304", "304SS": "SS304"}
NOT_A_MATERIAL = {"TBD", "TBC", "NA", "N/A", "NONE", "UNKNOWN"}
NOTE_FIELDS = ("material", "thickness", "quantity")


class Flag(NamedTuple):
    code: str
    message: str


@dataclass
class Contour:
    vertices: list[tuple[float, float, float]]
    closed: bool = False

    def segments(self) -> Iterator[tuple[tuple, tuple]]:
        ends = self.vertices[1:] + self.vertices[:1] if self.closed else self.vertices[1:]
        return zip(self.vertices, ends)

    def length(self) -> float:
        total = 0.0
        for (x1, y1, bulge), (x2, y2, _) in self.segments():
            chord, angle = hypot(x2 - x1, y2 - y1), 4 * atan(abs(bulge))
            total += chord if angle < 1e-9 else chord / (2 * sin(angle / 2)) * angle
        return total

    def area(self) -> float:
        total = 0.0
        for (x1, y1, bulge), (x2, y2, _) in self.segments():
            total += (x1 * y2 - x2 * y1) / 2
            angle = 4 * atan(bulge)
            if abs(angle) > 1e-9:  # add the circular segment between chord and arc
                radius = hypot(x2 - x1, y2 - y1) / (2 * sin(angle / 2))
                total += radius**2 * (angle - sin(angle)) / 2
        return abs(total)

    def points(self, step_deg: float = 5) -> list[Vec2]:
        """Outline as plain points, for the preview and inside/outside tests."""
        result = [Vec2(self.vertices[0][:2])]
        for (x1, y1, bulge), (x2, y2, _) in self.segments():
            start, end = Vec2(x1, y1), Vec2(x2, y2)
            angle = 4 * atan(bulge)
            if abs(angle) > 1e-9 and not start.isclose(end):
                center = arc_center(start, end, bulge)
                steps = max(2, int(abs(angle) / radians(step_deg)) + 1)
                result += [center + (start - center).rotate(angle * i / steps) for i in range(1, steps)]
            result.append(end)
        return result

    def reversed(self) -> Contour:
        flipped = self.vertices[::-1]
        bulges = [-v[2] for v in flipped[1:]] + [0.0]
        return Contour([(x, y, b) for (x, y, _), b in zip(flipped, bulges)])

    def circle_diameter(self) -> float | None:
        """Diameter if every segment lies on one common circle, else None."""
        circles = []
        for (x1, y1, bulge), (x2, y2, _) in self.segments():
            if hypot(x2 - x1, y2 - y1) < JOIN_TOLERANCE_MM:
                continue
            if abs(bulge) < 1e-9:
                return None
            center = arc_center(Vec2(x1, y1), Vec2(x2, y2), bulge)
            circles.append((center, center.distance(Vec2(x1, y1))))
        same = all(c.distance(circles[0][0]) < 0.02 and abs(r - circles[0][1]) < 0.02 for c, r in circles)
        return round(2 * circles[0][1], 2) if same else None

    def polygon_diameter(self) -> float | None:
        """Diameter if this is a circle exported as many short straight sides, else None."""
        corners = [Vec2(x, y) for x, y, _ in self.vertices]
        if len(corners) < 12 or any(abs(bulge) > 1e-9 for _, _, bulge in self.vertices):
            return None
        radii = [corner.distance(Vec2.sum(corners) / len(corners)) for corner in corners]
        return round(sum(radii) * 2 / len(radii), 1) if max(radii) - min(radii) < 0.005 * max(radii) else None


@dataclass
class NoteData:
    material: str | None = None
    thickness_mm: float | None = None
    quantity: int | None = None
    flags: list[Flag] = field(default_factory=list)


@dataclass
class PartData:
    name: str
    units: str = "mm"
    width_mm: float | None = None
    height_mm: float | None = None
    net_area_mm2: float | None = None  # outer profile minus holes and slots
    perimeter_mm: float | None = None  # outer profile only
    holes: dict[float, int] = field(default_factory=dict)  # diameter -> count
    hole_cut_mm: float = 0.0
    slot_count: int = 0  # any internal cut-out that is not round
    slot_cut_mm: float = 0.0
    material: str | None = None
    thickness_mm: float | None = None
    quantity: int | None = None
    flags: list[Flag] = field(default_factory=list)  # needs a human
    notes: list[str] = field(default_factory=list)  # for information only
    shapes: list[tuple[str, list[Vec2]]] = field(default_factory=list)  # (kind, points) for the preview

    def flag(self, code: str, message: str) -> None:
        self.flags.append(Flag(code, message))

    @property
    def hole_count(self) -> int:
        return sum(self.holes.values())

    @property
    def total_cut_mm(self) -> float | None:
        return None if self.perimeter_mm is None else self.perimeter_mm + self.hole_cut_mm + self.slot_cut_mm

    @property
    def hole_text(self) -> str:
        return ", ".join(f"{count} x {diameter:g} mm" for diameter, count in sorted(self.holes.items())) or "-"


def arc_center(start: Vec2, end: Vec2, bulge: float) -> Vec2:
    return start.lerp(end) + (end - start).orthogonal() * ((1 - bulge**2) / (4 * bulge))


# ---------- text notes ----------

def read_note(text: str, unit_to_mm: float) -> NoteData:
    """Pull material, thickness and quantity out of drawing text. Unclear values stay None and get a flag."""
    text = re.sub(r"(?<=\d),(?=\d{1,2}[ \t]*MM)", ".", text.upper())  # 1,5 mm -> 1.5 mm
    number, unit = r"(?<![\d./,])(\d+(?:\.\d+)?)(?![\d/]|[.,]\d)", r"[ \t]*(MM\b|IN\b|INCH\b|\")"
    found: dict[str, set] = {name: set() for name in NOTE_FIELDS}

    for raw in re.findall(r"\bMAT(?:ERIAL|L)?\b\.?[ \t]*[:=\-][ \t]*([A-Z0-9][A-Z0-9 .\-/]*)", text):
        raw = re.split(rf"\s*(?:{number}{unit}|\bTHK|\bTHICK|\bQTY|\bQUANTITY)", raw)[0]
        material = normalise_material(raw)
        if material and material not in NOT_A_MATERIAL:
            found["material"].add(material)
    sizes = re.findall(rf"\b(?:THK|THICK(?:NESS)?)\b\.?[ \t]*[:=]?[ \t]*{number}(?:{unit})?", text)
    sizes += re.findall(rf"{number}{unit}[ \t]*(?:THK|THICK)", text)
    sizes += re.findall(rf"\bMAT[^\n]*?{number}{unit}", text)
    for value, size_unit in sizes:
        factor = unit_to_mm if not size_unit else 1.0 if size_unit == "MM" else 25.4
        found["thickness"].add(round(float(value) * factor, 4))
    found["quantity"] = {int(q) for q in re.findall(
        r"\b(?:QTY|QUANTITY)\b\.?[ \t]*[:=]?[ \t]*(\d+)(?![\d/]|[.,]\d)", text)}

    found = {name: {v for v in values if v} for name, values in found.items()}
    note = NoteData(*(next(iter(found[name])) if len(found[name]) == 1 else None for name in NOTE_FIELDS))
    for name in NOTE_FIELDS:
        if not found[name]:
            note.flags.append(missing_flag(name))
        elif len(found[name]) > 1:
            values = ", ".join(str(v) for v in sorted(found[name]))
            note.flags.append(Flag(f"CONFLICTING_{name.upper()}", f"Drawing gives more than one {name}: {values}"))
    return note


def normalise_material(raw: str) -> str:
    key = re.sub(r"[\s.]+", "", raw.upper())
    return MATERIAL_ALIASES.get(key, key)


def count(number: int, thing: str) -> str:
    return f"{number} {thing}" if number == 1 else f"{number} {thing}s"


def missing_flag(name: str) -> Flag:
    return Flag(f"MISSING_{name.upper()}", f"No clear {name} on the drawing")


# ---------- DXF entities to contours ----------

def explode(entities: Iterable[DXFEntity], doc: Drawing, reference: str = "") -> Iterator[tuple[DXFEntity, str]]:
    """Yield (entity, reason) with blocks exploded. A non-empty reason means reference geometry, not cut."""
    for entity in entities:
        layer, linetype = entity.dxf.get("layer", "0"), entity.dxf.get("linetype", "BYLAYER")
        style = doc.layers.get(layer) if layer in doc.layers else None
        if linetype.upper() == "BYLAYER" and style:
            linetype = style.dxf.linetype
        reason = reference
        if entity.dxf.get("invisible", 0):
            reason = reason or "hidden entity"
        elif style and (style.is_off() or style.is_frozen()):
            reason = reason or f"hidden layer {layer}"
        elif REFERENCE_NAME.search(layer):
            reason = reason or f"layer {layer}"
        elif REFERENCE_NAME.search(linetype):
            reason = reason or f"linetype {linetype}"
        if entity.dxftype() == "INSERT" and entity.block() is not None:
            for insert in entity.multi_insert() if entity.mcount > 1 else [entity]:
                yield from ((attrib, reason) for attrib in insert.attribs)
                yield from explode(insert.virtual_entities(), doc, reason)
        else:
            yield entity, reason


def to_contour(entity: DXFEntity, scale: float) -> Contour | None:
    """Convert one entity to a Contour in mm, or None if this entity type is not supported."""
    kind = entity.dxftype()
    if kind == "LINE":
        raw, closed = [(entity.dxf.start, 0.0), (entity.dxf.end, 0.0)], False
    elif kind in ("CIRCLE", "ARC"):
        start, sweep = (0.0, 360.0) if kind == "CIRCLE" else (
            entity.dxf.start_angle, (entity.dxf.end_angle - entity.dxf.start_angle) % 360 or 360.0)
        closed = sweep == 360.0
        bulge = tan(radians(sweep / 2) / 4)  # two half arcs, so a full circle works too
        angles = [radians(start + sweep * i / 2) for i in range(2 if closed else 3)]
        center, radius = entity.dxf.center, entity.dxf.radius
        raw = [(center + Vec3(cos(a), sin(a)) * radius, bulge) for a in angles]
    elif kind == "LWPOLYLINE":
        raw, closed = [(Vec3(x, y), b) for x, y, b in entity.get_points("xyb")], entity.closed
    elif kind == "POLYLINE" and (entity.is_2d_polyline or entity.is_3d_polyline):
        real = [v for v in entity.vertices if not v.dxf.flags & 16]  # 16 = spline control point
        raw, closed = [(v.dxf.location, v.dxf.get("bulge", 0.0)) for v in real], entity.is_closed
    elif kind in ("SPLINE", "ELLIPSE"):
        raw, closed = [(p, 0.0) for p in entity.flattening(0.005 / scale)], False
    else:
        return None
    direction = 1.0
    if kind in ("CIRCLE", "ARC", "LWPOLYLINE") or (kind == "POLYLINE" and entity.is_2d_polyline):
        direction = entity.dxf.extrusion.z  # -1 for mirrored entities: arcs turn the other way
        raw = [(entity.ocs().to_wcs(p), b * direction) for p, b in raw]
    if abs(abs(direction) - 1) > 1e-6 or len({round(p.z, 4) for p, _ in raw}) > 1:
        return None  # tilted or 3D geometry cannot be measured in plan view
    contour = Contour([(p.x * scale, p.y * scale, b) for p, b in raw], closed)
    if not closed and len(raw) > 2 and dist(contour.vertices[0][:2], contour.vertices[-1][:2]) < JOIN_TOLERANCE_MM:
        contour = Contour(contour.vertices[:-1], True)
    return contour


def contour_key(contour: Contour) -> tuple:
    """Same key for the same geometry, whichever way it was drawn."""
    if contour.closed:
        return tuple(round(v, 1) for v in (contour.area(), contour.length(), *bounds(contour.points())))
    keys = [tuple((round(x, 2), round(y, 2), round(b, 3)) for x, y, b in c.vertices[:-1])
            + (tuple(round(v, 2) for v in c.vertices[-1][:2]),) for c in (contour, contour.reversed())]
    return min(keys)


def drop_duplicates(contours: list[Contour]) -> tuple[list[Contour], int]:
    unique = list({contour_key(c): c for c in reversed(contours)}.values())[::-1]
    return unique, len(contours) - len(unique)


def join_contours(edges: list[Contour]) -> tuple[list[Contour], list[Contour], bool]:
    """Join open pieces end to end. Returns (closed loops, leftover open pieces, branching found)."""
    grid: dict[tuple[int, int], int] = {}
    nodes: list[tuple[float, float]] = []

    def node_id(x: float, y: float) -> int:
        col, row = round(x / JOIN_TOLERANCE_MM), round(y / JOIN_TOLERANCE_MM)
        for cell in ((col + i, row + j) for i in (0, -1, 1) for j in (0, -1, 1)):
            if cell in grid and dist(nodes[grid[cell]], (x, y)) <= JOIN_TOLERANCE_MM:
                return grid[cell]
        nodes.append((x, y))
        grid[col, row] = len(nodes) - 1
        return len(nodes) - 1

    ends = [(node_id(*e.vertices[0][:2]), node_id(*e.vertices[-1][:2])) for e in edges]
    links: dict[int, set[int]] = defaultdict(set)
    for index, pair in enumerate(ends):
        for node in pair:
            links[node].add(index)

    # Peel off dead ends until only complete loops are left.
    open_ids: set[int] = set()
    queue = [node for node in links if len(links[node]) == 1]
    while queue:
        node = queue.pop()
        if len(links[node]) == 1:
            index = links[node].pop()
            other = ends[index][0] if ends[index][1] == node else ends[index][1]
            links[other].discard(index)
            open_ids.add(index)
            queue.append(other)

    loops, branching, todo = [], False, set(range(len(edges))) - open_ids
    while todo:
        index = min(todo)
        start = node = ends[index][0]
        path, vertices = [], []
        while index is not None:
            todo.discard(index)
            path.append(index)
            forward = ends[index][0] == node
            vertices += (edges[index] if forward else edges[index].reversed()).vertices[:-1]
            node = ends[index][1] if forward else ends[index][0]
            index = min(links[node] & todo, default=None) if node != start else None
        if node == start and all(len(links[n]) == 2 for i in path for n in ends[i]):
            loops.append(Contour(vertices, True))
        else:
            branching = True
            open_ids.update(path)
    return loops, [edges[i] for i in sorted(open_ids)], branching


def relation(inner: list[Vec2], outer: list[Vec2]) -> str:
    """Is a loop 'inside', 'outside' or 'crossing' another loop?"""
    sides = {is_point_in_polygon_2d(p, outer, abs_tol=1e-6) for p in inner} - {0}
    return "crossing" if len(sides) > 1 else "outside" if sides == {-1} else "inside"


# ---------- main entry point ----------

def parse_dxf(path: str | Path, name: str | None = None) -> PartData:
    """Measure one drawing. Anything uncertain is returned as a flag, never filled in."""
    path = Path(path)
    part = PartData(name or path.stem)
    try:
        doc = ezdxf.readfile(path)
    except (ezdxf.DXFError, ValueError):
        doc, _ = recover.readfile(path)
        part.flag("DAMAGED_FILE", "File had structure errors and was repaired; check the preview")

    unit = doc.header.get("$INSUNITS", 0)
    try:
        scale = units.conversion_factor(unit, units.MM) if unit else 0.0
    except (ValueError, KeyError, IndexError):
        scale = 0.0
    part.units = units.unit_name(unit) if scale else "unknown"
    if not scale:
        scale = 1.0
        part.flag("UNKNOWN_UNITS", "Drawing units are not set; measured as mm")

    texts: list[str] = []
    contours: list[Contour] = []
    skipped, ignored = Counter(), Counter()
    zero_length = bend_lines = 0
    for entity, reason in explode(doc.modelspace(), doc):
        kind = entity.dxftype()
        if kind in ("TEXT", "MTEXT"):
            texts.append(entity.plain_text())
        elif kind == "ATTRIB":
            texts.append(f"{entity.dxf.tag}: {entity.plain_text()}")
        elif kind == "DIMENSION":
            check_dimension(entity, part)
        elif kind != "ATTDEF":
            contour = to_contour(entity, scale)
            if reason:
                skipped[reason] += 1
                bend_lines += "BEND" in reason.upper()
                if contour and len(contour.vertices) > 1:
                    part.shapes.append(("reference", contour.points()))
            elif contour is None:
                ignored[kind] += 1
            elif len(contour.vertices) < 2 or contour.length() < JOIN_TOLERANCE_MM:
                zero_length += 1
            else:
                contours.append(contour)
                if kind in ("SPLINE", "ELLIPSE"):
                    part.notes.append(f"{kind.title()} approximated within 0.005 mm")

    contours, repeated_pieces = drop_duplicates(contours)
    joined, open_pieces, branching = join_contours([c for c in contours if not c.closed])
    loops, repeated_loops = drop_duplicates([c for c in contours if c.closed] + joined)
    open_pieces += [c for c in loops if c.area() < 0.001]  # folded flat: closed on paper, but no area
    loops = [c for c in loops if c.area() >= 0.001]
    duplicates = repeated_pieces + repeated_loops

    if branching:
        part.flag("BRANCHING", "Lines meet at a junction, so the cut path is unclear; that geometry is not measured")
    elif open_pieces:
        part.flag("OPEN_CONTOUR", f"Open contour: {count(len(open_pieces), 'piece')} not forming a closed loop")
    if zero_length:
        part.flag("ZERO_LENGTH", f"Ignored {count(zero_length, 'zero-length line')}")
    if duplicates:
        part.flag("DUPLICATE", f"Removed {count(duplicates, 'duplicate shape')}, each counted once")
    if ignored:
        part.flag("IGNORED_ENTITY", "Not measured: " + ", ".join(f"{k} x{n}" for k, n in sorted(ignored.items())))
    if bend_lines:
        part.flag("BEND_LINES", f"Found {count(bend_lines, 'bend line')}; bending is not priced")
    part.notes = sorted(set(part.notes))
    part.notes += [f"Skipped {count(n, 'reference shape')} ({why})" for why, n in skipped.items()]
    part.shapes += [("open", piece.points()) for piece in open_pieces]

    measure_loops(part, loops)
    note = read_note("\n".join(texts), scale)
    part.material, part.thickness_mm, part.quantity = note.material, note.thickness_mm, note.quantity
    part.flags += note.flags
    return part


def measure_loops(part: PartData, loops: list[Contour]) -> None:
    """The largest closed loop is the outer profile; loops inside it are holes and slots."""
    if not loops:
        part.flag("NO_PROFILE", "No closed outer profile, so area and cut length cannot be measured")
        return
    loops = sorted(loops, key=Contour.area, reverse=True)
    outer, outline = loops[0], loops[0].points()
    left, bottom, right, top = bounds(outer.points(0.5))
    part.width_mm, part.height_mm = round(right - left, 2), round(top - bottom, 2)
    part.perimeter_mm = outer.length()
    part.shapes.append(("outer", outline))
    if not 2 <= max(part.width_mm, part.height_mm) <= MAX_PART_MM:
        part.flag("CHECK_UNITS", f"Part measures {part.width_mm:,g} x {part.height_mm:,g} mm: are the units right?")
    removed, polygons, counts, holes = 0.0, 0, Counter(), Counter()
    cutouts: list[tuple[list[Vec2], tuple]] = []
    for loop in loops[1:]:
        points = loop.points()
        side = relation(points, outline)
        if side == "inside":  # compare with larger cut-outs, skipping those whose boxes do not overlap
            x1, y1, x2, y2 = box = bounds(points)
            near = [p for p, b in cutouts if b[0] <= x2 and b[2] >= x1 and b[1] <= y2 and b[3] >= y1]
            side = "nested" if any(relation(points, other) != "outside" for other in near) else side
        if side != "inside":
            counts[side] += 1
            part.shapes.append(("open", points))
            continue
        cutouts.append((points, box))
        diameter = loop.circle_diameter() or loop.polygon_diameter()
        polygons += diameter is not None and not loop.circle_diameter()
        removed += loop.area()
        if diameter:
            holes[diameter] += 1
            part.hole_cut_mm += loop.length()
        else:
            part.slot_count += 1
            part.slot_cut_mm += loop.length()
        part.shapes.append(("hole" if diameter else "slot", points))
    if polygons:
        part.notes.append(f"Read {count(polygons, 'many-sided polygon')} as round holes")
    part.holes = dict(holes)
    part.net_area_mm2 = outer.area() - removed
    if counts["outside"]:
        part.flag("OUTSIDE_PROFILE", f"Found {count(counts['outside'], 'loop')} outside the main part: second view?")
    if counts["crossing"]:
        part.flag("CROSSES_PROFILE", f"Not measured: {count(counts['crossing'], 'loop')} crossing the outer profile")
    if counts["nested"]:
        part.flag("NESTED_LOOP", f"Found {count(counts['nested'], 'loop')} inside a cut-out: countersink or thread?")


def bounds(points: list[Vec2]) -> tuple[float, float, float, float]:
    xs, ys = [p.x for p in points], [p.y for p in points]
    return min(xs), min(ys), max(xs), max(ys)


def check_dimension(entity: DXFEntity, part: PartData) -> None:
    """Compare the number printed on a dimension with the length it actually spans."""
    if entity.dimtype not in (0, 1, 3, 4):  # linear, aligned, diameter, radius
        return
    measured = float(entity.get_measurement())
    printed = re.fullmatch(r"(?:%%C|[RØ⌀])?\s*(\d+(?:\.\d+)?)\s*(?:MM)?", entity.dxf.get("text", "").strip().upper())
    shown = float(printed[1]) if printed else measured * entity.override().get("dimlfac", 1.0)
    if abs(shown - measured) > 0.005 * max(shown, measured):
        part.flag("DIMENSION_MISMATCH", f"Dimension reads {shown:g} but the drawing measures {measured:g}")
