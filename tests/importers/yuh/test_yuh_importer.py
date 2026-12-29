"""Tests for the Yuh broker importer."""

from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import lxml.etree as ET
import pytest
from typer.testing import CliRunner

from opensteuerauszug.config.models import YuhAccountSettings
from opensteuerauszug.importers.yuh.activity_csv_parser import is_yuh_activity_csv
from opensteuerauszug.importers.yuh.pdf_statement_parser import (
    parse_yuh_account_statement_text,
    parse_yuh_withholding_statement_text,
)
from opensteuerauszug.importers.yuh.yuh_importer import YuhImporter
from opensteuerauszug.steuerauszug import app

PROJECT_ROOT = Path(__file__).resolve().parents[3]
YUH_HEADER = (
    "DATE;ACTIVITY TYPE;ACTIVITY NAME;DEBIT;DEBIT CURRENCY;CREDIT;CREDIT CURRENCY;"
    "CARD NUMBER;LOCALITY;RECIPIENT;SENDER;FEES/COMMISSION;BUY/SELL;QUANTITY;ASSET;PRICE PER UNIT"
)


class _LocalXsdResolver(ET.Resolver):
    def __init__(self, specs_dir: Path) -> None:
        super().__init__()
        self._specs_dir = specs_dir

    def resolve(self, url, pubid, context):
        if not url:
            return None
        basename = url.rsplit("/", 1)[-1]
        candidate = self._specs_dir / basename
        if candidate.exists():
            return self.resolve_filename(str(candidate), context)
        return None


def _write_yuh_csv(path: Path, rows: list[str]) -> Path:
    content = "\n".join([YUH_HEADER, *rows]) + "\n"
    path.write_text(content, encoding="utf-8-sig")
    return path


def _make_settings(**overrides) -> YuhAccountSettings:
    defaults = {
        "canton": "ZH",
        "full_name": "Max Muster",
        "language": "de",
        "account_number": "YUH",
        "broker_name": "yuh",
        "account_name_alias": "main",
    }
    defaults.update(overrides)
    return YuhAccountSettings(**defaults)


def _stocks_by_symbol(statement) -> dict[str, list]:
    result = {}
    assert statement.listOfSecurities is not None
    for depot in statement.listOfSecurities.depot:
        for sec in depot.security:
            result[sec.symbol] = sec.stock
    return result


def _securities_by_symbol(statement) -> dict[str, object]:
    result = {}
    assert statement.listOfSecurities is not None
    for depot in statement.listOfSecurities.depot:
        for sec in depot.security:
            result[sec.symbol] = sec
    return result


def _cash_by_currency(statement) -> dict[str, Decimal]:
    result = {}
    assert statement.listOfBankAccounts is not None
    for acct in statement.listOfBankAccounts.bankAccount:
        assert acct.taxValue is not None
        assert acct.taxValue.balance is not None
        result[acct.bankAccountCurrency] = acct.taxValue.balance
    return result


def test_yuh_header_detection_ignores_security_identifiers_csv(tmp_path: Path):
    yuh_csv = _write_yuh_csv(tmp_path / "activities.CSV", [])
    ids_csv = tmp_path / "security_identifiers.csv"
    ids_csv.write_text("symbol,isin,valor\nAAPL,US0378331005,37833100\n", encoding="utf-8")

    assert is_yuh_activity_csv(str(yuh_csv)) is True
    assert is_yuh_activity_csv(str(ids_csv)) is False


