import importlib.util
from pathlib import Path
from reportlab.pdfgen import canvas

SCRIPT_PATH = Path(__file__).resolve().parents[2] / "scripts" / "compare_worktrees.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("compare_worktrees", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    import sys

    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _write_pdf(path: Path, lines: list[str], title: str = "Test") -> None:
    c = canvas.Canvas(str(path))
    c.setTitle(title)
    y = 750
    for line in lines:
        c.drawString(72, y, line)
        y -= 20
    c.save()


def test_extra_sample_dir_prefers_cli_then_env_then_dotenv_then_private_samples(tmp_path):
    mod = _load_module()
    base = tmp_path / "base"
    anchor = tmp_path / "anchor"
    cli_dir = tmp_path / "cli"
    env_dir = tmp_path / "env"
    dotenv_dir = tmp_path / "dotenv"
    private_dir = base / "private" / "samples"
    for d in (base, anchor, cli_dir, env_dir, dotenv_dir, private_dir):
        d.mkdir(parents=True)

    (base / ".env").write_text(f'export EXTRA_SAMPLE_DIR="{dotenv_dir}"\n', encoding="utf-8")

    assert (
        mod.resolve_extra_sample_dir(str(cli_dir), base, anchor, {"EXTRA_SAMPLE_DIR": str(env_dir)})
        == cli_dir
    )
    assert (
        mod.resolve_extra_sample_dir(None, base, anchor, {"EXTRA_SAMPLE_DIR": str(env_dir)})
        == env_dir
    )
    assert mod.resolve_extra_sample_dir(None, base, anchor, {}) == dotenv_dir

    (base / ".env").unlink()
    assert mod.resolve_extra_sample_dir(None, base, anchor, {}) == private_dir


def test_extra_sample_dir_falls_back_to_anchor_private_samples_for_temp_base(tmp_path):
    mod = _load_module()
    temp_base = tmp_path / "temp_wt"
    anchor = tmp_path / "anchor"
    anchor_private = anchor / "private" / "samples"
    temp_base.mkdir()
    anchor_private.mkdir(parents=True)

    assert mod.resolve_extra_sample_dir(None, temp_base, anchor, {}) == anchor_private


def test_discover_jobs_finds_imports_and_samples_and_skips_archived_dirs(tmp_path):
    mod = _load_module()
    base = tmp_path / "base"
    repo_samples = base / "tests" / "samples"
    extra = tmp_path / "extra"
    repo_samples.mkdir(parents=True)
    extra.mkdir(parents=True)

    (repo_samples / "fake_statement.xml").write_text("<x/>", encoding="utf-8")
    (extra / "custom_2025.xml").write_text("<x/>", encoding="utf-8")

    ibkr_dir = extra / "import" / "ibkr"
    ibkr_dir.mkdir(parents=True)
    (ibkr_dir / "flex_2025.xml").write_text("<Flex/>", encoding="utf-8")

    schwab_2025 = extra / "import" / "schwab" / "2025"
    schwab_old = extra / "import" / "schwab" / "archive"
    schwab_2025.mkdir(parents=True)
    schwab_old.mkdir(parents=True)
    (schwab_2025 / "statement.pdf").write_bytes(b"%PDF")
    (schwab_old / "old.pdf").write_bytes(b"%PDF")

    mssb_dir = extra / "import" / "mssb" / "account_2024"
    mssb_dir.mkdir(parents=True)
    (mssb_dir / "Releases.csv").write_text("a,b\n", encoding="utf-8")

    jobs = mod.discover_jobs(
        extra_sample_dir=extra,
        base_worktree=base,
        mode="both",
        importers=(),
        include_repo_samples=True,
    )

    by_label = {j.label: j for j in jobs}
    assert set(by_label) == {
        "imports/schwab/2025",
        "imports/ibkr/flex_2025",
        "imports/mssb/account_2024",
        "samples/fake_statement",
        "samples/custom_2025",
    }
    assert by_label["imports/schwab/2025"].tax_year == 2025
    assert by_label["imports/ibkr/flex_2025"].tax_year == 2025
    assert by_label["imports/mssb/account_2024"].tax_year == 2024
    assert by_label["samples/fake_statement"].tax_year == 2024
    assert by_label["samples/fake_statement"].raw_import is True
    assert by_label["samples/custom_2025"].tax_year == 2025


