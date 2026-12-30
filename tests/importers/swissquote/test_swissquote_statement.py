"""End-to-end statement test for the Swissquote importer.

A made-up two-year history (2024-2025, plus early January 2026) of an account
with CHF and USD cash, a Swiss ETF, a Swiss share, a US fund, a coin, year-end
interest and custody fees, imported for 2025 through the full CLI pipeline.
The XML must validate against eCH-0196-2-2.

The Kursliste calculator replaces broker payments by Kursliste payments, and
the mini Kursliste knows only the US fund, so the importer's own payments are
checked on the statement it returns, before the calculators run.
"""

from pathlib import Path

import lxml.etree as ET
import pytest
from typer.testing import CliRunner

from opensteuerauszug.steuerauszug import app

from .helpers import Row, write_export

runner = CliRunner()

PROJECT_ROOT = Path(__file__).resolve().parents[3]
KURSLISTE_DIR = PROJECT_ROOT / "tests" / "samples" / "kursliste"

CONFIG_TOML = """
[general]
full_name = "Max Muster"
canton = "ZH"
experimental_importers = true

[brokers.swissquote.accounts.main]
account_number = "SQ-123"
"""

CH_ETF = dict(symbol="CHSPI", name="iShares Core SPI ETF (CH)", isin="CH0237935652")
CH_SHARE = dict(symbol="NESN", name="Nestle N", isin="CH0038863350")
# In the mini Kursliste 2025, with a payment on 2025-03-25 of USD 0.3852.
US_FUND = dict(symbol="VT", name="Vanguard Total World Stock ETF", isin="US9220427424")
COIN = dict(symbol="ADA", name="Cardano", isin="EX0X00000001")

ROWS_2024 = [
    Row(date="05-03-2024 09:00:00", label="Einzahlung", net="10000.00", balance="10000.00"),
    Row(
        date="06-03-2024 10:00:00",
        label="Kauf",
        order="1",
        quantity="30",
        price="100.00",
        costs="9.00",
        net="-3009.00",
        balance="6991.00",
        **CH_ETF,
    ),
    Row(
        date="07-03-2024 10:00:00",
        label="Kauf",
        order="2",
        quantity="5",
        price="100.00",
        costs="9.00",
        net="-509.00",
        balance="6482.00",
        **CH_SHARE,
    ),
    Row(date="08-03-2024 10:00:00", label="Forex-Belastung", net="-2000.00", balance="4482.00"),
    Row(
        date="08-03-2024 10:00:00",
        label="Forex-Gutschrift",
        net="2200.00",
        balance="2200.00",
        currency="USD",
    ),
    Row(
        date="09-03-2024 15:30:00",
        label="Kauf",
        order="3",
        quantity="10",
        price="110.00",
        costs="1.00",
        net="-1101.00",
        balance="1099.00",
        currency="USD",
        **US_FUND,
    ),
    Row(
        date="10-03-2024 10:00:00",
        label="Kauf",
        order="4",
        quantity="2",
        price="300.00",
        costs="6.00",
        net="-606.00",
        balance="3876.00",
        **COIN,
    ),
    Row(date="31-12-2024 09:00:00", label="Depotgebühren", net="-10.00", balance="3866.00"),
]

