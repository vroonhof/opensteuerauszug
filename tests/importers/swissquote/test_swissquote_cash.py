"""Tests for cash accounts and the year-end interest rule (R3)."""

import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from opensteuerauszug.importers.swissquote.swissquote_importer import SwissquoteImporter
from opensteuerauszug.model.ech0196 import BankAccount, TaxStatement

from .helpers import Row, write_export


def _import(tmp_path: Path, rows: list[Row], year: int = 2025) -> TaxStatement:
    write_export(tmp_path / "export.csv", rows)
    importer = SwissquoteImporter(period_from=date(year, 1, 1), period_to=date(year, 12, 31))
    return importer.import_path(str(tmp_path / "export.csv"))


def _account(statement: TaxStatement, currency: str) -> BankAccount:
    assert statement.listOfBankAccounts is not None
    return next(
        a for a in statement.listOfBankAccounts.bankAccount if a.bankAccountCurrency == currency
    )


HISTORY = [
    Row(date="05-03-2024 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
    Row(date="02-01-2025 06:00:00", label="Zinsen auf Einlagen", net="1.50", balance="1001.50"),
    Row(date="06-03-2025 09:00:00", label="Forex-Belastung", net="-500.00", balance="501.50"),
    Row(
        date="06-03-2025 09:00:00",
        label="Forex-Gutschrift",
        net="550.00",
        balance="550.00",
        currency="USD",
    ),
    Row(date="30-12-2025 09:00:00", label="Auszahlung", net="-1.50", balance="500.00"),
    Row(date="02-01-2026 06:00:00", label="Zinsen auf Einlagen", net="2.00", balance="502.00"),
    Row(
        date="02-01-2026 06:00:00",
        label="Zinsen auf Einlagen",
        net="0.25",
        balance="550.25",
        currency="USD",
    ),
    Row(date="15-01-2026 09:00:00", label="Auszahlung", net="-100.00", balance="402.00"),
]


def test_chf_and_usd_closing_balances_include_interest_credited_in_january(
    tmp_path: Path,
) -> None:
    statement = _import(tmp_path, HISTORY)

    chf = _account(statement, "CHF")
    usd = _account(statement, "USD")
    assert chf.taxValue is not None and usd.taxValue is not None
    assert chf.taxValue.referenceDate == date(2025, 12, 31)
    assert chf.taxValue.balance == Decimal("502.00")
    assert usd.taxValue.balance == Decimal("550.25")
    assert chf.bankAccountNumber == "SQ-CHF"
    assert usd.bankAccountNumber == "SQ-USD"
    assert chf.bankAccountCountry == "CH"


def test_year_end_interest_dated_in_january_counts_for_the_previous_year(tmp_path: Path) -> None:
    statement = _import(tmp_path, HISTORY)

    chf = _account(statement, "CHF")
    assert [(p.paymentDate, p.amount) for p in chf.payment] == [
        (date(2025, 12, 31), Decimal("2.00"))
    ]
    usd = _account(statement, "USD")
    assert [(p.paymentDate, p.amount) for p in usd.payment] == [
        (date(2025, 12, 31), Decimal("0.25"))
    ]


def test_january_interest_of_the_tax_year_belongs_to_the_year_before(tmp_path: Path) -> None:
    statement = _import(tmp_path, HISTORY, year=2026)

    chf = _account(statement, "CHF")
    assert chf.payment == []
    assert chf.taxValue is not None
    assert chf.taxValue.balance == Decimal("402.00")


def test_interest_kosten_on_chf_become_a_withholding_claim(tmp_path: Path) -> None:
    rows = [
        Row(date="05-03-2025 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
        Row(
            date="30-06-2025 06:00:00",
            label="Zinsen auf Einlagen",
            costs="3.50",
            net="6.50",
            balance="1006.50",
        ),
        Row(date="15-01-2026 09:00:00", label="Auszahlung", net="-6.50", balance="1000.00"),
    ]

    chf = _account(_import(tmp_path, rows), "CHF")

    (payment,) = chf.payment
    assert payment.amount == Decimal("10.00")
    assert payment.withHoldingTaxClaim == Decimal("3.50")


def test_missing_january_rows_warn(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    rows = [Row(date="05-03-2025 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00")]

    with caplog.at_level(logging.WARNING):
        statement = _import(tmp_path, rows)

    assert "no row after 2025-12-31" in caplog.text
    assert "at least 10 January" in caplog.text
    chf = _account(statement, "CHF")
    assert chf.taxValue is not None and chf.taxValue.balance == Decimal("1000.00")


def test_no_warning_when_the_export_runs_into_january(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        _import(tmp_path, HISTORY)

    assert "no row after" not in caplog.text


def test_currency_emptied_before_the_period_is_left_out(tmp_path: Path) -> None:
    rows = [
        Row(date="05-03-2024 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
        Row(
            date="05-03-2024 09:00:00",
            label="Einzahlung",
            net="10.00",
            balance="10.00",
            currency="EUR",
        ),
        Row(
            date="06-03-2024 09:00:00",
            label="Auszahlung",
            net="-10.00",
            balance="0.00",
            currency="EUR",
        ),
        Row(date="15-01-2026 09:00:00", label="Auszahlung", net="-100.00", balance="900.00"),
    ]

    statement = _import(tmp_path, rows)

    assert statement.listOfBankAccounts is not None
    assert [a.bankAccountCurrency for a in statement.listOfBankAccounts.bankAccount] == ["CHF"]
