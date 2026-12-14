"""Tests for the CLI and config wiring of the Swissquote importer."""

from pathlib import Path

from typer.testing import CliRunner

from opensteuerauszug.config.loader import ConfigManager
from opensteuerauszug.config.models import SwissquoteAccountSettings
from opensteuerauszug.steuerauszug import app

runner = CliRunner()

CONFIG_TOML = """
[general]
full_name = "Max Muster"
canton = "ZH"
experimental_importers = {experimental}

[brokers.swissquote.accounts.main]
account_number = "SQ-123"
"""


def _write_config(tmp_path: Path, experimental: bool) -> Path:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        CONFIG_TOML.format(experimental="true" if experimental else "false"), encoding="utf-8"
    )
    return config_path


def test_swissquote_importer_requires_experimental_flag(tmp_path: Path) -> None:
    csv_path = tmp_path / "export.csv"
    csv_path.write_text("", encoding="cp1252")
    result = runner.invoke(
        app,
        [
            "process",
            str(csv_path),
            "--importer",
            "swissquote",
            "--tax-year",
            "2025",
            "--config",
            str(_write_config(tmp_path, experimental=False)),
        ],
    )

    assert result.exit_code != 0
    assert "experimental" in result.output


def test_swissquote_account_section_loads_into_swissquote_settings(tmp_path: Path) -> None:
    manager = ConfigManager(config_file_path=str(_write_config(tmp_path, experimental=True)))

    accounts = manager.get_all_account_settings_for_broker("swissquote")

    assert len(accounts) == 1
    assert accounts[0].kind == "swissquote"
    assert isinstance(accounts[0].settings, SwissquoteAccountSettings)
    assert accounts[0].settings.account_number == "SQ-123"
    assert accounts[0].settings.full_name == "Max Muster"
    assert accounts[0].settings.canton == "ZH"