def test_multi_file_import_orders_chronologically_and_ignores_cancelled_orders(tmp_path: Path):
    # Deliberately name the newer file alphabetically earlier than the older file.
    _write_yuh_csv(
        tmp_path / "01_newer.CSV",
        [
            '05/01/2025;INVEST_ORDER_CANCELLED;"""5x Apple cancelled""";;;1000.00;USD;;;;;5;SELL;5;AAPL;200',
            '10/01/2025;INVEST_ORDER_EXECUTED;"""2x Apple""";;;400.00;USD;;;;;2;SELL;2;AAPL;201',
        ],
    )
    _write_yuh_csv(
        tmp_path / "02_older.CSV",
        [
            '01/06/2024;PAYMENT_TRANSACTION_IN;"""Deposit""";;;2000.00;USD;;;;"""Alice""";0;;;;',
            '02/06/2024;INVEST_ORDER_EXECUTED;"""5x Apple""";-1000.00;USD;;;;;;;2;BUY;5;AAPL;199.60',
        ],
    )
    # Duplicate file with identical contents should be deduplicated.
    (tmp_path / "03_duplicate.CSV").write_bytes((tmp_path / "02_older.CSV").read_bytes())

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
        identifier_map={"AAPL": {"isin": "US0378331005", "valor": 37833100}},
    )
    statement = importer.import_dir(str(tmp_path))

    stocks = _stocks_by_symbol(statement)["AAPL"]
    opening = [s for s in stocks if not s.mutation and s.referenceDate == date(2025, 1, 1)]
    closing = [s for s in stocks if not s.mutation and s.referenceDate == date(2026, 1, 1)]
    all_mutations = [s for s in stocks if s.mutation]
    period_mutations = [s for s in all_mutations if s.referenceDate >= date(2025, 1, 1)]

    assert len(opening) == 1 and opening[0].quantity == Decimal("5")
    assert len(closing) == 1 and closing[0].quantity == Decimal("3")
    assert len(all_mutations) == 2
    assert len(period_mutations) == 1 and period_mutations[0].quantity == Decimal("-2")
    assert _cash_by_currency(statement)["USD"] == Decimal("1400.00")


def test_dividend_row_splits_gross_dividend_and_withholding_tax_and_skips_capital_gain_payment(
    tmp_path: Path,
):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '01/02/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;2000.00;CHF;;;;"""Max""";0;;;;',
            '02/02/2025;INVEST_ORDER_EXECUTED;"""10x Swiss Equity ETF""";-1000.00;CHF;;;;;;;4;BUY;10;SMIE;99.60',
            '17/07/2025;CASH_TRANSACTION_RELATED_OTHER;"""Swiss Equity ETF Dividend""";;;13.00;CHF;;;;;7.00;;;;',
            '17/07/2025;CASH_TRANSACTION_RELATED_OTHER;"""Swiss Equity ETF Capital Gain""";;;6.00;CHF;;;;;0;;;;',
        ],
    )

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
        identifier_map={"SMIE": {"isin": "CH0012221716", "valor": 1222171}},
    )
    statement = importer.import_dir(str(tmp_path))

    sec = _securities_by_symbol(statement)["SMIE"]
    assert sec.securityCategory == "FUND"
    assert sec.country == "CH"
    assert len(sec.payment) == 2

    gross_div = next(p for p in sec.payment if p.broker_label_original == "Dividend")
    wht = next(p for p in sec.payment if p.broker_label_original == "Dividend Tax")
    assert gross_div.amount == Decimal("20.00")
    assert wht.withHoldingTaxClaim == Decimal("7.00")
    # Cash includes net dividend (13.00) + capital gain (6.00).
    assert _cash_by_currency(statement)["CHF"] == Decimal("1019.00")


