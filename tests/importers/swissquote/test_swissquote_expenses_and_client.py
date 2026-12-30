"""Tests for expenses, client and institution (R3, S2)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from opensteuerauszug.config.models import SwissquoteAccountSettings
from opensteuerauszug.importers.swissquote.swissquote_importer import SwissquoteImporter
from opensteuerauszug.model.ech0196 import TaxStatement

from .helpers import Row, write_export

SETTINGS = SwissquoteAccountSettings(
    account_number="SQ-123",
    full_name="Max Muster",
    canton="ZH",
    broker_name="swissquote",
    account_name_alias="main",
)


def _import(tmp_path: Path, rows: list[Row], settings=None) -> TaxStatement:
    write_export(tmp_path / "export.csv", rows)
    importer = SwissquoteImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=settings or [],
    )
    return importer.import_path(str(tmp_path / "export.csv"))


FEES = [
    Row(date="05-03-2024 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
    Row(date="31-12-2024 09:00:00", label="Depotgebühren", net="-10.00", balance="990.00"),
    Row(date="31-03-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="979.20"),
    Row(date="30-06-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="968.40"),
    Row(date="30-09-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="957.60"),
    Row(date="31-12-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="946.80"),
    Row(date="15-01-2026 09:00:00", label="Spesen Steuerauszug", net="-50.00", balance="896.80"),
]


def test_four_custody_fee_rows_give_four_type_22_expenses_with_their_total(
    tmp_path: Path,
) -> None:
    statement = _import(tmp_path, FEES, [SETTINGS])

    assert statement.listOfExpenses is not None
    expenses = statement.listOfExpenses.expense
    assert [(e.referenceDate, e.amount, e.expenseType) for e in expenses] == [
        (date(2025, 3, 31), Decimal("10.80"), "22"),
        (date(2025, 6, 30), Decimal("10.80"), "22"),
        (date(2025, 9, 30), Decimal("10.80"), "22"),
        (date(2025, 12, 31), Decimal("10.80"), "22"),
    ]
    assert all(e.amountCurrency == "CHF" for e in expenses)
    assert all(e.expenses == e.amount for e in expenses)
    assert all(e.depotNumber == "SQ-123" for e in expenses)
    assert all(e.expensesDeductible is None for e in expenses)
    assert statement.listOfExpenses.totalExpenses == Decimal("43.20")
    assert statement.listOfExpenses.totalExpensesDeductible is None


def test_client_name_and_canton_come_from_config(tmp_path: Path) -> None:
    statement = _import(tmp_path, FEES, [SETTINGS])

    assert statement.canton == "ZH"
    assert len(statement.client) == 1
    assert statement.client[0].clientNumber == "SQ-123"
    assert statement.client[0].firstName == "Max"
    assert statement.client[0].lastName == "Muster"
