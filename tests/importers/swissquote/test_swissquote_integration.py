"""Integration test for the Swissquote importer on real exports.

No export is committed. The test runs on sample directories found by the
standard sample discovery (``tests/samples/import/swissquote/``,
``private/samples/import/swissquote/`` or
``EXTRA_SAMPLE_DIR/import/swissquote/``), each holding one export or one export
per year, and is skipped when there is none. See ``design/testing.md``.
"""

import os
import re
from pathlib import Path

import lxml.etree as ET
import pytest
from typer.testing import CliRunner

from opensteuerauszug.core.kursliste_manager import KurslisteManager
from opensteuerauszug.importers.swissquote.csv_parser import load_path
from opensteuerauszug.steuerauszug import app
from tests.utils.samples import get_sample_dirs

runner = CliRunner()

PROJECT_ROOT = Path(__file__).resolve().parents[3]
SAMPLE_DIRS = get_sample_dirs("import/swissquote", extensions=[".csv"])

CONFIG_TOML = """
[general]
full_name = "Max Muster"
canton = "ZH"
experimental_importers = true

[brokers.swissquote.accounts.main]
account_number = "SQ-TEST"
"""


def _tax_year(sample_dir: str) -> int:
    """The year in the directory name, else the last year the history covers in full."""
    match = re.search(r"(?:^|[^0-9])(20[2-3]\d)(?:[^0-9]|$)", Path(sample_dir).name)
    if match:
        return int(match.group(1))
    last = load_path(sample_dir)[-1].date
    return last.year - 1 if last.month == 1 else last.year


def _kursliste_dir(tax_year: int) -> Path | None:
    for directory in get_sample_dirs("kursliste", extensions=[".xml", ".sqlite"]):
        manager = KurslisteManager()
        manager.load_directory(directory)
        if tax_year in manager.get_available_years():
            return Path(directory)
    return None


def _validate(xml_path: Path) -> None:
    specs_dir = PROJECT_ROOT / "specs"

    class _LocalXsdResolver(ET.Resolver):
        def resolve(self, url, pubid, context):
            candidate = specs_dir / url.rsplit("/", 1)[-1] if url else None
            if candidate is not None and candidate.exists():
                return self.resolve_filename(str(candidate), context)
            return None

    parser = ET.XMLParser()
    parser.resolvers.add(_LocalXsdResolver())
    schema = ET.XMLSchema(ET.parse(str(specs_dir / "eCH-0196-2-2.xsd"), parser=parser))
    xml_doc = ET.parse(str(xml_path))
    assert schema.validate(xml_doc), f"XSD validation failed:\n{schema.error_log}"


@pytest.mark.parametrize("sample_dir", SAMPLE_DIRS)
@pytest.mark.integration
def test_swissquote_export_end_to_end(sample_dir: str, tmp_path: Path) -> None:
    """Run the full CLI pipeline on each Swissquote sample directory and validate the XML."""
    tax_year = _tax_year(sample_dir)
    kursliste_dir = _kursliste_dir(tax_year)
    if kursliste_dir is None:
        pytest.skip(f"No Kursliste available for tax year {tax_year} ({sample_dir})")

    config_path = tmp_path / "config.toml"
    config_path.write_text(CONFIG_TOML, encoding="utf-8")
    output_pdf = tmp_path / f"swissquote_{tax_year}.pdf"
    output_xml = tmp_path / f"swissquote_{tax_year}.xml"

    result = runner.invoke(
        app,
        [
            "process",
            os.fspath(sample_dir),
            "--importer",
            "swissquote",
            "--tax-year",
            str(tax_year),
            "--config",
            str(config_path),
            "--kursliste-dir",
            str(kursliste_dir),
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
    _validate(output_xml)