def test_corporate_actions_reconcile_splits_mergers_and_rights_issues(tmp_path: Path):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '01/03/2023;PAYMENT_TRANSACTION_IN;"""Deposit""";;;5000.00;CHF;;;;"""Max""";0;;;;',
            '02/03/2023;INVEST_ORDER_EXECUTED;"""100x Alpha Corp""";-500.00;CHF;;;;;;;1;BUY;100;ALPH;4.99',
            '13/06/2023;SECURITIES_TRANSACTION_OTHER;"""-100 Alpha Corp Securities Corporate Action""";;;0.00;CHF;;;;;0;;;;',
            '13/06/2023;SECURITIES_TRANSACTION_OTHER;"""10 BETA Securities Corporate Action""";;;0.00;CHF;;;;;0;;;;',
            '19/06/2024;INVEST_ORDER_EXECUTED;"""100x Gamma AG""";-1000.00;CHF;;;;;;;5;BUY;100;GAMA;9.95',
            '01/07/2024;SECURITIES_TRANSACTION_OTHER;"""-100 Gamma AG Securities Corporate Action""";;;0.00;CHF;;;;;0;;;;',
            '01/07/2024;SECURITIES_TRANSACTION_OTHER;"""10 Gamma AG Securities Corporate Action""";;;0.00;CHF;;;;;0;;;;',
            '11/03/2024;SECURITIES_TRANSACTION_OTHER;"""50 Delta Corp rights Securities Corporate Action""";;;0.00;EUR;;;;;0;;;;',
            '14/03/2024;INVEST_ORDER_EXECUTED;"""50x Delta Corp rights""";;;25.00;EUR;;;;;1;SELL;50;DLTR;0.52',
            '17/04/2025;CASH_TRANSACTION_RELATED_OTHER;"""BETA Dividend""";;;6.50;CHF;;;;;3.50;;;;',
        ],
    )

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
        identifier_map={
            "BETA": {"isin": "CH0012032048", "valor": 1203204},
            "GAMA": {"isin": "CH0012005267", "valor": 1200526},
        },
    )
    statement = importer.import_dir(str(tmp_path))

    secs = _securities_by_symbol(statement)
    # Inactive pre-2025 positions (ALPH, DLTR) are omitted.
    assert set(secs.keys()) == {"BETA", "GAMA"}
    assert secs["BETA"].isin == "CH0012032048"
    assert secs["GAMA"].isin == "CH0012005267"

    beta_closing = [
        s for s in secs["BETA"].stock if not s.mutation and s.referenceDate == date(2026, 1, 1)
    ]
    gama_closing = [
        s for s in secs["GAMA"].stock if not s.mutation and s.referenceDate == date(2026, 1, 1)
    ]
    assert beta_closing[0].quantity == Decimal("10")
    assert gama_closing[0].quantity == Decimal("10")


def test_isin_prefix_derives_security_country(tmp_path: Path):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '01/01/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;2000.00;USD;;;;"""Max""";0;;;;',
            '02/01/2025;INVEST_ORDER_EXECUTED;"""5x Apple""";-1000.00;USD;;;;;;;1;BUY;5;AAPL;199.80',
            '03/01/2025;INVEST_ORDER_EXECUTED;"""2x Nestle""";-200.00;CHF;;;;;;;1;BUY;2;NESN;99.50',
        ],
    )
    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
        identifier_map={
            "AAPL": {"isin": "US0378331005", "valor": 37833100},
            "NESN": {"isin": "CH0038863350", "valor": 3886335},
        },
    )
    statement = importer.import_dir(str(tmp_path))

    secs = _securities_by_symbol(statement)
    assert secs["AAPL"].country == "US"
    assert secs["NESN"].country == "CH"


def test_cash_reconstruction_handles_swapped_autoexchange_jpy_rounding_and_non_margin_floor(
    tmp_path: Path,
):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '01/03/2023;PAYMENT_TRANSACTION_IN;"""Deposit""";;;1000.00;CHF;;;;"""Max""";0;;;;',
            '16/03/2023;INVEST_ORDER_EXECUTED;"""2x Example Share""";-600.00;USD;;;;;;;4;BUY;2;EXMP;298',
            # Positive-debit swapped autoexchange: debit USD 550.00 means +550.00 USD, -500.00 CHF
            '16/03/2023;BANK_AUTO_ORDER_EXECUTED;"""Autoexchange Swiss francs""";550.00;USD;500.00;CHF;;;;;5;;;;1.10',
            '06/03/2024;CASH_TRANSACTION_RELATED_OTHER;"""Japan ETF Dividend""";;;5000.00;JPY;;;;;0;;;;',
            '20/06/2024;INVEST_ORDER_EXECUTED;"""1x Japan ETF""";-5000.40;JPY;;;;;;;0;BUY;1;JPET;5000.40',
            '29/12/2025;CASH_TRANSACTION_OTHER;"""Interest on deposits""";;;12.50;CHF;;;;;0;;;;',
        ],
    )

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )
    statement = importer.import_dir(str(tmp_path))

    cash = _cash_by_currency(statement)
    # 1000 - 500.00 + 12.50 = 512.50 CHF
    assert cash["CHF"] == Decimal("512.50")
    # -600 + 550.00 = -50.00 USD -> floored to 0.00 USD after settlement window
    assert cash["USD"] == Decimal("0.00")
    # 5000 - round(5000.40) = 0 JPY
    assert cash["JPY"] == Decimal("0")
    assert any("reconstructed" in w.message for w in statement.critical_warnings)
    assert any("USD +50.00" in w.message for w in statement.critical_warnings)

    # Explicit closing_balances override reconstructed cash balances.
    override_importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[
            _make_settings(closing_balances={"CHF": Decimal("999.99"), "USD": Decimal("10.00")})
        ],
    )
    override_statement = override_importer.import_dir(str(tmp_path))
    override_cash = _cash_by_currency(override_statement)
    assert override_cash["CHF"] == Decimal("999.99")
    assert override_cash["USD"] == Decimal("10.00")


