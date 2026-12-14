"""Tests for the Swissquote CSV parser (layouts, formats, order)."""

from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from opensteuerauszug.importers.swissquote.csv_parser import (
    COLUMNS,
    OPTIONAL_COLUMNS,
    SwissquoteFormatError,
    SwissquoteKind,
    load_csv,
)

from .helpers import Row, header, write_export

BUY = Row(
    date="15-01-2024 10:30:00",
    label="Kauf",
    order="1001",
    symbol="VWRL",
    name="Vanguard FTSE All-World UCITS ETF",
    isin="IE00B3RBWM25",
    quantity="10",
    price="105.20",
    costs="9.00",
    net="-1061.00",
    balance="3939.00",
)


def test_export_without_the_optional_columns_is_read_with_its_fields(tmp_path: Path) -> None:
    rows = load_csv(write_export(tmp_path / "a.csv", [BUY]))

    assert len(rows) == 1
    row = rows[0]
    assert row.timestamp == datetime(2024, 1, 15, 10, 30, 0)
    assert row.label == "Kauf"
    assert row.kind == SwissquoteKind.BUY
    assert row.order_nr == "1001"
    assert row.symbol == "VWRL"
    assert row.isin == "IE00B3RBWM25"
    assert row.quantity == Decimal("10")
    assert row.unit_price == Decimal("105.20")
    assert row.costs == Decimal("9.00")
    assert row.net_amount == Decimal("-1061.00")
    assert row.net_currency == "CHF"
    assert row.account_amount == Decimal("-1061.00")
    assert row.currency == "CHF"
    assert row.balance == Decimal("3939.00")
    assert row.where == "a.csv, line 2"


def test_optional_columns_keep_the_title_amount_and_the_cash_amount(tmp_path: Path) -> None:
    dividend = Row(
        date="20-03-2024 08:00:00",
        label="Dividende",
        symbol="AAPL",
        name="Apple Inc",
        isin="US0378331005",
        quantity="10",
        price="2.45",
        costs="3.60",
        net="8.70",
        net_currency="USD",
        account_amount="7.56",
        balance="1007.56",
        currency="CHF",
    )

    row = load_csv(write_export(tmp_path / "a.csv", [dividend], optional_columns=True))[0]

    assert row.net_amount == Decimal("8.70")
    assert row.net_currency == "USD"
    assert row.account_amount == Decimal("7.56")
    assert row.currency == "CHF"


def test_unknown_header_is_an_error_listing_the_expected_columns(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_bytes("Date;Order;Type\r\n".encode("cp1252"))

    with pytest.raises(SwissquoteFormatError) as excinfo:
        load_csv(path)

    message = str(excinfo.value)
    assert "a.csv, line 1" in message
    assert ";".join(COLUMNS) in message
    assert " and ".join(OPTIONAL_COLUMNS) + " may both be missing" in message


def test_rows_with_the_same_timestamp_keep_reversed_file_order_even_against_amounts(
    tmp_path: Path,
) -> None:
    oldest = Row(date="01-02-2024 09:00:00", label="Einzahlung", net="100.00", balance="100.00")
    newest = Row(date="01-02-2024 09:00:00", label="Einzahlung", net="1.00", balance="101.00")

    rows = load_csv(write_export(tmp_path / "a.csv", [oldest, newest]))

    assert [r.balance for r in rows] == [Decimal("100.00"), Decimal("101.00")]
    assert [r.line for r in rows] == [3, 2]


@pytest.mark.parametrize("raw", ["15.01.2024", "2024-01-15", "15-01-2024"])
def test_date_other_than_dd_mm_yyyy_hh_mm_ss_is_an_error(tmp_path: Path, raw: str) -> None:
    row = Row(date=raw, label="Einzahlung", net="1.00", balance="1.00")

    with pytest.raises(SwissquoteFormatError, match=r"line 2.*DD-MM-YYYY HH:MM:SS"):
        load_csv(write_export(tmp_path / "a.csv", [row]))


@pytest.mark.parametrize("raw", ["1'234.56", "1234,56", "1.234,56", "abc"])
def test_number_other_than_point_decimal_is_an_error(tmp_path: Path, raw: str) -> None:
    row = Row(date="15-01-2024 10:00:00", label="Einzahlung", net=raw, balance="1.00")

    with pytest.raises(SwissquoteFormatError, match=r"line 2.*'Nettobetrag'"):
        load_csv(write_export(tmp_path / "a.csv", [row]))


def test_empty_amount_fields_read_as_zero(tmp_path: Path) -> None:
    row = Row(date="15-01-2024 10:00:00", label="Einzahlung", net="5.00", balance="5.00")

    parsed = load_csv(write_export(tmp_path / "a.csv", [row]))[0]

    assert parsed.quantity == Decimal("0")
    assert parsed.costs == Decimal("0")


def test_row_with_wrong_column_count_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_bytes((";".join(header()) + "\r\n1;2;3\r\n").encode("cp1252"))

    with pytest.raises(SwissquoteFormatError, match="line 2: 3 columns, expected 13"):
        load_csv(path)
