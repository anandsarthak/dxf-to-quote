"""DXF-to-Quote review dashboard. Run with: streamlit run app.py"""
from __future__ import annotations

import tempfile
from datetime import date, datetime
from hashlib import md5
from pathlib import Path

import pandas as pd
import streamlit as st

from dxf_parser import PartData, parse_dxf
from make_samples import SAMPLES, make_all
from outputs import approved_total, bom_excel, bom_table, quote_filename, quote_pdf
from pricing import CURRENCY, QuoteLine, approve_clean, load_rates, price_part, with_overrides

COLORS = {"outer": "#1F3A5F", "hole": "#0B7A75", "slot": "#B35C00", "open": "#C62828", "reference": "#9AA5B1"}


@st.cache_data(show_spinner="Measuring drawing...")
def read_part(name: str, data: bytes) -> PartData:
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "part.dxf"
        path.write_bytes(data)
        return parse_dxf(path, name)


def part_svg(part: PartData) -> str:
    """Draw the measured shapes, so the reviewer sees exactly what the program counted."""
    points = [p for _, shape in part.shapes for p in shape]
    left, right = min(p.x for p in points), max(p.x for p in points)
    bottom, top = min(p.y for p in points), max(p.y for p in points)
    pad = 0.05 * max(right - left, top - bottom, 1)
    paths = ""
    for kind, shape in sorted(part.shapes, key=lambda item: item[0] != "outer"):
        line = "M" + "L".join(f"{p.x:.3f} {-p.y:.3f}" for p in shape)
        fill = {"outer": "#DCE6F2", "hole": "white", "slot": "white"}.get(kind, "none")
        dash = 'stroke-dasharray="6 4"' if kind == "reference" else ""
        paths += (f'<path d="{line}" fill="{fill}" stroke="{COLORS[kind]}" stroke-width="2" {dash} '
                  'vector-effect="non-scaling-stroke"/>')
    width, height = right - left + 2 * pad, top - bottom + 2 * pad
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="420" height="{min(420 * height / width, 320):.0f}" '
            f'viewBox="{left - pad} {-top - pad} {width} {height}">{paths}</svg>')


def load_parts() -> list[tuple[str, PartData]]:
    """Return (widget key, part) for the chosen samples or uploads."""
    if st.sidebar.radio("Drawings", ["Sample parts", "Upload DXF"]) == "Sample parts":
        paths = sorted(SAMPLES.glob("*.dxf")) or make_all()
        chosen = st.sidebar.multiselect("Samples", paths, default=paths, format_func=lambda p: p.stem)
        files = [(p.stem, p.read_bytes()) for p in chosen]
    else:
        uploads = st.sidebar.file_uploader("DXF files", type="dxf", accept_multiple_files=True)
        files = [(Path(u.name).stem, u.getvalue()) for u in uploads]
    parts = []
    for index, (name, data) in enumerate(files):
        try:
            parts.append((f"{name}|{index}{md5(data).hexdigest()[:8]}", read_part(name, data)))
        except Exception:  # one unreadable upload must not stop the other parts
            st.error(f"{name}: not a readable DXF file, so it is not in this quote")
    return parts


def review_part(key: str, part: PartData, rates) -> QuoteLine:
    """One card: preview on the left, editable values, price and decision on the right."""
    with st.container(border=True):
        picture, details = st.columns([2, 3], gap="large")
        with details:
            st.subheader(part.name)
            materials = sorted({*rates.material, *([part.material] if part.material else [])})
            first, second, third = st.columns(3)
            material = first.selectbox("Material", materials, key=f"{key}|material", placeholder="Choose",
                                       index=materials.index(part.material) if part.material else None)
            thickness = second.number_input("Thickness (mm)", 0.0, value=part.thickness_mm, step=0.5,
                                            key=f"{key}|thickness")
            quantity = third.number_input("Quantity", 1, value=part.quantity, step=1, key=f"{key}|quantity")
            line = price_part(with_overrides(part, material, thickness, quantity), rates)
            if part.net_area_mm2 is not None:
                st.write(f"Net area **{part.net_area_mm2:,.1f} mm²**, cut length **{part.total_cut_mm:,.1f} mm**, "
                         f"holes **{part.hole_text}**, slots **{part.slot_count}**")
            if line.line_total is not None:
                st.write(f"Unit price **{CURRENCY} {line.unit_price:,.2f}**, "
                         f"line total **{CURRENCY} {line.line_total:,.2f}**")
            if line.flags:
                st.warning("Needs review\n" + "\n".join(f"- {f.message}" for f in line.flags))
            for note in part.notes:
                st.caption(note)
            priced = line.line_total is not None
            if priced:
                line.status = st.radio("Decision", ["Pending", "Approved", "Rejected"], horizontal=True,
                                       key=f"{key}|status")
            else:
                line.status = st.radio("Decision (no price, so it cannot be approved)", ["Pending", "Rejected"],
                                       horizontal=True, key=f"{key}|status_unpriced")
        with picture:
            if part.shapes:
                st.image(part_svg(part))
            if part.width_mm:
                st.caption(f"{part.width_mm:g} x {part.height_mm:g} mm")
    return line