def test_swissqoin_rewards_emit_critical_warning_with_period_end_balance(tmp_path: Path):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '01/04/2024;REWARD_RECEIVED;"""First deposit bonus""";;;;;;;;;;;200;SWQ;',
            '15/01/2025;REWARD_RECEIVED;"""Investing bonus""";;;;;;;;;;;50;SWQ;',
            '15/01/2026;REWARD_RECEIVED;"""Future bonus""";;;;;;;;;;;99;SWQ;',
        ],
    )

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )
    statement = importer.import_dir(str(tmp_path))

    assert statement.listOfSecurities is None
    swq_warnings = [w for w in statement.critical_warnings if w.identifier == "SWQ"]
    assert len(swq_warnings) == 1
    assert "250" in swq_warnings[0].message


def test_yuh_cli_requires_experimental_importers_flag(tmp_path: Path):
    sample_dir = tmp_path / "yuh_export"
    sample_dir.mkdir()
    _write_yuh_csv(
        sample_dir / "Activities_2025.CSV",
        [
            '02/01/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;1000.00;CHF;;;;"""Max""";0;;;;',
        ],
    )
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
canton = "ZH"
full_name = "Max Muster"
language = "de"

[brokers.yuh.accounts.main]
account_number = "YUH"
""".strip(),
        encoding="utf-8",
    )

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "process",
            str(sample_dir),
            "--importer",
            "yuh",
            "--tax-year",
            "2025",
            "--config",
            str(config_path),
            "--kursliste-dir",
            str(PROJECT_ROOT / "tests" / "samples" / "kursliste"),
        ],
    )

    assert result.exit_code != 0
    assert "experimental_importers = true" in result.output


def test_yuh_cli_end_to_end_produces_xsd_valid_ech0196_xml_and_pdf(tmp_path: Path):
    sample_dir = tmp_path / "yuh_export"
    sample_dir.mkdir()
    _write_yuh_csv(
        sample_dir / "Activities_2025.CSV",
        [
            '02/01/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;5000.00;USD;;;;"""Max""";0;;;;',
            '03/01/2025;INVEST_ORDER_EXECUTED;"""10x Vanguard Total World Stock ETF""";-1100.00;USD;;;;;;;5;BUY;10;VT;109.50',
            '25/03/2025;CASH_TRANSACTION_RELATED_OTHER;"""Vanguard Total World Stock ETF Dividend""";;;3.27;USD;;;;;0.58;;;;',
        ],
    )
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        """
[general]
canton = "ZH"
full_name = "Max Muster"
language = "de"
experimental_importers = true

