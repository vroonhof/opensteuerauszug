"""Tests for Swissquote inputs: file or directory, labels, period."""

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from typer.testing import CliRunner

from opensteuerauszug.importers.swissquote.csv_parser import (
    SwissquoteFormatError,
    load_path,
)
from opensteuerauszug.importers.swissquote.swissquote_importer import SwissquoteImporter
from opensteuerauszug.steuerauszug import app

from .helpers import Row, write_export

DEPOSIT_2024 = Row(date="05-01-2024 09:00:00", label="Einzahlung", net="1000.00", balance="1000.00")
FEE_2024 = Row(date="30-06-2024 09:00:00", label="Depotgebühren", net="-10.00", balance="990.00")
DEPOSIT_2025 = Row(date="05-01-2025 09:00:00", label="Einzahlung", net="10.00", balance="1000.00")
WITHDRAWAL_2025 = Row(date="30-06-2025 09:00:00", label="Auszahlung", net="-5.00", balance="995.00")


def test_directory_of_yearly_files_is_combined_in_date_order(tmp_path: Path) -> None:
    # Name the files so that alphabetical order is the wrong order.
    write_export(tmp_path / "a_2025.csv", [DEPOSIT_2025, WITHDRAWAL_2025])
    write_export(tmp_path / "b_2024.csv", [DEPOSIT_2024, FEE_2024])

    rows = load_path(tmp_path)

    assert [r.balance for r in rows] == [
        Decimal("1000.00"),
        Decimal("990.00"),
        Decimal("1000.00"),
        Decimal("995.00"),
    ]
    assert [r.source for r in rows] == ["b_2024.csv", "b_2024.csv", "a_2025.csv", "a_2025.csv"]


def test_overlapping_files_in_a_directory_are_an_error_naming_both(tmp_path: Path) -> None:
    write_export(tmp_path / "first.csv", [DEPOSIT_2024, FEE_2024])
    write_export(tmp_path / "second.csv", [FEE_2024, DEPOSIT_2025])

    with pytest.raises(SwissquoteFormatError) as excinfo:
        load_path(tmp_path)

    assert "first.csv" in str(excinfo.value)
    assert "second.csv" in str(excinfo.value)
    assert "overlap" in str(excinfo.value)


def test_unknown_label_is_an_error_naming_file_line_and_label(tmp_path: Path) -> None:
    unknown = Row(date="06-01-2024 09:00:00", label="Neue Buchung", net="1.00", balance="1.00")
    write_export(tmp_path / "export.csv", [DEPOSIT_2024, unknown])

    with pytest.raises(SwissquoteFormatError) as excinfo:
        load_path(tmp_path / "export.csv")

    # The newest row is the first data line of the file.
    assert "export.csv, line 2" in str(excinfo.value)
    assert "'Neue Buchung'" in str(excinfo.value)


def test_cash_row_with_an_isin_creates_no_title(tmp_path: Path) -> None:
    correction = Row(
        date="06-01-2025 09:00:00",
        label="Berichtigung Börsengeb.",
        symbol="VWRL",
        name="Vanguard FTSE All-World UCITS ETF",
        isin="IE00B3RBWM25",
        net="1.00",
        balance="1001.00",
    )
    write_export(tmp_path / "export.csv", [DEPOSIT_2024, correction])

    statement = SwissquoteImporter(
        period_from=date(2025, 1, 1), period_to=date(2025, 12, 31)
    ).import_path(str(tmp_path / "export.csv"))

    assert statement.listOfSecurities is None or not any(
        d.security for d in statement.listOfSecurities.depot
    )


def test_importer_without_a_period_is_an_error() -> None:
    with pytest.raises(ValueError, match="needs a period"):
        SwissquoteImporter(period_from=None, period_to=date(2025, 12, 31))  # type: ignore[arg-type]


def test_cli_without_a_period_is_an_error(tmp_path: Path) -> None:
    path = write_export(tmp_path / "export.csv", [DEPOSIT_2024])
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[general]\nfull_name = "Max Muster"\ncanton = "ZH"\nexperimental_importers = true\n',
        encoding="utf-8",
    )

    result = CliRunner().invoke(
        app,
        ["process", str(path), "--importer", "swissquote", "--config", str(config_path)],
    )

    assert result.exit_code != 0
    assert "required for the Swissquote importer" in result.output
