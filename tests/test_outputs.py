"""The Excel and PDF must show the same money as the pricing code, on one page, with flags visible."""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import date
from io import BytesIO

import openpyxl
import pytest
from pypdf import PdfReader

from dxf_parser import parse_dxf
from make_samples import make_all
from outputs import bom_excel, quote_filename, quote_pdf
from pricing import QuoteLine, approve_clean, load_rates, price_part


@pytest.fixture(scope="module")
def lines(tmp_path_factory: pytest.TempPathFactory) -> list[QuoteLine]:
    rates = load_rates()
    return approve_clean([price_part(parse_dxf(p), rates) for p in make_all(tmp_path_factory.mktemp("s"))])


def pdf_text(data: bytes) -> tuple[int, str]:
    pages = PdfReader(BytesIO(data)).pages
    return len(pages), re.sub(r"\s+", " ", " ".join(p.extract_text() for p in pages))


def test_excel_totals_and_highlight(lines: list[QuoteLine]) -> None:
    book = openpyxl.load_workbook(BytesIO(bom_excel(lines, "Q-1")))
    sheet = book["BOM"]
    header = {cell.value: cell.column for cell in sheet[1]}
    totals = [sheet.cell(row, header["Line total (USD)"]).value for row in range(2, 6)]
    assert totals == [line.line_total for line in lines]
    assert [sheet.cell(row, header["Quantity"]).value for row in range(2, 6)] == [10, 25, 4, None]
    fills = [sheet.cell(row, 1).fill.fgColor.rgb for row in range(2, 6)]
    assert fills[3] not in fills[:3]
    summary = {row[0].value: row[1].value for row in book["Summary"].iter_rows()}
    assert summary["Quote total, approved lines (USD)"] == pytest.approx(sum(t for t in totals if t))
    assert summary["Parts flagged"] == 1


def test_pdf_is_one_page_with_total_flags_and_validity(lines: list[QuoteLine]) -> None:
    pages, text = pdf_text(quote_pdf(lines, "Q-1", date(2026, 12, 31)))
    total = sum(line.line_total for line in lines if line.line_total)
    assert pages == 1
    assert f"USD {total:,.2f}" in text and "15 Jan 2027" in text
    assert "Items flagged for review" in text and "d_messy" in text.split("Items flagged for review")[1]


def test_only_approved_lines_are_totalled(lines: list[QuoteLine]) -> None:
    mixed = [replace(lines[0], status="Rejected"), *lines[1:]]
    _, text = pdf_text(quote_pdf(mixed, "Q-1", date(2026, 12, 31)))
    assert f"USD {lines[1].line_total + lines[2].line_total:,.2f}" in text and "a_plate" not in text


def test_long_quote_and_odd_names_still_fit_one_page(lines: list[QuoteLine]) -> None:
    many = [replace(line, part=replace(line.part, name=f"<b>&{i}")) for i, line in enumerate(lines * 15)]
    assert pdf_text(quote_pdf(many, "Q-1", date(2026, 12, 31)))[0] == 1


def test_quote_number_is_safe_in_a_filename() -> None:
    assert quote_filename("Q/2026 001") == "quote_Q-2026-001.pdf"