[brokers.yuh.accounts.main]
account_number = "YUH"
""".strip(),
        encoding="utf-8",
    )
    output_pdf = tmp_path / "yuh_2025.pdf"
    output_xml = tmp_path / "yuh_2025.xml"

    runner = CliRunner()
    result = runner.invoke(
        app,
        [
            "process",
            str(sample_dir),
            "--importer",
            "yuh",
            "--tax-year",
            "2025",
            "--config",
            str(config_path),
            "--kursliste-dir",
            str(PROJECT_ROOT / "tests" / "samples" / "kursliste"),
            "--identifiers-csv-path",
            str(PROJECT_ROOT / "data" / "security_identifiers.csv"),
            "--output",
            str(output_pdf),
            "--xml-output",
            str(output_xml),
        ],
    )

    assert result.exit_code == 0, f"CLI failed:\n{result.stdout}"
    assert "Yuh import complete." in result.stdout
    assert "Processing finished successfully." in result.stdout
    assert output_pdf.exists() and output_pdf.stat().st_size > 0
    assert output_xml.exists()

    specs_dir = PROJECT_ROOT / "specs"
    xsd_parser = ET.XMLParser()
    xsd_parser.resolvers.add(_LocalXsdResolver(specs_dir))
    schema = ET.XMLSchema(ET.parse(str(specs_dir / "eCH-0196-2-2.xsd"), parser=xsd_parser))
    xml_doc = ET.parse(str(output_xml))
    assert schema.validate(xml_doc), f"XSD validation failed:\n{schema.error_log}"
    assert xml_doc.getroot().get("canton") == "ZH"


def test_account_statement_pdf_text_extracts_closing_balances_client_and_iban():
    pages = [
        "\n".join(
            [
                "Your account statement",
                "Account statement from 01.01.2025 to 31.12.2025",
                "IBAN CH48 0878 1000 1234 5670 0",
                "Client 1234567",
                "Closing balance split across all currencies",
                "Swiss Franc",
                "1\u2019500.00 CHF",
                "US Dollar",
                "2\u2019400.50 USD",
            ]
        ),
        "\n".join(
            [
                "Account statement in CHF",
                "Balance at 31.12.2025 1\u2019500.00 CHF",
                "Account statement in EUR",
                "Balance at 31.12.2025 300.00 EUR",
                "Account statement in JPY",
                "Balance at 31.12.2025 0.00 JPY",
            ]
        ),
    ]

    parsed = parse_yuh_account_statement_text(pages, source_file="2025_accounts_yuh.pdf")
    assert parsed is not None
    assert parsed.period_from == date(2025, 1, 1)
    assert parsed.period_to == date(2025, 12, 31)
    assert parsed.client_number == "1234567"
    assert parsed.iban == "CH4808781000123456700"
    assert parsed.closing_balances == {
        "CHF": Decimal("1500.00"),
        "EUR": Decimal("300.00"),
        "JPY": Decimal("0"),
        "USD": Decimal("2400.50"),
    }


def test_withholding_statement_pdf_text_extracts_chf_and_foreign_dividends_and_skips_cgt(
    tmp_path: Path,
):
    pages = [
        "\n".join(
            [
                "Coupon/dividend and withholding tax statement as per 31.12.2025",
                "Client: 1234567 - TRADING",
                "IBAN: CH4808781000123456700",
            ]
        ),
        "\n".join(
            [
                "Coupon/Dividend and withholding tax statement from 01.01.2025 to 31.12.2025",
                "Account CH4808781000123456700 Printed on 09.01.2026",
                "Page 1 / 1",
                "Recorded entries",
                "Security ISIN Event Nominal Distribution Date Currency Exchange",
                "Rate",
                "Gross",
                "Revenue",
                "Withholding",
                "Tax",
                "Add.",
                "Deductions",
                "Net",
                "Revenue",
                "EXAMPLE CH AG CH0012032048 CGT.DISTRIB 10.00000 0.50000 17.04.25 1.00000 5.00 0.00 0.00 5.00",
                "DIVIDENDS 10.00000 0.50000 17.04.25 1.00000 5.00 1.75 0.00 3.25",
                "EXAMPLE ADR CORP US0378331005 DIVIDENDS 10.00000 2.00000 05.06.25",
                "CHF",
                "-",
                "0.80000",
                "20.00",
                "16.00",
                "3.00",
                "2.40",
                "0.20",
                "0.16",
                "16.80",
                "13.44",
                "DIVIDENDS 10.00000 2.50000 08.12.25",
                "CHF",
                "-",
                "0.80000",
                "25.00",
                "20.00",
                "3.75",
                "3.00",
                "0.25",
                "0.20",
                "21.00",
                "16.80",
                "Total entries in CHF 50.00 41.00",
            ]
        ),
    ]

    parsed = parse_yuh_withholding_statement_text(pages, source_file="2025_withholding_tax_yuh.pdf")
    assert parsed is not None
    assert parsed.period_from == date(2025, 1, 1)
    assert parsed.period_to == date(2025, 12, 31)
    assert parsed.client_number == "1234567"
    assert parsed.iban == "CH4808781000123456700"
    assert len(parsed.entries) == 4

    cgt, chf_div, adr1, adr2 = parsed.entries
    assert cgt.event == "CGT.DISTRIB" and cgt.is_chf is True and cgt.gross_orig == Decimal("5.00")
    assert cgt.original_currency == "CHF"
    assert cgt.exchange_rate == Decimal("1")
    assert cgt.add_ded_chf == Decimal("0.00")
    assert cgt.net_chf == Decimal("5.00")
    assert chf_div.event == "DIVIDENDS" and chf_div.wht_orig == Decimal("1.75")
    assert adr1.isin == "US0378331005"
    assert adr1.original_currency is None
    assert adr1.exchange_rate == Decimal("0.80000")
    assert adr1.payment_date == date(2025, 6, 5)
    assert adr1.gross_orig == Decimal("20.00")
    assert adr1.gross_chf == Decimal("16.00")
    assert adr1.wht_orig == Decimal("3.00")
    assert adr1.wht_chf == Decimal("2.40")
    assert adr1.add_ded_orig == Decimal("0.20")
    assert adr1.add_ded_chf == Decimal("0.16")
    assert adr1.net_orig == Decimal("16.80")
    assert adr1.net_chf == Decimal("13.44")
    assert adr2.payment_date == date(2025, 12, 8)
    assert adr2.gross_orig == Decimal("25.00")
    assert adr2.wht_orig == Decimal("3.75")

    # Verify YuhImporter replaces CSV payments with withholding PDF entries and skips CGT.DISTRIB.
    csv_path = _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '01/01/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;3000.00;USD;;;;"""Max""";0;;;;',
            '02/01/2025;INVEST_ORDER_EXECUTED;"""10x Apple""";-2000.00;USD;;;;;;;1;BUY;10;AAPL;199.90',
            '06/06/2025;CASH_TRANSACTION_RELATED_OTHER;"""Apple Dividend""";;;16.80;USD;;;;;3.20;;;;',
            '18/12/2025;CASH_TRANSACTION_RELATED_OTHER;"""Apple Dividend""";;;21.00;USD;;;;;4.00;;;;',
        ],
    )
    pdf_wh = tmp_path / "2025_wh.pdf"
    pdf_wh.write_bytes(b"%PDF-1.4")

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
        identifier_map={
            "AAPL": {"isin": "US0378331005", "valor": 37833100},
            "ROCH": {"isin": "CH0012032048", "valor": 1203204},
        },
    )
    with (
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_account_statement_pdf",
            return_value=None,
        ),
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_withholding_statement_pdf",
            return_value=parsed,
        ),
    ):
        statement = importer.import_files([str(csv_path), str(pdf_wh)])

    secs = _securities_by_symbol(statement)
    aapl_payments = secs["AAPL"].payment
    assert [(p.paymentDate, p.amount, p.broker_label_original) for p in aapl_payments] == [
        (date(2025, 6, 5), Decimal("20.00"), "Dividend"),
        (date(2025, 6, 5), Decimal("-3.00"), "Dividend Tax"),
        (date(2025, 12, 8), Decimal("25.00"), "Dividend"),
        (date(2025, 12, 8), Decimal("-3.75"), "Dividend Tax"),
    ]
    assert statement.listOfBankAccounts is not None
    assert all(
        acct.iban == "CH4808781000123456700" for acct in statement.listOfBankAccounts.bankAccount
    )


def test_pdf_only_foreign_dividend_falls_back_to_chf_amounts_when_currency_unknown(
    tmp_path: Path,
):
    # Case 1: no original currency in PDF and no trade row in CSV -> use CHF columns.
    pages_no_ccy = [
        "Coupon/dividend and withholding tax statement from 01.01.2025 to 31.12.2025",
        "\n".join(
            [
                "Recorded entries",
                "FOREIGN ONLY CORP US0378331005 DIVIDENDS 10.00000 2.00000 05.06.25",
                "CHF",
                "-",
                "0.80000",
                "20.00",
                "16.00",
                "3.00",
                "2.40",
                "0.00",
                "0.00",
                "17.00",
                "13.60",
            ]
        ),
    ]
    parsed_no_ccy = parse_yuh_withholding_statement_text(pages_no_ccy, source_file="wh_no_ccy.pdf")
    assert parsed_no_ccy is not None

    # Case 2: standalone original currency line emitted before "CHF" -> use foreign columns.
    pages_with_ccy = [
        "Coupon/dividend and withholding tax statement from 01.01.2025 to 31.12.2025",
        "\n".join(
            [
                "Recorded entries",
                "FOREIGN ONLY CORP US0378331005 DIVIDENDS 10.00000 2.00000 05.06.25",
                "USD",
                "CHF",
                "-",
                "0.80000",
                "20.00",
                "16.00",
                "3.00",
                "2.40",
                "0.00",
                "0.00",
                "17.00",
                "13.60",
            ]
        ),
    ]
    parsed_with_ccy = parse_yuh_withholding_statement_text(
        pages_with_ccy, source_file="wh_with_ccy.pdf"
    )
    assert parsed_with_ccy is not None
    assert parsed_with_ccy.entries[0].original_currency == "USD"

    csv_path = _write_yuh_csv(
        tmp_path / "activities.CSV",
        ['01/01/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;100.00;CHF;;;;"""Max""";0;;;;'],
    )
    pdf_wh = tmp_path / "2025_wh.pdf"
    pdf_wh.write_bytes(b"%PDF-1.4")

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )
    with (
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_account_statement_pdf",
            return_value=None,
        ),
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_withholding_statement_pdf",
            return_value=parsed_no_ccy,
        ),
    ):
        stmt_chf = importer.import_files([str(csv_path), str(pdf_wh)])

    sec_chf = next(iter(_securities_by_symbol(stmt_chf).values()))
    assert [(p.amountCurrency, p.amount, p.withHoldingTaxClaim) for p in sec_chf.payment] == [
        ("CHF", Decimal("16.00"), None),
        ("CHF", Decimal("-2.40"), Decimal("2.40")),
    ]

    with (
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_account_statement_pdf",
            return_value=None,
        ),
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_withholding_statement_pdf",
            return_value=parsed_with_ccy,
        ),
    ):
        stmt_usd = importer.import_files([str(csv_path), str(pdf_wh)])

    sec_usd = next(iter(_securities_by_symbol(stmt_usd).values()))
    assert [
        (p.amountCurrency, p.amount, p.nonRecoverableTaxAmountOriginal) for p in sec_usd.payment
    ] == [
        ("USD", Decimal("20.00"), None),
        ("USD", Decimal("-3.00"), Decimal("3.00")),
    ]


def test_wrapped_security_name_in_withholding_pdf_is_parsed():
    pages = [
        "Coupon/dividend and withholding tax statement from 01.01.2025 to 31.12.2025",
        "\n".join(
            [
                "Recorded entries",
                "VERY LONG EXAMPLE HOLDING",
                "COMPANY AG CH0012032048 DIVIDENDS 10.00000 1.00000 15.05.25 1.00000 10.00 3.50 0.00 6.50",
            ]
        ),
    ]

    parsed = parse_yuh_withholding_statement_text(pages, source_file="wrapped.pdf")
    assert parsed is not None
    assert len(parsed.entries) == 1
    assert parsed.entries[0].security_name == "VERY LONG EXAMPLE HOLDING COMPANY AG"
    assert parsed.entries[0].gross_chf == Decimal("10.00")


def test_unrecognized_line_in_withholding_pdf_recorded_entries_raises_error():
    pages = [
        "Coupon/dividend and withholding tax statement from 01.01.2025 to 31.12.2025",
        "\n".join(
            [
                "Recorded entries",
                "UNEXPECTED ENTRY FORMAT 12345",
            ]
        ),
    ]

    with pytest.raises(ValueError, match="unrecognized line in Recorded entries"):
        parse_yuh_withholding_statement_text(pages, source_file="bad_wh.pdf")


def test_unrecognized_or_mismatched_pdf_emits_critical_warning(tmp_path: Path):
    csv_path = _write_yuh_csv(
        tmp_path / "activities.CSV",
        ['01/01/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;100.00;CHF;;;;"""Max""";0;;;;'],
    )
    unknown_pdf = tmp_path / "kontoauszug_de.pdf"
    unknown_pdf.write_bytes(b"%PDF-1.4")
    wrong_year_pdf = tmp_path / "2024_accounts_yuh.pdf"
    wrong_year_pdf.write_bytes(b"%PDF-1.4")

    from opensteuerauszug.importers.yuh.pdf_statement_parser import YuhAccountStatement

    wrong_year_stmt = YuhAccountStatement(
        period_from=date(2024, 1, 1),
        period_to=date(2024, 12, 31),
        closing_balances={"CHF": Decimal("50.00")},
        source_file="2024_accounts_yuh.pdf",
    )

    def _fake_account_parse(path: str):
        if path.endswith("2024_accounts_yuh.pdf"):
            return wrong_year_stmt
        return None

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )
    with (
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_account_statement_pdf",
            side_effect=_fake_account_parse,
        ),
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_withholding_statement_pdf",
            return_value=None,
        ),
    ):
        statement = importer.import_files([str(csv_path), str(unknown_pdf), str(wrong_year_pdf)])

    warning_ids = {w.identifier for w in statement.critical_warnings}
    assert "kontoauszug_de.pdf" in warning_ids
    assert "2024_accounts_yuh.pdf" in warning_ids
    assert _cash_by_currency(statement)["CHF"] == Decimal("100.00")


def test_large_additional_deduction_in_withholding_pdf_emits_critical_warning(tmp_path: Path):
    pages = [
        "Coupon/dividend and withholding tax statement from 01.01.2025 to 31.12.2025",
        "\n".join(
            [
                "Recorded entries",
                "US STOCK CORP US0378331005 DIVIDENDS 10.00000 10.00000 05.06.25 USD",
                "CHF",
                "-",
                "0.80000",
                "100.00",
                "80.00",
                "15.00",
                "12.00",
                "15.00",
                "12.00",
                "70.00",
                "56.00",
            ]
        ),
    ]
    parsed = parse_yuh_withholding_statement_text(pages, source_file="us_wh.pdf")
    assert parsed is not None

    csv_path = _write_yuh_csv(
        tmp_path / "activities.CSV",
        ['01/01/2025;PAYMENT_TRANSACTION_IN;"""Deposit""";;;100.00;USD;;;;"""Max""";0;;;;'],
    )
    pdf_wh = tmp_path / "us_wh.pdf"
    pdf_wh.write_bytes(b"%PDF-1.4")

    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )
    with (
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_account_statement_pdf",
            return_value=None,
        ),
        patch(
            "opensteuerauszug.importers.yuh.yuh_importer.parse_yuh_withholding_statement_pdf",
            return_value=parsed,
        ),
    ):
        statement = importer.import_files([str(csv_path), str(pdf_wh)])

    ded_warnings = [w for w in statement.critical_warnings if w.identifier == "US0378331005"]
    assert len(ded_warnings) == 1
    assert "additional deductions" in ded_warnings[0].message
    assert "15.00 USD" in ded_warnings[0].message
    assert "12.00 CHF" in ded_warnings[0].message


def test_unrecognized_related_cash_activity_raises_not_implemented_error(tmp_path: Path):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '15/06/2025;CASH_TRANSACTION_RELATED_OTHER;"""Mystery Corporate Distribution""";;;10.00;CHF;;;;;0;;;;',
        ],
    )
    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )

    with pytest.raises(NotImplementedError, match="unrecognized CASH_TRANSACTION_RELATED_OTHER"):
        importer.import_dir(str(tmp_path))


def test_deposit_interest_with_swiss_withholding_tax_sets_gross_amount_and_claim(tmp_path: Path):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '31/12/2025;CASH_TRANSACTION_OTHER;"""Interest on deposits""";;;195.00;CHF;;;;;105.00;;;;',
        ],
    )
    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )
    statement = importer.import_dir(str(tmp_path))

    assert statement.listOfBankAccounts is not None
    chf_account = next(
        a for a in statement.listOfBankAccounts.bankAccount if a.bankAccountCurrency == "CHF"
    )
    assert len(chf_account.payment) == 1
    payment = chf_account.payment[0]
    assert payment.amount == Decimal("300.00")
    assert payment.withHoldingTaxClaim == Decimal("105.00")


def test_unrecognized_positive_cash_transaction_other_emits_critical_warning(tmp_path: Path):
    _write_yuh_csv(
        tmp_path / "activities.CSV",
        [
            '31/12/2025;CASH_TRANSACTION_OTHER;"""Zinsen auf Guthaben""";;;25.00;CHF;;;;;0;;;;',
        ],
    )
    importer = YuhImporter(
        period_from=date(2025, 1, 1),
        period_to=date(2025, 12, 31),
        account_settings_list=[_make_settings()],
    )
    statement = importer.import_dir(str(tmp_path))

    assert _cash_by_currency(statement)["CHF"] == Decimal("25.00")
    assert any(
        "Zinsen auf Guthaben" in w.message and "CASH_TRANSACTION_OTHER" in w.message
        for w in statement.critical_warnings
    )