ROWS_2025 = [
    # Interest for 2024, credited in January: not 2025 income.
    Row(date="02-01-2025 06:00:00", label="Zinsen auf Einlagen", net="1.00", balance="3867.00"),
    Row(
        date="20-03-2025 08:00:00",
        label="Dividende",
        quantity="30",
        price="1.3333",
        costs="14.00",
        net="26.00",
        balance="3893.00",
        **CH_ETF,
    ),
    Row(
        date="25-03-2025 08:00:00",
        label="Dividende",
        quantity="10",
        price="0.3852",
        costs="1.17",
        net="2.68",
        balance="1101.68",
        currency="USD",
        **US_FUND,
    ),
    Row(date="31-03-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="3882.20"),
    Row(
        date="10-04-2025 10:00:00",
        label="Verkauf",
        order="5",
        quantity="2",
        price="120.00",
        costs="9.00",
        net="231.00",
        balance="4113.20",
        **CH_SHARE,
    ),
    Row(date="30-06-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="4102.40"),
    Row(
        date="15-08-2025 10:00:00",
        label="Verkauf",
        order="6",
        quantity="2",
        price="450.00",
        costs="9.00",
        net="891.00",
        balance="4993.40",
        **COIN,
    ),
    Row(date="30-09-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="4982.60"),
    Row(date="31-12-2025 09:00:00", label="Depotgebühren", net="-10.80", balance="4971.80"),
]

ROWS_2026 = [
    Row(date="02-01-2026 06:00:00", label="Zinsen auf Einlagen", net="2.20", balance="4974.00"),
    Row(
        date="02-01-2026 06:00:00",
        label="Zinsen auf Einlagen",
        net="0.31",
        balance="1101.99",
        currency="USD",
    ),
    Row(date="10-01-2026 09:00:00", label="Auszahlung", net="-74.00", balance="4900.00"),
]


def _ech(tag: str) -> str:
    return f"{{http://www.ech.ch/xmlns/eCH-0196/2}}{tag}"


class _LocalXsdResolver(ET.Resolver):
    def resolve(self, url, pubid, context):
        candidate = PROJECT_ROOT / "specs" / url.rsplit("/", 1)[-1] if url else None
        if candidate is not None and candidate.exists():
            return self.resolve_filename(str(candidate), context)
        return None


def _validated(xml_path: Path) -> ET._ElementTree:
    parser = ET.XMLParser()
    parser.resolvers.add(_LocalXsdResolver())
    schema = ET.XMLSchema(ET.parse(str(PROJECT_ROOT / "specs" / "eCH-0196-2-2.xsd"), parser=parser))
    xml_doc = ET.parse(str(xml_path))
    assert schema.validate(xml_doc), f"XSD validation failed:\n{schema.error_log}"
    return xml_doc


def _write_exports(tmp_path: Path) -> Path:
    inputs = tmp_path / "exports"
    inputs.mkdir()
    write_export(inputs / "2024.csv", ROWS_2024)
    write_export(inputs / "2025.csv", ROWS_2025)
    write_export(inputs / "2026.csv", ROWS_2026)
    return inputs


@pytest.fixture(scope="module")
def statement_xml(tmp_path_factory: pytest.TempPathFactory) -> ET._ElementTree:
    tmp_path = tmp_path_factory.mktemp("swissquote")
    inputs = _write_exports(tmp_path)
    config_path = tmp_path / "config.toml"
    config_path.write_text(CONFIG_TOML, encoding="utf-8")
    output_pdf = tmp_path / "swissquote_2025.pdf"
    output_xml = tmp_path / "swissquote_2025.xml"

    result = runner.invoke(
        app,
        [
            "process",
            str(inputs),
            "--importer",
            "swissquote",
            "--tax-year",
            "2025",
            "--config",
            str(config_path),
            "--kursliste-dir",
            str(KURSLISTE_DIR),
            "--tax-calculation-level",
            "kursliste",
            "--output",
            str(output_pdf),
            "--xml-output",
            str(output_xml),
        ],
    )

    assert result.exit_code == 0, f"CLI execution failed with stdout:\n{result.stdout}"
    assert "Swissquote import complete." in result.stdout
    assert output_pdf.exists() and output_pdf.stat().st_size > 0
    return _validated(output_xml)


def _security(xml_doc: ET._ElementTree, name: str) -> ET._Element:
    for security in xml_doc.getroot().iter(_ech("security")):
        if security.get("securityName") == name:
            return security
    raise AssertionError(f"security {name!r} not in the statement")


def _stocks(security: ET._Element) -> list[tuple[str, str, str]]:
    """Opening stock and mutations, then the closing quantity from taxValue."""
    stocks = [
        (s.get("referenceDate"), s.get("mutation"), s.get("quantity"))
        for s in security.findall(_ech("stock"))
    ]
    tax_value = security.find(_ech("taxValue"))
    if tax_value is not None:
        stocks.append((tax_value.get("referenceDate"), "taxValue", tax_value.get("quantity")))
    return stocks


def test_statement_validates_and_carries_client_and_institution(
    statement_xml: ET._ElementTree,
) -> None:
    root = statement_xml.getroot()
    assert root.get("periodFrom") == "2025-01-01"
    assert root.get("periodTo") == "2025-12-31"
    assert root.get("canton") == "ZH"
    assert root.find(_ech("institution")).get("name") == "Swissquote Bank AG"
    client = root.find(_ech("client"))
    assert (client.get("clientNumber"), client.get("lastName")) == ("SQ-123", "Muster")


def test_statement_stocks_open_move_and_close_per_title(statement_xml: ET._ElementTree) -> None:
    etf = _security(statement_xml, "iShares Core SPI ETF (CH)")
    share = _security(statement_xml, "Nestle N")
    us_fund = _security(statement_xml, "Vanguard Total World Stock ETF")

    assert _stocks(etf) == [("2025-01-01", "0", "30"), ("2025-12-31", "taxValue", "30")]
    assert _stocks(share) == [
        ("2025-01-01", "0", "5"),
        ("2025-04-10", "1", "-2"),
        ("2025-12-31", "taxValue", "3"),
    ]
    assert _stocks(us_fund) == [("2025-01-01", "0", "10"), ("2025-12-31", "taxValue", "10")]
    # Valued from the Kursliste: 10 x CHF 111.754785.
    assert us_fund.find(_ech("taxValue")).get("value") == "1117.54785"
    assert us_fund.get("currency") == "USD"
    assert etf.get("securityCategory") == "FUND"
    assert share.get("securityCategory") == "SHARE"


def test_statement_coin_is_a_currnote_sold_to_zero(statement_xml: ET._ElementTree) -> None:
    coin = _security(statement_xml, "Cardano")

    assert coin.get("securityCategory") == "CURRNOTE"
    assert coin.get("valorNumber") == "121073243"
    assert coin.get("isin") is None
    # Sold to zero: no tax value at the end of the period.
    assert _stocks(coin) == [("2025-01-01", "0", "2"), ("2025-08-15", "1", "-2")]


def test_statement_bank_accounts_close_with_the_year_end_interest(
    statement_xml: ET._ElementTree,
) -> None:
    accounts = {
        a.get("bankAccountCurrency"): a for a in statement_xml.getroot().iter(_ech("bankAccount"))
    }

    assert set(accounts) == {"CHF", "USD"}
    assert accounts["CHF"].find(_ech("taxValue")).get("balance") == "4974"
    assert accounts["USD"].find(_ech("taxValue")).get("balance") == "1101.99"
    assert accounts["CHF"].get("bankAccountNumber") == "SQ-123-CHF"
    # Only the interest credited on 2 January 2026, booked on 31 December 2025.
    for currency, amount in (("CHF", "2.2"), ("USD", "0.31")):
        payments = [
            (p.get("paymentDate"), p.get("amount"))
            for p in accounts[currency].findall(_ech("payment"))
        ]
        assert payments == [("2025-12-31", amount)]
    # Swissquote withheld nothing on this interest: revenue B, no Verrechnungssteuer claim.
    for currency in ("CHF", "USD"):
        (payment,) = accounts[currency].findall(_ech("payment"))
        assert payment.get("grossRevenueA") == "0"
        assert payment.get("withHoldingTaxClaim") == "0"
        assert payment.get("grossRevenueB") != "0"


def test_statement_lists_the_four_custody_fees(statement_xml: ET._ElementTree) -> None:
    expenses = statement_xml.getroot().find(_ech("listOfExpenses"))

    assert expenses is not None
    assert [(e.get("expenseType"), e.get("amount")) for e in expenses.findall(_ech("expense"))] == [
        ("22", "10.8")
    ] * 4
    assert expenses.get("totalExpenses") == "43.2"
