"""Turn measured parts into prices using rates.csv. A missing rate becomes a flag, never a guess."""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pandas as pd

from dxf_parser import NOTE_FIELDS, Flag, PartData, missing_flag, normalise_material

CURRENCY = "USD"
RATES_FILE = Path(__file__).parent / "rates.csv"
RATE_COLUMNS = ["price_per_kg", "density_kg_m3", "cutting_rate_per_m", "hole_charge", "setup_fee", "margin_pct"]


@dataclass
class QuoteLine:
    part: PartData
    flags: list[Flag] = field(default_factory=list)
    status: str = "Pending"  # Pending, Approved or Rejected
    weight_kg: float | None = None  # costs below are per piece, except setup_fee (per line)
    material_cost: float | None = None
    cutting_cost: float | None = None
    hole_cost: float | None = None
    setup_fee: float | None = None
    margin_pct: float | None = None
    unit_cost: float | None = None
    unit_price: float | None = None
    line_total: float | None = None


def load_rates(path: Path = RATES_FILE) -> pd.DataFrame:
    rates = pd.read_csv(path, dtype={"material": str})
    rates["material"] = rates["material"].map(normalise_material)
    for column in ["thickness_mm", *RATE_COLUMNS]:
        rates[column] = pd.to_numeric(rates[column], errors="coerce")
    return rates


def with_overrides(part: PartData, material: str | None, thickness_mm: float | None,
                   quantity: int | None) -> PartData:
    """Apply a reviewer's edits. Only the flags those edits answer are cleared."""
    values = dict(zip(NOTE_FIELDS, (normalise_material(material or "") or None, thickness_mm, quantity)))
    flags = list(part.flags)
    for name, value in values.items():
        codes = (f"MISSING_{name.upper()}", f"CONFLICTING_{name.upper()}")
        if value:
            flags = [f for f in flags if f.code not in codes]
        elif not any(f.code in codes for f in flags):
            flags.append(missing_flag(name))
    return replace(part, material=values["material"], thickness_mm=thickness_mm or None,
                   quantity=quantity or None, flags=flags)


def money(value: float) -> float:
    return float(Decimal(str(round(value, 8))).quantize(Decimal("0.01"), ROUND_HALF_UP))


def price_part(part: PartData, rates: pd.DataFrame) -> QuoteLine:
    line = QuoteLine(part, list(part.flags))
    if not (part.material and part.thickness_mm):
        return line
    match = rates[(rates.material == part.material) & ((rates.thickness_mm - part.thickness_mm).abs() < 0.005)]
    label = f"{part.material} {part.thickness_mm:g} mm"
    if len(match) != 1:
        problem = "No rate" if match.empty else "More than one rate"
        line.flags.append(Flag("MISSING_RATE", f"{problem} for {label} in rates.csv"))
        return line
    rate = match.iloc[0]
    invalid = [c for c in RATE_COLUMNS if pd.isna(rate[c]) or rate[c] < 0]
    if invalid or rate.margin_pct >= 100:
        line.flags.append(Flag("MISSING_RATE", f"Bad rate for {label}: {', '.join(invalid) or 'margin_pct'}"))
        return line
    if part.net_area_mm2 is None or part.total_cut_mm is None:
        return line

    line.weight_kg = part.net_area_mm2 * part.thickness_mm * rate.density_kg_m3 / 1e9
    line.material_cost = line.weight_kg * rate.price_per_kg
    line.cutting_cost = part.total_cut_mm / 1000 * rate.cutting_rate_per_m
    line.hole_cost = (part.hole_count + part.slot_count) * rate.hole_charge  # one pierce per hole or slot
    line.setup_fee, line.margin_pct = float(rate.setup_fee), float(rate.margin_pct)
    if part.quantity:
        setup_share = line.setup_fee / part.quantity
        line.unit_cost = line.material_cost + line.cutting_cost + line.hole_cost + setup_share
        line.unit_price = money(line.unit_cost / (1 - line.margin_pct / 100))  # margin on selling price
        line.line_total = money(line.unit_price * part.quantity)
    return line


def approve_clean(lines: list[QuoteLine]) -> list[QuoteLine]:
    """Approve every line that has a price and no flags; the rest stay pending."""
    return [replace(line, status="Approved") if line.line_total and not line.flags else line for line in lines]
