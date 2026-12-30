"""Write the BOM workbook and the one-page quote PDF."""
from __future__ import annotations

import re
from datetime import date, timedelta
from io import BytesIO
from xml.sax.saxutils import escape

import pandas as pd
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import KeepInFrame, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from dxf_parser import count
from pricing import CURRENCY, QuoteLine

COMPANY = "Your Company Name"
COMPANY_DETAILS = "Street address, City | sales@example.com"
VALID_DAYS = 15
NAVY, AMBER, GREY = "1F3A5F", "FFE699", "5F6B7A"


def approved_total(lines: list[QuoteLine]) -> float:
    return round(sum(line.line_total or 0 for line in lines if line.status == "Approved"), 2)


def bom_table(lines: list[QuoteLine]) -> pd.DataFrame:
    """One row per part. Unknown values stay blank."""
    rows = []
    for line in lines:
        p = line.part
        rows.append({
            "Part": p.name, "Status": line.status, "Material": p.material, "Thickness (mm)": p.thickness_mm,
            "Quantity": p.quantity, "Width (mm)": p.width_mm, "Height (mm)": p.height_mm,
            "Net area (mm2)": p.net_area_mm2, "Outer perimeter (mm)": p.perimeter_mm, "Holes": p.hole_text,
            "Hole count": p.hole_count, "Hole cut length (mm)": p.hole_cut_mm, "Slots": p.slot_count,
            "Slot cut length (mm)": p.slot_cut_mm, "Total cut length (mm)": p.total_cut_mm,
            "Weight each (kg)": line.weight_kg, f"Material each ({CURRENCY})": line.material_cost,
            f"Cutting each ({CURRENCY})": line.cutting_cost, f"Hole charge each ({CURRENCY})": line.hole_cost,
            f"Setup per line ({CURRENCY})": line.setup_fee, f"Cost each incl. setup ({CURRENCY})": line.unit_cost,
            "Margin (% of price)": line.margin_pct, f"Unit price ({CURRENCY})": line.unit_price,
            f"Line total ({CURRENCY})": line.line_total,
            "Flags": "; ".join(f.message for f in line.flags), "Notes": "; ".join(p.notes),
        })
    return pd.DataFrame(rows, dtype=object)  # object keeps quantities whole and blanks empty


def bom_excel(lines: list[QuoteLine], quote_number: str) -> bytes:
    table = bom_table(lines)
    weight = sum(line.weight_kg * line.part.quantity for line in lines
                 if line.status == "Approved" and line.weight_kg and line.part.quantity)
    summary = pd.DataFrame([
        ("Quote number", quote_number), ("Parts read", len(lines)),
        ("Parts flagged", sum(bool(line.flags) for line in lines)),
        *((f"Parts {s.lower()}", sum(line.status == s for line in lines)) for s in ("Approved", "Pending", "Rejected")),
        ("Pieces, approved lines", sum(line.part.quantity or 0 for line in lines if line.status == "Approved")),
        ("Weight, approved lines (kg)", round(weight, 2)),
        (f"Quote total, approved lines ({CURRENCY})", approved_total(lines)),
    ], columns=["Summary", "Value"])
    buffer = BytesIO()
    with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
        table.to_excel(writer, sheet_name="BOM", index=False)
        summary.to_excel(writer, sheet_name="Summary", index=False)
        bom, totals = writer.sheets["BOM"], writer.sheets["Summary"]
        for sheet in (bom, totals):
            for cell in sheet[1]:
                cell.font = Font(name="Calibri", bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor=NAVY)
                cell.alignment = Alignment(wrap_text=True, vertical="center")
        for row, line in zip(bom.iter_rows(min_row=2), lines):
            for cell in row:
                is_text = isinstance(cell.value, str)
                cell.alignment = Alignment("left" if is_text else "right", "top", wrap_text=True, indent=int(is_text))
                if isinstance(cell.value, float):
                    cell.number_format = "#,##0.000" if "kg" in table.columns[cell.column - 1] else "#,##0.00"
                elif isinstance(cell.value, str):
                    cell.data_type = "s"  # a file name starting with "=" must not become a formula
                if line.flags:
                    cell.fill = PatternFill("solid", fgColor=AMBER)
        for index, title in enumerate(table.columns, 1):
            wide = {"Part": 18, "Holes": 16, "Flags": 60, "Notes": 45}
            bom.column_dimensions[get_column_letter(index)].width = wide.get(title, 13)
        bom.page_setup.orientation, bom.page_setup.fitToHeight = "landscape", 0
        bom.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        bom.freeze_panes, bom.row_dimensions[1].height = "B2", 45
        totals.column_dimensions["A"].width, totals.column_dimensions["B"].width = 42, 20
        totals.cell(totals.max_row, 2).number_format = "#,##0.00"
        for cell in totals["B"]:
            cell.alignment = Alignment(horizontal="right")
    return buffer.getvalue()


