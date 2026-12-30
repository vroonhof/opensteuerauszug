"""Tests for the hard history checks (R4)."""

from datetime import date
from pathlib import Path

import pytest

from opensteuerauszug.importers.swissquote.safety import SwissquoteHistoryError
from opensteuerauszug.importers.swissquote.swissquote_importer import SwissquoteImporter

from .helpers import Row, write_export

ETF = dict(symbol="VWRL", name="Vanguard FTSE All-World UCITS ETF", isin="IE00B3RBWM25")


def _import(path: Path):
    return SwissquoteImporter(
        period_from=date(2025, 1, 1), period_to=date(2025, 12, 31)
    ).import_path(str(path))


def test_saldo_gap_in_export_is_an_error(tmp_path: Path) -> None:
    rows = [
        Row(date="05-01-2025 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
        # A row of -100.00 is missing here.
        Row(date="07-01-2025 09:00:00", label="Auszahlung", net="-50.00", balance="850.00"),
    ]
    write_export(tmp_path / "export.csv", rows)

    with pytest.raises(SwissquoteHistoryError) as excinfo:
        _import(tmp_path / "export.csv")

    message = str(excinfo.value)
    assert "export.csv, line 2" in message
    assert "CHF Saldo 850.00" in message
    assert "expected 950.00" in message
    assert "account opening" in message


def test_export_not_from_account_opening_is_an_error(tmp_path: Path) -> None:
    rows = [Row(date="05-01-2025 09:00:00", label="Einzahlung", net="10.00", balance="510.00")]
    write_export(tmp_path / "export.csv", rows)

    with pytest.raises(SwissquoteHistoryError) as excinfo:
        _import(tmp_path / "export.csv")

    message = str(excinfo.value)
    assert "export.csv, line 2" in message
    assert "starts from a balance of 500.00 CHF, not 0" in message
    assert "account opening" in message


def test_negative_quantity_is_an_error(tmp_path: Path) -> None:
    rows = [
        Row(date="05-01-2025 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
        Row(
            date="06-01-2025 09:00:00",
            label="Verkauf",
            quantity="5",
            price="100.00",
            net="500.00",
            balance="1500.00",
            **ETF,
        ),
    ]
    write_export(tmp_path / "export.csv", rows)

    with pytest.raises(SwissquoteHistoryError) as excinfo:
        _import(tmp_path / "export.csv")

    message = str(excinfo.value)
    assert "export.csv, line 2" in message
    assert "IE00B3RBWM25" in message
    assert "below zero" in message


def test_saldo_chain_follows_the_cash_amount_not_the_title_amount(tmp_path: Path) -> None:
    rows = [
        Row(date="05-01-2025 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
        Row(
            date="06-01-2025 09:00:00",
            label="Kauf",
            symbol="AAPL",
            name="Apple Inc",
            isin="US0378331005",
            quantity="2",
            price="200.00",
            net="-400.00",
            net_currency="USD",
            account_amount="-360.00",
            balance="640.00",
        ),
        Row(
            date="20-03-2025 08:00:00",
            label="Dividende",
            symbol="AAPL",
            name="Apple Inc",
            isin="US0378331005",
            quantity="2",
            price="0.50",
            costs="0.30",
            net="0.70",
            net_currency="USD",
            account_amount="0.63",
            balance="640.63",
        ),
    ]
    write_export(tmp_path / "export.csv", rows, optional_columns=True)

    statement = _import(tmp_path / "export.csv")

    assert statement.periodTo == date(2025, 12, 31)


def test_a_new_currency_starting_from_zero_passes(tmp_path: Path) -> None:
    rows = [
        Row(date="05-01-2025 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00"),
        Row(date="06-01-2025 09:00:00", label="Forex-Belastung", net="-900.00", balance="100.00"),
        Row(
            date="06-01-2025 09:00:00",
            label="Forex-Gutschrift",
            net="1000.00",
            balance="1000.00",
            currency="USD",
        ),
    ]
    write_export(tmp_path / "export.csv", rows)

    statement = _import(tmp_path / "export.csv")

    assert statement.periodFrom == date(2025, 1, 1)
