"""Tests for mergers, cash-less stock dividends, options and the less common labels."""

import logging
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from opensteuerauszug.importers.swissquote.csv_parser import SwissquoteFormatError, load_csv
from opensteuerauszug.importers.swissquote.swissquote_importer import (
    SwissquoteImporter,
    SwissquoteUnsupportedError,
)
from opensteuerauszug.model.ech0196 import Security, TaxStatement

from .helpers import Row, write_export

ACME = dict(symbol="ACME", name="Acme Corp", isin="US0000000AC1")
ACME_RIGHT = dict(symbol="ACME RIGHT", name="Acme Right", isin="US0000RGT012")
PUT = dict(symbol="XYZ PUT", name="XYZ PUT", isin="SQ0000000011")
CALL = dict(symbol="XYZ CALL", name="XYZ CALL", isin="SQ0000000029")
CH_FUND = dict(symbol="CHFND", name="Swiss Fund (CH)", isin="CH0000000016")
US_SHARE = dict(symbol="USCO", name="US Company", isin="US0000000017")

USD_DEPOSIT = Row(
    date="02-01-2023 09:00:00", label="Einzahlung", net="5000.00", balance="5000.00", currency="USD"
)
CHF_DEPOSIT = Row(date="02-01-2023 09:00:00", label="Einzahlung", net="5000.00", balance="5000.00")


def _import(tmp_path: Path, rows: list[Row], year: int = 2025) -> TaxStatement:
    write_export(tmp_path / "export.csv", rows)
    importer = SwissquoteImporter(period_from=date(year, 1, 1), period_to=date(year, 12, 31))
    return importer.import_path(str(tmp_path / "export.csv"))


def _securities(statement: TaxStatement) -> list[Security]:
    if statement.listOfSecurities is None:
        return []
    return [s for d in statement.listOfSecurities.depot for s in d.security]


def _security(statement: TaxStatement, isin: str) -> Security:
    return next(s for s in _securities(statement) if s.isin == isin)


def _closing(security: Security, reference_date: date = date(2026, 1, 1)) -> Decimal:
    (stock,) = [s for s in security.stock if not s.mutation and s.referenceDate == reference_date]
    return stock.quantity


def _merger_history() -> list[Row]:
    return [
        USD_DEPOSIT,
        Row(
            date="03-01-2023 10:00:00",
            label="Kauf",
            quantity="8",
            price="100.00",
            net="-800.00",
            balance="4200.00",
            currency="USD",
            **ACME,
        ),
        # The merger: shares handed in without an amount, then rights and a cash leg.
        Row(
            date="12-06-2024 17:00:00",
            label="Fusion",
            quantity="-8.0",
            price="250.00",
            net="-",
            account_amount="-",
            balance="",
            currency="USD",
            **ACME,
        ),
        Row(
            date="12-06-2024 17:00:00",
            label="Fusion",
            quantity="1.0",
            price="2000.00",
            net="1995.00",
            balance="6195.00",
            currency="USD",
        ),
        Row(
            date="12-06-2024 17:00:01",
            label="Stockdividende",
            quantity="8.0",
            price="0",
            net="-",
            account_amount="-",
            balance="",
            currency="USD",
            **ACME_RIGHT,
        ),
    ]


def test_dash_amount_and_empty_saldo_read_as_a_row_without_cash(tmp_path: Path) -> None:
    row = load_csv(write_export(tmp_path / "a.csv", _merger_history(), optional_columns=True))[2]

    assert row.label == "Fusion"
    assert row.net_amount == Decimal("0")
    assert row.account_amount == Decimal("0")
    assert row.balance is None


def test_empty_saldo_on_a_row_that_moves_cash_is_an_error(tmp_path: Path) -> None:
    row = Row(date="02-01-2023 09:00:00", label="Einzahlung", net="10.00", balance="")

    with pytest.raises(SwissquoteFormatError, match="line 2: column 'Saldo' is empty although"):
        load_csv(write_export(tmp_path / "a.csv", [row]))


def test_merger_hands_in_the_shares_and_its_cash_leg_only_moves_cash(tmp_path: Path) -> None:
    statement = _import(tmp_path, _merger_history(), year=2024)

    acme = _security(statement, "US0000000AC1")
    assert [(s.referenceDate, s.quantity) for s in acme.stock if s.mutation] == [
        (date(2024, 6, 12), Decimal("-8.0"))
    ]
    assert _closing(acme, date(2025, 1, 1)) == Decimal("0")
    assert statement.listOfBankAccounts is not None
    (usd,) = statement.listOfBankAccounts.bankAccount
    assert usd.taxValue is not None and usd.taxValue.balance == Decimal("6195.00")


def test_rights_delivered_without_cash_are_held_and_bring_no_payment(tmp_path: Path) -> None:
    statement = _import(tmp_path, _merger_history())

    right = _security(statement, "US0000RGT012")
    assert [(s.referenceDate, s.quantity) for s in right.stock if not s.mutation] == [
        (date(2025, 1, 1), Decimal("8.0")),
        (date(2026, 1, 1), Decimal("8.0")),
    ]
    assert right.payment == []
    # The merged title is closed before 2025 and left out.
    assert [s.isin for s in _securities(statement)] == ["US0000RGT012"]


