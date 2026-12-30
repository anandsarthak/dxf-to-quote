"""Price of sample (a) worked out by hand, and proof that missing rates are never guessed."""
from __future__ import annotations

from dataclasses import replace

import pandas as pd
import pytest

from dxf_parser import parse_dxf
from make_samples import make_all
from pricing import load_rates, price_part, with_overrides


@pytest.fixture(scope="module")
def parts(tmp_path_factory: pytest.TempPathFactory) -> dict:
    return {p.stem: parse_dxf(p) for p in make_all(tmp_path_factory.mktemp("samples"))}


def test_plate_price_matches_hand_calculation(parts: dict) -> None:
    line = price_part(parts["a_plate"], load_rates())
    assert line.weight_kg == pytest.approx(1.4056, rel=1e-4)      # 59685.84 mm2 x 3 mm x 7850 kg/m3
    assert line.material_cost == pytest.approx(1.6867, rel=1e-4)  # x 1.20 per kg
    assert line.cutting_cost == pytest.approx(1.6885, rel=1e-4)   # 1.12566 m x 1.50
    assert line.hole_cost == pytest.approx(0.40)                  # 4 x 0.10
    assert line.unit_cost == pytest.approx(6.2752, rel=1e-4)      # + setup 25/10
    assert line.unit_price == 7.84                                # / (1 - 20%)
    assert line.line_total == 78.40


def test_missing_rate_is_flagged_not_guessed(parts: dict) -> None:
    line = price_part(replace(parts["a_plate"], thickness_mm=4.0), load_rates())
    assert line.unit_price is None
    assert [f.code for f in line.flags] == ["MISSING_RATE"]


def test_blank_and_duplicate_rates_are_flagged(parts: dict) -> None:
    rates = load_rates()
    blank = rates.copy()
    blank.loc[(blank.material == "MS") & (blank.thickness_mm == 3), "price_per_kg"] = float("nan")
    line = price_part(parts["a_plate"], blank)
    assert line.unit_price is None and "price_per_kg" in line.flags[0].message
    doubled = price_part(parts["a_plate"], pd.concat([rates, rates]))
    assert doubled.unit_price is None and doubled.flags[0].code == "MISSING_RATE"


def test_human_edit_clears_only_the_flags_it_answers(parts: dict) -> None:
    part = with_overrides(parts["d_messy"], material="ms", thickness_mm=3.0, quantity=5)
    assert part.material == "MS"
    assert {f.code for f in part.flags} == {"OPEN_CONTOUR", "ZERO_LENGTH", "NO_PROFILE"}
    assert price_part(part, load_rates()).unit_price is None


def test_cleared_quantity_removes_price(parts: dict) -> None:
    part = with_overrides(parts["a_plate"], material="MS", thickness_mm=3.0, quantity=None)
    line = price_part(part, load_rates())
    assert line.line_total is None and [f.code for f in line.flags] == ["MISSING_QUANTITY"]