def approve_all_clean(parts: list[tuple[str, PartData]], rates) -> None:
    for key, part in parts:
        edits = [st.session_state[f"{key}|{name}"] for name in ("material", "thickness", "quantity")]
        if approve_clean([price_part(with_overrides(part, *edits), rates)])[0].status == "Approved":
            st.session_state[f"{key}|status"] = "Approved"


def show_accuracy() -> None:
    """Hand calculations next to live program values. Nothing here is stored: the drawings are measured again."""
    st.header("Accuracy check")
    st.caption("Three sample drawings, worked out by hand from their dimensions and measured by the program.")
    checks = pd.read_csv(SAMPLES / "hand_calculations.csv")
    parts = {name: read_part(name, (SAMPLES / f"{name}.dxf").read_bytes()) for name in checks["sample"].unique()}
    measure = {"Net area (mm²)": lambda p: p.net_area_mm2, "Outer perimeter (mm)": lambda p: p.perimeter_mm,
               "Number of holes": lambda p: p.hole_count, "Hole cut length (mm)": lambda p: p.hole_cut_mm,
               "Slot cut length (mm)": lambda p: p.slot_cut_mm}
    rows = []
    for check in checks.itertuples():
        value = measure[check.measurement](parts[check.sample])
        digits = 0 if check.measurement.startswith("Number") else 2
        rows.append({"Drawing": check.sample, "Measurement": check.measurement, "Hand calculation": check.working,
                     "By hand": f"{check.by_hand:,.{digits}f}", "Program": f"{value:,.{digits}f}",
                     "Difference": f"{abs(round(value, digits) - check.by_hand):.2f}"})
    st.table(pd.DataFrame(rows).set_index("Drawing"))


def main() -> None:
    st.set_page_config(page_title="DXF-to-Quote", layout="wide")
    st.title("DXF-to-Quote")
    st.caption("Measures each drawing with geometry, prices it from a rate table, and flags anything unclear. "
               "Sample rates only. Uploaded files are deleted after reading.")
    rates, parts = load_rates(), load_parts()
    st.session_state.setdefault("quote_number", f"Q-{datetime.now():%Y%m%d-%H%M}")
    quote_number = st.sidebar.text_input("Quote number", key="quote_number")
    quote_tab, accuracy_tab = st.tabs(["Quote", "Accuracy check"])
    with accuracy_tab:
        show_accuracy()
    with quote_tab:
        show_quote(parts, rates, quote_number)


def show_quote(parts: list[tuple[str, PartData]], rates, quote_number: str) -> None:
    if not parts:
        st.info("Add at least one DXF file in the sidebar.")
        return
    summary = st.container()
    st.header("Review parts")
    st.button("Approve all parts without flags", key="approve_clean", type="primary",
              on_click=approve_all_clean, args=(parts, rates))
    st.caption("Blue: outer profile. Teal: hole. Orange: slot. Red: problem. Grey dashes: reference, not cut.")
    lines = [review_part(key, part, rates) for key, part in parts]

    columns = summary.columns(4)
    columns[0].metric("Parts read", len(lines))
    columns[1].metric("Flagged", sum(bool(line.flags) for line in lines))
    columns[2].metric("Approved", sum(line.status == "Approved" for line in lines))
    columns[3].metric("Approved total", f"{CURRENCY} {approved_total(lines):,.2f}")

    st.header("Bill of materials")
    table = bom_table(lines)
    shown = table.map(lambda v: "" if v is None else f"{v:,.2f}" if isinstance(v, float) else str(v))
    shade = [["background-color: #FFE699" if line.flags else ""] * len(table.columns) for line in lines]
    st.dataframe(shown.style.apply(lambda row: shade[row.name], axis=1), hide_index=True)

    ready = any(line.status == "Approved" for line in lines)
    excel, pdf = st.columns(2)
    excel.download_button("Download BOM (Excel)", bom_excel(lines, quote_number), "bom.xlsx", width="stretch")
    pdf.download_button("Download quote (PDF)", quote_pdf(lines, quote_number, date.today()),
                        quote_filename(quote_number), disabled=not ready, width="stretch",
                        help=None if ready else "Approve at least one part first")


main()