def test_merger_leg_that_delivers_shares_is_refused(tmp_path: Path) -> None:
    rows = _merger_history()[:2] + [
        Row(
            date="12-06-2024 17:00:00",
            label="Fusion",
            quantity="3.0",
            net="-",
            account_amount="-",
            balance="",
            currency="USD",
            **ACME_RIGHT,
        )
    ]

    with pytest.raises(SwissquoteUnsupportedError, match=r"line 2: 'Fusion'.*only a merger leg"):
        _import(tmp_path, rows)


def test_stock_dividend_with_cash_is_refused(tmp_path: Path) -> None:
    rows = _merger_history()[:2] + [
        Row(
            date="04-06-2024 10:00:00",
            label="Stockdividende",
            quantity="1",
            net="10.00",
            balance="4210.00",
            currency="USD",
            **ACME,
        )
    ]

    with pytest.raises(SwissquoteUnsupportedError, match="only a stock dividend that delivers"):
        _import(tmp_path, rows)


def _option_history() -> list[Row]:
    return [
        USD_DEPOSIT,
        Row(
            date="14-02-2023 18:00:00",
            label="Sell-to-Open",
            quantity="1.0",
            price="2.00",
            net="198.00",
            balance="5198.00",
            currency="USD",
            **PUT,
        ),
        Row(
            date="15-02-2023 18:00:00",
            label="Buy-to-Open",
            quantity="3.0",
            price="1.00",
            net="-301.00",
            balance="4897.00",
            currency="USD",
            **CALL,
        ),
        Row(
            date="18-09-2024 08:00:00",
            label="Ausübung",
            quantity="3.0",
            price="0",
            net="-",
            account_amount="-",
            balance="4897.00",
            currency="USD",
            **CALL,
        ),
        Row(
            date="18-09-2024 08:00:00",
            label="Kauf",
            quantity="300",
            price="10.00",
            net="-3000.00",
            balance="1897.00",
            currency="USD",
            **US_SHARE,
        ),
        Row(
            date="15-03-2024 13:00:00",
            label="Expiration",
            quantity="-1.0",
            price="0",
            net="-",
            account_amount="-",
            balance="",
            currency="USD",
            **PUT,
        ),
    ]


def test_options_closed_before_the_period_are_left_off_the_statement(tmp_path: Path) -> None:
    rows = _option_history()
    # Expiration happened before the exercise; keep the history in date order.
    rows = rows[:3] + [rows[5]] + rows[3:5]

    statement = _import(tmp_path, rows)

    assert [s.isin for s in _securities(statement)] == ["US0000000017"]
    assert _closing(_security(statement, "US0000000017")) == Decimal("300")


def test_option_open_at_the_start_of_the_period_is_refused(tmp_path: Path) -> None:
    rows = _option_history()[:3]

    with pytest.raises(SwissquoteUnsupportedError, match="still open at 2025-01-01"):
        _import(tmp_path, rows)


def test_option_traded_in_the_period_is_refused(tmp_path: Path) -> None:
    rows = _option_history()[:3]

    with pytest.raises(SwissquoteUnsupportedError, match="traded in the tax period"):
        _import(tmp_path, rows, year=2023)


def test_fee_reversal_is_refused_instead_of_counted_as_a_fee(tmp_path: Path) -> None:
    rows = [
        CHF_DEPOSIT,
        Row(date="31-03-2025 09:00:00", label="Depotgebühren", net="-10.00", balance="4990.00"),
        Row(date="02-04-2025 09:00:00", label="Depotgebühren", net="10.00", balance="5000.00"),
    ]

    with pytest.raises(SwissquoteUnsupportedError, match=r"line 2: Depotgebühren of 10\.00 CHF"):
        _import(tmp_path, rows)


def test_closing_balance_ignores_a_later_dated_row_earlier_in_the_file(tmp_path: Path) -> None:
    rows = [
        CHF_DEPOSIT,
        Row(date="02-01-2026 09:00:00", label="Auszahlung", net="-100.00", balance="4900.00"),
        Row(date="31-12-2025 09:00:00", label="Einzahlung", net="50.00", balance="4950.00"),
    ]

    statement = _import(tmp_path, rows)

    assert statement.listOfBankAccounts is not None
    (chf,) = statement.listOfBankAccounts.bankAccount
    assert chf.taxValue is not None and chf.taxValue.balance == Decimal("5050.00")


def test_interest_of_10_january_counts_for_the_year_before_and_11_january_does_not(
    tmp_path: Path,
) -> None:
    rows = [
        CHF_DEPOSIT,
        Row(date="10-01-2026 06:00:00", label="Zinsen auf Einlagen", net="1.00", balance="5001.00"),
        Row(date="11-01-2026 06:00:00", label="Zinsen auf Einlagen", net="2.00", balance="5003.00"),
    ]

    statement = _import(tmp_path, rows)

    assert statement.listOfBankAccounts is not None
    (chf,) = statement.listOfBankAccounts.bankAccount
    assert [(p.paymentDate, p.amount) for p in chf.payment] == [
        (date(2025, 12, 31), Decimal("1.00"))
    ]
    assert chf.taxValue is not None and chf.taxValue.balance == Decimal("5001.00")