def quote_filename(quote_number: str) -> str:
    return f"quote_{re.sub(r'[^A-Za-z0-9._-]+', '-', quote_number).strip('-') or 'draft'}.pdf"


def quote_pdf(lines: list[QuoteLine], quote_number: str, issued: date) -> bytes:
    """One A4 page. Only approved lines are priced; every flagged part is listed underneath."""
    def text(value: str, size: float = 9, color: str = "222222", bold: bool = False, align: int = 0) -> Paragraph:
        font = "Helvetica-Bold" if bold else "Helvetica"
        return Paragraph(escape(value), ParagraphStyle("s", fontName=font, fontSize=size, leading=size * 1.35,
                                                       textColor=colors.HexColor(f"#{color}"), alignment=align))

    def day(value: date) -> str:
        return f"{value.day} {value:%b %Y}"

    head = Table([[[text(COMPANY, 16, NAVY, True), text(COMPANY_DETAILS, 9, GREY)],
                   [text("QUOTATION", 16, NAVY, True, 2), text(f"No. {quote_number}", align=2),
                    text(f"Date: {day(issued)}", align=2),
                    text(f"Valid until: {day(issued + timedelta(days=VALID_DAYS))} ({VALID_DAYS} days)", align=2)]]],
                 colWidths=[95 * mm, 79 * mm], style=[("VALIGN", (0, 0), (-1, -1), "TOP")])
    rows = [[text(h, 9, "FFFFFF", True, a) for h, a in
             (("Part", 0), ("Description", 0), ("Qty", 2), (f"Unit ({CURRENCY})", 2), (f"Total ({CURRENCY})", 2))]]
    for line in lines:
        if line.status == "Approved" and line.line_total is not None:
            p = line.part
            features = f", holes {p.hole_text}" if p.holes else ""
            features += f", {count(p.slot_count, 'slot')}" if p.slot_count else ""
            about = f"{p.material} {p.thickness_mm:g} mm, {p.width_mm:g} x {p.height_mm:g} mm{features}"
            rows.append([text(p.name), text(about), text(str(p.quantity), align=2),
                         text(f"{line.unit_price:,.2f}", align=2), text(f"{line.line_total:,.2f}", align=2)])
    rows.append(["", "", "", text("Total", 10, NAVY, True, 2),
                 text(f"{CURRENCY} {approved_total(lines):,.2f}", 10, NAVY, True, 2)])
    items = Table(rows, colWidths=[32 * mm, 72 * mm, 14 * mm, 25 * mm, 31 * mm], repeatRows=1, style=TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor(f"#{NAVY}")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 1), (-1, -2), 0.4, colors.HexColor("#D5DAE1")),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story = [head, Spacer(1, 10 * mm), items, Spacer(1, 3 * mm),
             text("Prices exclude tax and freight.", 8, GREY), Spacer(1, 8 * mm),
             text("Items flagged for review", 11, NAVY, True), Spacer(1, 2 * mm)]
    flagged = [line for line in lines if line.flags]
    for line in flagged:
        state = "included above" if line.status == "Approved" else "not included in the total"
        story += [text(f"{line.part.name} ({state})", bold=True),
                  text("; ".join(f.message for f in line.flags), 9, GREY), Spacer(1, 2 * mm)]
    if not flagged:
        story.append(text("None.", 9, GREY))
    buffer = BytesIO()
    page = SimpleDocTemplate(buffer, pagesize=A4, title=f"Quotation {quote_number}", author=COMPANY,
                             leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=18 * mm)
    page.build([KeepInFrame(page.width - 1, page.height - 12, story, mode="shrink")])  # always one page
    return buffer.getvalue()
