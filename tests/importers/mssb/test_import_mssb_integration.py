"""Integration tests for the Morgan Stanley (MSSB) importer.

These tests run against sample directories discovered via the standard
sample-discovery mechanism (``tests/samples/import/mssb/``,
``private/samples/import/mssb/``, or ``EXTRA_SAMPLE_DIR/import/mssb/``).
See ``design/testing.md`` for details.
"""

from datetime import date
import os
from pathlib import Path
import re

import lxml.etree as ET
import pytest
from typer.testing import CliRunner

from opensteuerauszug.core.kursliste_manager import KurslisteManager
from opensteuerauszug.importers.mssb.mssb_importer import MssbImporter
from opensteuerauszug.steuerauszug import app
from tests.utils.samples import get_sample_dirs

runner = CliRunner()

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SAMPLE_DIRS = get_sample_dirs("import/mssb", extensions=[".csv", ".zip"])

CONFIG_TOML = """
[general]
full_name = "Max Muster"
canton = "ZH"
experimental_importers = {experimental}

[brokers.mssb.accounts.main]
account_number = "MSSB-123"
"""


def _detect_tax_year(sample_dir: str) -> int:
    """Detect the tax year from the sample directory name or its filenames."""
    candidates = [Path(sample_dir).name, *sorted(os.listdir(sample_dir))]
    for candidate in candidates:
        match = re.search(r"(?:^|[^0-9])(20[2-3]\d)(?:[^0-9]|$)", candidate)
        if match:
            return int(match.group(1))
    return 2025


def _find_kursliste_dir_for_year(tax_year: int) -> Path | None:
    """Return the first discovered kursliste directory containing *tax_year*."""
    for directory in get_sample_dirs("kursliste", extensions=[".xml", ".sqlite"]):
        manager = KurslisteManager()
        manager.load_directory(directory)
        if tax_year in manager.get_available_years():
            return Path(directory)
    return None


def _run_cli(
    sample_dir: str,
    tmp_path: Path,
    *,
    tax_year: int,
    kursliste_dir: Path,
    experimental: bool,
):
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        CONFIG_TOML.format(experimental="true" if experimental else "false"),
        encoding="utf-8",
    )
    output_pdf = tmp_path / f"mssb_{tax_year}.pdf"
    output_xml = tmp_path / f"mssb_{tax_year}.xml"
    result = runner.invoke(
        app,
        [
            "process",
            sample_dir,
            "--importer",
            "mssb",
            "--tax-year",
            str(tax_year),
            "--config",
            str(config_path),
            "--kursliste-dir",
            str(kursliste_dir),
            "--output",
            str(output_pdf),
            "--xml-output",
            str(output_xml),
        ],
    )
    return result, output_pdf, output_xml


@pytest.mark.parametrize("sample_dir", SAMPLE_DIRS)
@pytest.mark.integration
def test_mssb_import_integration(sample_dir: str) -> None:
    """Import each discovered MSSB sample directory and verify basic structure."""
    tax_year = _detect_tax_year(sample_dir)
    period_from = date(tax_year, 1, 1)
    period_to = date(tax_year, 12, 31)

    importer = MssbImporter(
        period_from=period_from,
        period_to=period_to,
        account_settings_list=[],
    )
    statement = importer.import_dir(sample_dir)

    assert statement.periodFrom == period_from
    assert statement.periodTo == period_to
    assert statement.taxPeriod == tax_year
    assert statement.institution is not None
    assert statement.institution.name == "Morgan Stanley"

    has_securities = (
        statement.listOfSecurities is not None and len(statement.listOfSecurities.depot) > 0
    )
    has_bank_accounts = (
        statement.listOfBankAccounts is not None
        and len(statement.listOfBankAccounts.bankAccount) > 0
    )
    assert (
        has_securities or has_bank_accounts
    ), f"Sample in {sample_dir} imported no securities and no bank accounts"

    if statement.listOfSecurities is not None:
        for depot in statement.listOfSecurities.depot:
            assert depot.depotNumber is not None
            for security in depot.security:
                assert security.securityName is not None
                assert security.currency is not None
                assert len(security.currency) == 3
                assert len(security.stock) >= 1

    if statement.listOfBankAccounts is not None:
        for ba in statement.listOfBankAccounts.bankAccount:
            assert ba.bankAccountNumber is not None
            assert ba.bankAccountCurrency is not None
            assert len(ba.bankAccountCurrency) == 3
            assert ba.taxValue is not None


def test_mssb_importer_requires_experimental_flag(tmp_path: Path) -> None:
    """The CLI rejects --importer mssb unless experimental_importers = true."""
    assert SAMPLE_DIRS, "Expected at least one MSSB sample directory"
    sample_dir = SAMPLE_DIRS[0]
    tax_year = _detect_tax_year(sample_dir)
    result, _, _ = _run_cli(
        sample_dir,
        tmp_path,
        tax_year=tax_year,
        kursliste_dir=PROJECT_ROOT / "tests" / "samples" / "kursliste",
        experimental=False,
    )

    assert result.exit_code != 0
    assert "experimental" in result.output


@pytest.mark.parametrize("sample_dir", SAMPLE_DIRS)
@pytest.mark.integration
def test_mssb_export_end_to_end(sample_dir: str, tmp_path: Path) -> None:
    """Run the full CLI pipeline on each MSSB sample directory and validate XSD."""
    tax_year = _detect_tax_year(sample_dir)
    kursliste_dir = _find_kursliste_dir_for_year(tax_year)
    if kursliste_dir is None:
        pytest.skip(f"No Kursliste available for tax year {tax_year} ({sample_dir})")

    result, output_pdf, output_xml = _run_cli(
        sample_dir,
        tmp_path,
        tax_year=tax_year,
        kursliste_dir=kursliste_dir,
        experimental=True,
    )

    assert result.exit_code == 0, f"CLI execution failed with stdout:\n{result.stdout}"
    assert "MSSB import complete." in result.stdout
    assert output_pdf.exists() and output_pdf.stat().st_size > 0
    assert output_xml.exists()

    specs_dir = PROJECT_ROOT / "specs"

    class _LocalXsdResolver(ET.Resolver):
        def resolve(self, url, pubid, context):
            candidate = specs_dir / url.rsplit("/", 1)[-1] if url else None
            if candidate is not None and candidate.exists():
                return self.resolve_filename(str(candidate), context)
            return None

    xsd_parser = ET.XMLParser()
    xsd_parser.resolvers.add(_LocalXsdResolver())
    schema = ET.XMLSchema(ET.parse(str(specs_dir / "eCH-0196-2-2.xsd"), parser=xsd_parser))
    xml_doc = ET.parse(str(output_xml))
    assert schema.validate(xml_doc), f"XSD validation failed:\n{schema.error_log}"

    ns = "{http://www.ech.ch/xmlns/eCH-0196/2}"
    assert (
        xml_doc.getroot().find(f".//{ns}security/{ns}taxValue") is not None
        or xml_doc.getroot().find(f".//{ns}bankAccount/{ns}taxValue") is not None
    )