def test_interest_without_kosten_reports_no_withholding(tmp_path: Path) -> None:
    rows = [
        CHF_DEPOSIT,
        Row(date="30-06-2025 06:00:00", label="Zinsen auf Einlagen", net="1.00", balance="5001.00"),
    ]

    statement = _import(tmp_path, rows)

    assert statement.listOfBankAccounts is not None
    (payment,) = statement.listOfBankAccounts.bankAccount[0].payment
    assert payment.withHoldingTaxClaim == Decimal("0")


def _fund_history(*income: Row) -> list[Row]:
    return [
        CHF_DEPOSIT,
        Row(
            date="03-01-2023 10:00:00",
            label="Kauf",
            quantity="10",
            price="100.00",
            net="-1000.00",
            balance="4000.00",
            **CH_FUND,
        ),
        *income,
    ]


def test_securities_lending_income_is_flagged(tmp_path: Path) -> None:
    lending = Row(
        date="15-05-2025 10:00:00",
        label="Wertpapierleihe",
        net="1.25",
        balance="4001.25",
        **CH_FUND,
    )

    security = _security(_import(tmp_path, _fund_history(lending)), "CH0000000016")

    (payment,) = security.payment
    assert payment.securitiesLending is True
    assert payment.amount == Decimal("1.25")


def test_separate_verrechnungssteuer_row_is_a_withholding_claim(tmp_path: Path) -> None:
    dividend = Row(
        date="15-05-2025 10:00:00", label="Dividende", net="30.00", balance="4030.00", **CH_FUND
    )
    vst = Row(
        date="15-05-2025 10:00:01",
        label="Verrechnungssteuer",
        net="-10.50",
        balance="4019.50",
        **CH_FUND,
    )

    security = _security(_import(tmp_path, _fund_history(dividend, vst)), "CH0000000016")

    assert [(p.amount, p.withHoldingTaxClaim) for p in security.payment] == [
        (Decimal("30.00"), None),
        (Decimal("-10.50"), Decimal("10.50")),
    ]


def test_quellensteuer_on_a_us_title_is_non_recoverable(tmp_path: Path) -> None:
    rows = [
        USD_DEPOSIT,
        Row(
            date="03-01-2023 10:00:00",
            label="Kauf",
            quantity="10",
            price="50.00",
            net="-500.00",
            balance="4500.00",
            currency="USD",
            **US_SHARE,
        ),
        Row(
            date="15-05-2025 10:00:00",
            label="Quellensteuer",
            net="-4.50",
            balance="4495.50",
            currency="USD",
            **US_SHARE,
        ),
    ]

    security = _security(_import(tmp_path, rows), "US0000000017")

    (payment,) = security.payment
    assert payment.nonRecoverableTaxAmountOriginal == Decimal("4.50")
    assert payment.withHoldingTaxClaim is None


def test_redemption_reduces_the_quantity(tmp_path: Path) -> None:
    redemption = Row(
        date="15-05-2025 10:00:00",
        label="Rückzahlung",
        quantity="10",
        net="1000.00",
        balance="5000.00",
        **CH_FUND,
    )

    security = _security(_import(tmp_path, _fund_history(redemption)), "CH0000000016")

    assert _closing(security) == Decimal("0")
    assert [s.quantity for s in security.stock if s.mutation] == [Decimal("-10")]


def test_fee_in_another_currency_is_left_out_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rows = [
        USD_DEPOSIT,
        Row(
            date="31-03-2025 09:00:00",
            label="Depotgebühren",
            net="-5.00",
            balance="4995.00",
            currency="USD",
        ),
    ]

    with caplog.at_level(logging.WARNING):
        statement = _import(tmp_path, rows)

    assert statement.listOfExpenses is None
    assert "not in CHF and is not listed as an expense" in caplog.text


def test_income_without_isin_or_symbol_is_left_out_with_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    rows = [
        CHF_DEPOSIT,
        Row(date="15-05-2025 10:00:00", label="Wertpapierleihe", net="1.00", balance="5001.00"),
    ]

    with caplog.at_level(logging.WARNING):
        statement = _import(tmp_path, rows)

    assert _securities(statement) == []
    assert "without ISIN or symbol is not on the statement" in caplog.text


def test_invalid_isin_is_an_error_naming_the_line(tmp_path: Path) -> None:
    rows = [
        CHF_DEPOSIT,
        Row(
            date="03-01-2023 10:00:00",
            label="Kauf",
            symbol="BAD",
            isin="XX123",
            quantity="1",
            price="10.00",
            net="-10.00",
            balance="4990.00",
        ),
    ]

    with pytest.raises(SwissquoteFormatError, match="line 2: 'XX123' is not a valid ISIN"):
        _import(tmp_path, rows)


def test_empty_file_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "a.csv"
    path.write_bytes(b"")

    with pytest.raises(SwissquoteFormatError, match="the file is empty"):
        load_csv(path)
