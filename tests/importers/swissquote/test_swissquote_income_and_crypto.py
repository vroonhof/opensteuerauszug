"""Tests for income payments, withholding and crypto (R3, S1, S3, S6)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

from opensteuerauszug.importers.swissquote.swissquote_importer import SwissquoteImporter
from opensteuerauszug.model.ech0196 import Security, TaxStatement

from .helpers import Row, write_export

CH_ETF = dict(symbol="CHSPI", name="iShares Core SPI ETF (CH)", isin="CH0237935652")
US_SHARE = dict(symbol="AAPL", name="Apple Inc", isin="US0378331005")


def _import(tmp_path: Path, rows: list[Row]) -> TaxStatement:
    write_export(tmp_path / "export.csv", rows)
    importer = SwissquoteImporter(period_from=date(2025, 1, 1), period_to=date(2025, 12, 31))
    return importer.import_path(str(tmp_path / "export.csv"))


def _security(statement: TaxStatement, symbol: str) -> Security:
    assert statement.listOfSecurities is not None
    return next(
        s for d in statement.listOfSecurities.depot for s in d.security if s.symbol == symbol
    )


def _ch_etf_history(dividend_date: str) -> list[Row]:
    return [
        Row(date="05-03-2024 09:00:00", label="Einzahlung", net="5000.00", balance="5000.00"),
        Row(
            date="06-03-2024 10:00:00",
            label="Kauf",
            quantity="10",
            price="150.00",
            net="-1500.00",
            balance="3500.00",
            **CH_ETF,
        ),
        Row(
            date=dividend_date,
            label="Dividende",
            quantity="10",
            price="2.00",
            costs="7.00",
            net="13.50",
            balance="3513.50",
            **CH_ETF,
        ),
    ]


def test_dividend_payment_is_gross_and_kosten_become_withholding_claim(tmp_path: Path) -> None:
    security = _security(_import(tmp_path, _ch_etf_history("20-03-2025 08:00:00")), "CH0237935652")

    gross, withholding = security.payment
    assert gross.paymentDate == date(2025, 3, 20)
    assert gross.amount == Decimal("20.50")
    assert gross.amountCurrency == "CHF"
    assert gross.withHoldingTaxClaim is None
    assert withholding.amount == Decimal("-7.00")
    assert withholding.withHoldingTaxClaim == Decimal("7.00")
    assert withholding.nonRecoverableTaxAmountOriginal is None


def test_us_dividend_reports_the_full_30_percent_as_non_recoverable(tmp_path: Path) -> None:
    rows = [
        Row(
            date="05-03-2025 09:00:00",
            label="Forex-Gutschrift",
            net="1000.00",
            balance="1000.00",
            currency="USD",
        ),
        Row(
            date="06-03-2025 10:00:00",
            label="Kauf",
            quantity="10",
            price="50.00",
            net="-500.00",
            balance="500.00",
            currency="USD",
            **US_SHARE,
        ),
        Row(
            date="15-05-2025 08:00:00",
            label="Dividende",
            quantity="10",
            price="1.00",
            costs="3.00",
            net="7.00",
            balance="507.00",
            currency="USD",
            **US_SHARE,
        ),
    ]

    security = _security(_import(tmp_path, rows), "US0378331005")

    gross, withholding = security.payment
    assert gross.amount == Decimal("10.00")
    assert gross.amountCurrency == "USD"
    assert withholding.nonRecoverableTaxAmountOriginal == Decimal("3.00")
    assert withholding.withHoldingTaxClaim is None


def test_payment_outside_the_period_is_ignored(tmp_path: Path) -> None:
    security = _security(_import(tmp_path, _ch_etf_history("20-03-2024 08:00:00")), "CH0237935652")

    assert security.payment == []


def test_capital_gain_without_kosten_is_one_gross_payment(tmp_path: Path) -> None:
    rows = _ch_etf_history("20-03-2024 08:00:00") + [
        Row(
            date="30-06-2025 08:00:00",
            label="Capital Gain",
            quantity="10",
            price="0.50",
            net="5.00",
            balance="3518.50",
            **CH_ETF,
        )
    ]

    security = _security(_import(tmp_path, rows), "CH0237935652")

    assert [(p.amount, p.broker_label_original) for p in security.payment] == [
        (Decimal("5.00"), "Capital Gain")
    ]


def _coin_history(symbol: str, isin: str) -> list[Row]:
    coin = dict(symbol=symbol, name=f"{symbol} Coin", isin=isin)
    return [
        Row(date="05-03-2025 09:00:00", label="Einzahlung", net="5000.00", balance="5000.00"),
        Row(
            date="06-03-2025 10:00:00",
            label="Kauf",
            quantity="2",
            price="400.00",
            net="-800.00",
            balance="4200.00",
            **coin,
        ),
        Row(
            date="06-09-2025 10:00:00",
            label="Verkauf",
            quantity="2",
            price="450.00",
            net="900.00",
            balance="5100.00",
            **coin,
        ),
    ]


def test_coin_is_a_currnote_keyed_by_its_ticker_without_isin_or_valor(tmp_path: Path) -> None:
    security = _security(_import(tmp_path, _coin_history("ADA", "EX0X00000001")), "ADA")

    # The Kursliste calculator finds the token by this ticker.
    assert security.securityCategory == "CURRNOTE"
    assert security.symbol == "ADA"
    assert security.isin is None
    assert security.valorNumber is None
    closing = [s.quantity for s in security.stock if s.referenceDate == date(2026, 1, 1)]
    assert closing == [Decimal("0.00")]
