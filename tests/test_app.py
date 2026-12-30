"""Drive the dashboard the way a reviewer would."""
from __future__ import annotations

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).parent.parent / "app.py")


@pytest.fixture
def app() -> AppTest:
    return AppTest.from_file(APP, default_timeout=30).run()


def metric(app: AppTest, label: str) -> str:
    return next(m.value for m in app.metric if m.label == label)


def widget(items, part: str, field: str):
    return next(w for w in items if w.key.startswith(f"{part}|") and w.key.endswith(f"|{field}"))


def test_nothing_is_quoted_before_approval(app: AppTest) -> None:
    assert not app.exception
    assert metric(app, "Approved total") == "USD 0.00"
    assert widget(app.radio, "d_messy", "status_unpriced").options == ["Pending", "Rejected"]


def test_approve_clean_then_edit_quantity_changes_total(app: AppTest) -> None:
    app.button(key="approve_clean").click().run()
    assert widget(app.radio, "a_plate", "status").value == "Approved"
    before = metric(app, "Approved total")
    widget(app.number_input, "a_plate", "quantity").set_value(100).run()
    assert not app.exception and metric(app, "Approved total") != before


def test_accuracy_table_shows_no_difference(app: AppTest) -> None:
    table = app.table[0].value
    assert len(table) == 13 and set(table["Difference"]) == {"0.00"}


def test_messy_part_cannot_be_approved_even_with_notes_filled_in(app: AppTest) -> None:
    widget(app.selectbox, "d_messy", "material").select("MS").run()
    widget(app.number_input, "d_messy", "thickness").set_value(3.0).run()
    widget(app.number_input, "d_messy", "quantity").set_value(5).run()
    assert widget(app.radio, "d_messy", "status_unpriced").options == ["Pending", "Rejected"]