def test_compare_xml_ignores_creation_date_and_decimal_format_by_default(tmp_path):
    mod = _load_module()
    base_xml = tmp_path / "base.xml"
    head_xml = tmp_path / "head.xml"

    base_xml.write_text(
        '<taxStatement creationDate="2026-01-01T10:00:00" totalTaxValue="100.00" canton="ZG"/>',
        encoding="utf-8",
    )
    head_xml.write_text(
        '<taxStatement canton="ZG" totalTaxValue="100" creationDate="2026-01-01T10:00:05"/>',
        encoding="utf-8",
    )

    ignored = mod.compare_xml(base_xml, head_xml, "sample", ignore_creation_date=True)
    assert ignored.status == "normalized-match"

    strict = mod.compare_xml(base_xml, head_xml, "sample", ignore_creation_date=False)
    assert strict.status == "diff"
    assert "creationDate" in strict.diff_text


def test_compare_xml_reports_unified_diff_for_value_changes(tmp_path):
    mod = _load_module()
    base_xml = tmp_path / "base.xml"
    head_xml = tmp_path / "head.xml"

    base_xml.write_text('<taxStatement totalTaxValue="100.50"/>', encoding="utf-8")
    head_xml.write_text('<taxStatement totalTaxValue="101.25"/>', encoding="utf-8")

    res = mod.compare_xml(base_xml, head_xml, "imports/ibkr/test")
    assert res.status == "diff"
    assert "-<taxStatement" in res.diff_text
    assert "+<taxStatement" in res.diff_text
    assert "100.5" in res.diff_text
    assert "101.25" in res.diff_text


def test_compare_pdf_treats_metadata_only_change_as_text_match_and_flags_text_diff(tmp_path):
    mod = _load_module()
    pdf_a = tmp_path / "a.pdf"
    pdf_b = tmp_path / "b.pdf"
    pdf_c = tmp_path / "c.pdf"

    _write_pdf(pdf_a, ["Total value: 100.00 CHF"], title="Run A")
    _write_pdf(pdf_b, ["Total value: 100.00 CHF"], title="Run B")
    _write_pdf(pdf_c, ["Total value: 101.00 CHF"], title="Run C")

    assert mod.compare_pdf(pdf_a, pdf_a, "sample").status == "exact"

    meta_diff = mod.compare_pdf(pdf_a, pdf_b, "sample")
    assert meta_diff.status == "text-match"

    text_diff = mod.compare_pdf(pdf_a, pdf_c, "sample")
    assert text_diff.status == "diff"
    assert "text differs on page(s): 1" in text_diff.detail
    assert "100.00 CHF" in text_diff.diff_text
    assert "101.00 CHF" in text_diff.diff_text


def test_runner_prefers_override_then_uv_then_venv_then_src_injection(tmp_path):
    mod = _load_module()
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    (wt / "uv.lock").write_text("", encoding="utf-8")
    venv_py = wt / ".venv" / "bin" / "python"
    venv_py.parent.mkdir(parents=True)
    venv_py.write_text("#!/bin/sh\n", encoding="utf-8")
    venv_py.chmod(0o755)

    explicit = mod.resolve_runner_for_worktree(wt, override="/custom/python", uv_bin="/bin/uv")
    assert explicit.mode == "explicit"
    assert explicit.inject_src is True

    uv_runner = mod.resolve_runner_for_worktree(wt, prefer_uv=True, uv_bin="/bin/uv")
    assert uv_runner.mode == "uv"
    assert uv_runner.locked is True
    assert mod.build_steuerauszug_cmd(uv_runner, wt, ["process", "x.xml"]) == [
        "/bin/uv",
        "run",
        "--project",
        str(wt),
        "--locked",
        "python",
        "-m",
        "opensteuerauszug.steuerauszug",
        "process",
        "x.xml",
    ]

    (wt / "uv.lock").unlink()
    unlocked = mod.resolve_runner_for_worktree(wt, prefer_uv=True, uv_bin="/bin/uv")
    assert unlocked.mode == "uv"
    assert unlocked.locked is False

    venv_runner = mod.resolve_runner_for_worktree(wt, prefer_uv=False, uv_bin="/bin/uv")
    assert venv_runner.mode == "venv"
    assert venv_runner.executable == str(venv_py)
    assert venv_runner.inject_src is False

    venv_py.unlink()
    fallback = mod.resolve_runner_for_worktree(wt, prefer_uv=False, uv_bin="")
    assert fallback.mode == "fallback-src"
    assert fallback.inject_src is True
