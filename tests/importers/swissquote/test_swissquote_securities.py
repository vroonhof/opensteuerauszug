"""Tests for the securities part of the Swissquote statement (R3)."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from opensteuerauszug.config.models import SwissquoteAccountSettings
from opensteuerauszug.importers.swissquote.swissquote_importer import (
    SwissquoteImporter,
    SwissquoteUnsupportedError,
)
from opensteuerauszug.model.ech0196 import Security, TaxStatement

from .helpers import Row, write_export

ETF = dict(symbol="VWRL", name="Vanguard FTSE All-World UCITS ETF", isin="IE00B3RBWM25")
SHARE = dict(symbol="NESN", name="Nestle N", isin="CH0038863350")
US_SHARE = dict(symbol="AAPL", name="Apple Inc", isin="US0378331005")


def _import(tmp_path: Path, rows: list[Row], account_number: str | None = None) -> TaxStatement:
    write_export(tmp_path / "export.csv", rows)
    settings = []
    if account_number:
        settings = [
            SwissquoteAccountSettings(
                account_number=account_number,
                full_name="Max Muster",
                canton="ZH",
                broker_name="swissquote",
                account_name_alias="main",
            )
        ]
    importer = SwissquoteImporter(
        period_from=date(2025, 1, 1), period_to=date(2025, 12, 31), account_settings_list=settings
    )
    return importer.import_path(str(tmp_path / "export.csv"))


def _securities(statement: TaxStatement) -> list[Security]:
    assert statement.listOfSecurities is not None
    return [s for depot in statement.listOfSecurities.depot for s in depot.security]


def _by_isin(statement: TaxStatement, isin: str) -> Security:
    return next(s for s in _securities(statement) if s.isin == isin)


def test_title_bought_before_and_sold_in_the_period_has_opening_mutation_and_closing(
    tmp_path: Path,
) -> None:
    rows = [
        Row(date="05-03-2024 09:00:00", label="Einzahlung", net="5000.00", balance="5000.00"),
        Row(
            date="06-03-2024 10:00:00",
            label="Kauf",
            order="A1",
            quantity="10",
            price="100.00",
            net="-1000.00",
            balance="4000.00",
            **ETF,
        ),
        Row(
            date="10-06-2025 10:00:00",
            label="Verkauf",
            order="A2",
            quantity="4",
            price="120.00",
            net="480.00",
            balance="4480.00",
            **ETF,
        ),
    ]

    security = _by_isin(_import(tmp_path, rows), "IE00B3RBWM25")

    balances = [(s.referenceDate, s.quantity) for s in security.stock if not s.mutation]
    mutations = [(s.referenceDate, s.quantity, s.unitPrice) for s in security.stock if s.mutation]
    assert balances == [(date(2025, 1, 1), Decimal("10")), (date(2026, 1, 1), Decimal("6"))]
    assert mutations == [(date(2025, 6, 10), Decimal("-4"), Decimal("120.00"))]
    assert security.securityCategory == "FUND"
    assert security.country == "IE"
    assert security.securityName == "Vanguard FTSE All-World UCITS ETF"


def test_title_closed_before_the_period_is_left_out(tmp_path: Path) -> None:
    rows = [
        Row(date="05-03-2024 09:00:00", label="Einzahlung", net="5000.00", balance="5000.00"),
        Row(
            date="06-03-2024 10:00:00",
            label="Kauf",
            quantity="10",
            price="100.00",
            net="-1000.00",
            balance="4000.00",
            **SHARE,
        ),
        Row(
            date="06-09-2024 10:00:00",
            label="Verkauf",
            quantity="10",
            price="110.00",
            net="1100.00",
            balance="5100.00",
            **SHARE,
        ),
        Row(
            date="06-02-2025 10:00:00",
            label="Kauf",
            quantity="1",
            price="100.00",
            net="-100.00",
            balance="5000.00",
            **ETF,
        ),
    ]

    statement = _import(tmp_path, rows)

    assert [s.isin for s in _securities(statement)] == ["IE00B3RBWM25"]


def test_usd_title_carries_usd(tmp_path: Path) -> None:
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
            quantity="2",
            price="200.00",
            net="-400.00",
            balance="600.00",
            currency="USD",
            **US_SHARE,
        ),
    ]

    security = _by_isin(_import(tmp_path, rows), "US0378331005")

    assert security.currency == "USD"
    assert all(s.balanceCurrency == "USD" for s in security.stock)
    assert security.securityCategory == "SHARE"
    assert security.country == "US"


@pytest.mark.parametrize("account_number,depot", [("SQ-123", "SQ-123"), (None, "SQ")])
def test_depot_number_is_the_account_number_or_sq(
    tmp_path: Path, account_number: str | None, depot: str
) -> None:
    rows = [
        Row(date="05-03-2025 09:00:00", label="Einzahlung", net="500.00", balance="500.00"),
        Row(
            date="06-03-2025 10:00:00",
            label="Kauf",
            quantity="1",
            price="100.00",
            net="-100.00",
            balance="400.00",
            **SHARE,
        ),
    ]

    statement = _import(tmp_path, rows, account_number=account_number)

    assert statement.listOfSecurities is not None
    assert [d.depotNumber for d in statement.listOfSecurities.depot] == [depot]


def test_trades_after_the_period_do_not_change_the_closing_stock(tmp_path: Path) -> None:
    rows = [
        Row(date="05-03-2025 09:00:00", label="Einzahlung", net="500.00", balance="500.00"),
        Row(
            date="06-03-2025 10:00:00",
            label="Kauf",
            quantity="3",
            price="100.00",
            net="-300.00",
            balance="200.00",
            **SHARE,
        ),
        Row(
            date="05-01-2026 10:00:00",
            label="Verkauf",
            quantity="3",
            price="100.00",
            net="300.00",
            balance="500.00",
            **SHARE,
        ),
    ]

    security = _by_isin(_import(tmp_path, rows), "CH0038863350")

    closing = [s for s in security.stock if not s.mutation and s.referenceDate == date(2026, 1, 1)]
    assert [s.quantity for s in closing] == [Decimal("3")]
    assert [s.referenceDate for s in security.stock if s.mutation] == [date(2025, 3, 6)]


def test_corporate_action_is_refused_naming_the_line(tmp_path: Path) -> None:
    rows = [
        Row(date="05-03-2025 09:00:00", label="Einzahlung", net="500.00", balance="500.00"),
        Row(
            date="06-03-2025 10:00:00",
            label="Reverse Split",
            quantity="1",
            **SHARE,
            balance="500.00",
        ),
    ]

    with pytest.raises(SwissquoteUnsupportedError, match=r"export\.csv, line 2: 'Reverse Split'"):
        _import(tmp_path, rows)
