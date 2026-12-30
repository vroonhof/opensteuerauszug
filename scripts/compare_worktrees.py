#!/usr/bin/env python3
"""Compare XML and PDF outputs produced by two worktrees or git refs.

Runs ``opensteuerauszug.steuerauszug process`` for both a base and head
worktree (or git ref, checked out to a temporary detached worktree) against the
same sample set with ``EXTRA_SAMPLE_DIR`` exported, then diffs the resulting
XML and PDF outputs.
"""

from __future__ import annotations

import argparse
import difflib
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable, Optional, Sequence

from lxml import etree as ET
from pypdf import PdfReader

_YEAR_RE = re.compile(r"(20\d{2})")
_DECIMAL_LEXEME_RE = re.compile(r"^[+-]?(?:\d+\.\d*|\.\d+)$")
_IGNORED_DIR_NAMES = {"old", "archive", "bak", "backup"}
_DEFAULT_IMPORTERS = ("schwab", "ibkr", "degiro", "fidelity", "mssb")
_IMPORTER_DIR_EXTENSIONS: dict[str, tuple[str, ...]] = {
    "schwab": (".pdf", ".json", ".csv"),
    "degiro": (".csv",),
    "fidelity": (".csv",),
    "mssb": (".csv", ".zip"),
}
_DEFAULT_IMPORT_YEAR = 2025
_DEFAULT_SAMPLE_YEAR = 2024


@dataclass(frozen=True)
class WorktreeHandle:
    spec: str
    path: Path
    is_temp: bool


@dataclass(frozen=True)
class Job:
    kind: str  # "imports" or "samples"
    importer: Optional[str]
    slug: str
    input_path: Path
    tax_year: int
    raw_import: bool
    label: str


@dataclass(frozen=True)
class Runner:
    mode: str  # "uv", "venv", "explicit", "fallback-src"
    executable: str
    inject_src: bool = False
    locked: bool = False

    def describe(self) -> str:
        if self.mode == "uv":
            lock_flag = " --locked" if self.locked else ""
            return f"{self.executable} run{lock_flag}"
        if self.mode == "fallback-src":
            return f"{self.executable} (inject src)"
        return self.executable


@dataclass(frozen=True)
class JobResult:
    job: Job
    returncode: int
    xml_path: Path
    pdf_path: Path
    log_path: Path
    command: list[str]


@dataclass(frozen=True)
class FileComparison:
    kind: str  # "xml" or "pdf"
    status: str  # "exact", "normalized-match", "text-match", "diff", "missing"
    detail: str = ""
    diff_text: str = ""


def _parse_dotenv_value(dotenv_path: Path, key: str) -> Optional[str]:
    """Read a single KEY=value (or ``export KEY=value``) entry without shell eval."""
    if not dotenv_path.is_file():
        return None
    for raw_line in dotenv_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue
        name, value = line.split("=", 1)
        if name.strip() != key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        return value
    return None


def _expand_path(raw: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(raw))).resolve()


def resolve_extra_sample_dir(
    cli_value: Optional[str],
    base_worktree: Path,
    anchor_dir: Path,
    env: Optional[dict[str, str]] = None,
) -> Optional[Path]:
    """Resolve EXTRA_SAMPLE_DIR from CLI, env, .env, or base/anchor private/samples."""
    environ = os.environ if env is None else env

    if cli_value:
        return _expand_path(cli_value)

    env_value = environ.get("EXTRA_SAMPLE_DIR")
    if env_value:
        return _expand_path(env_value)

    for candidate_root in (base_worktree, anchor_dir):
        dotenv_value = _parse_dotenv_value(candidate_root / ".env", "EXTRA_SAMPLE_DIR")
        if dotenv_value:
            return _expand_path(dotenv_value)

    for candidate_root in (base_worktree, anchor_dir):
        private_samples = candidate_root / "private" / "samples"
        if private_samples.is_dir():
            return private_samples.resolve()

    return None


def _find_git_root(start: Path) -> Optional[Path]:
    for candidate in (start, *start.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _resolve_worktree(
    spec: str,
    label: str,
    temp_root: Path,
    repo_root: Path,
) -> WorktreeHandle:
    spec_path = Path(os.path.expanduser(spec))
    if spec_path.is_dir():
        return WorktreeHandle(spec=spec, path=spec_path.resolve(), is_temp=False)

    verify = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "--verify", f"{spec}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if verify.returncode != 0:
        raise ValueError(
            f"'{spec}' is neither an existing directory nor a valid git ref in {repo_root}: "
            f"{verify.stderr.strip()}"
        )

    wt_path = temp_root / f"worktree_{label}"
    add = subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "add", "--detach", str(wt_path), spec],
        capture_output=True,
        text=True,
    )
    if add.returncode != 0:
        raise RuntimeError(
            f"Failed to create temporary worktree for '{spec}': {add.stderr.strip()}"
        )
    return WorktreeHandle(spec=spec, path=wt_path.resolve(), is_temp=True)


def _remove_temp_worktree(repo_root: Path, handle: WorktreeHandle) -> None:
    if not handle.is_temp:
        return
    subprocess.run(
        ["git", "-C", str(repo_root), "worktree", "remove", "--force", str(handle.path)],
        capture_output=True,
        text=True,
    )


def resolve_runner_for_worktree(
    worktree: Path,
    override: Optional[str] = None,
    prefer_uv: bool = True,
    uv_bin: Optional[str] = None,
) -> Runner:
    """Choose how to run ``opensteuerauszug`` in *worktree*.

    Priority:
    1. Explicit ``--python-base`` / ``--python-head`` override.
    2. ``uv run --project <worktree> [--locked]`` (when ``uv`` is available and
       the worktree has ``pyproject.toml``).
    3. ``<worktree>/.venv/bin/python``.
    4. Current interpreter with ``<worktree>/src`` inserted at ``sys.path[0]``.
    """
    if override:
        return Runner(mode="explicit", executable=override, inject_src=True)

    if prefer_uv and (worktree / "pyproject.toml").is_file():
        resolved_uv = uv_bin if uv_bin is not None else shutil.which("uv")
        if resolved_uv:
            return Runner(
                mode="uv",
                executable=resolved_uv,
                inject_src=False,
                locked=(worktree / "uv.lock").is_file(),
            )

    venv_python = worktree / ".venv" / "bin" / "python"
    if venv_python.is_file() and os.access(venv_python, os.X_OK):
        return Runner(mode="venv", executable=str(venv_python), inject_src=False)

    return Runner(mode="fallback-src", executable=sys.executable, inject_src=True)


def build_steuerauszug_cmd(
    runner: Runner,
    worktree: Path,
    cli_args: Sequence[str],
) -> list[str]:
    """Build the subprocess command invoking ``opensteuerauszug.steuerauszug``."""
    if runner.mode == "uv":
        cmd = [runner.executable, "run", "--project", str(worktree)]
        if runner.locked:
            cmd.append("--locked")
        cmd.extend(["python", "-m", "opensteuerauszug.steuerauszug", *cli_args])
        return cmd

    if not runner.inject_src:
        return [runner.executable, "-m", "opensteuerauszug.steuerauszug", *cli_args]

    worktree_src = worktree / "src"
    bootstrap = (
        "import runpy, sys; "
        f"sys.path.insert(0, {str(worktree_src)!r}); "
        f"sys.argv = ['opensteuerauszug.steuerauszug', *{list(cli_args)!r}]; "
        "runpy.run_module('opensteuerauszug.steuerauszug', run_name='__main__')"
    )
    return [runner.executable, "-c", bootstrap]


def _detect_tax_year(parts: Iterable[str], default: int) -> int:
    for part in parts:
        match = _YEAR_RE.search(part)
        if match:
            return int(match.group(1))
    return default


def _sanitize_slug(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")
    return cleaned or "sample"


def _unique_slug(base_slug: str, used: set[str]) -> str:
    slug = base_slug
    counter = 2
    while slug in used:
        slug = f"{base_slug}_{counter}"
        counter += 1
    used.add(slug)
    return slug


def _find_sample_dirs(root: Path, extensions: tuple[str, ...]) -> list[Path]:
    """Return directories under *root* that directly contain matching sample files."""
    if not root.is_dir():
        return []
    result: list[Path] = []
    for current_dir, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d
            for d in dirnames
            if not d.startswith((".", "_")) and d.lower() not in _IGNORED_DIR_NAMES
        )
        curr_path = Path(current_dir)
        if curr_path.name.startswith((".", "_")) or curr_path.name.lower() in _IGNORED_DIR_NAMES:
            continue
        if any(name.lower().endswith(extensions) for name in filenames):
            result.append(curr_path)
    return sorted(result)


def discover_jobs(
    extra_sample_dir: Optional[Path],
    base_worktree: Path,
    mode: str,
    importers: Sequence[str],
    include_repo_samples: bool,
) -> list[Job]:
    """Discover import and/or raw-XML sample jobs deterministically."""
    jobs: list[Job] = []

    if mode in ("both", "imports") and extra_sample_dir is not None:
        import_root = extra_sample_dir / "import"
        selected_importers = tuple(importers) if importers else _DEFAULT_IMPORTERS
        for importer in selected_importers:
            importer_dir = import_root / importer
            if not importer_dir.is_dir():
                continue
            used_slugs: set[str] = set()
            if importer == "ibkr":
                for xml_file in sorted(importer_dir.glob("*.xml")):
                    if not xml_file.is_file():
                        continue
                    slug = _unique_slug(_sanitize_slug(xml_file.stem), used_slugs)
                    tax_year = _detect_tax_year((xml_file.name,), _DEFAULT_IMPORT_YEAR)
                    jobs.append(
                        Job(
                            kind="imports",
                            importer=importer,
                            slug=slug,
                            input_path=xml_file,
                            tax_year=tax_year,
                            raw_import=False,
                            label=f"imports/{importer}/{slug}",
                        )
                    )
            else:
                extensions = _IMPORTER_DIR_EXTENSIONS.get(importer, (".pdf", ".json", ".csv"))
                for sample_dir in _find_sample_dirs(importer_dir, extensions):
                    rel = sample_dir.relative_to(importer_dir)
                    raw_slug = importer if str(rel) == "." else "_".join(rel.parts)
                    slug = _unique_slug(_sanitize_slug(raw_slug), used_slugs)
                    tax_year = _detect_tax_year(reversed(rel.parts), _DEFAULT_IMPORT_YEAR)
                    jobs.append(
                        Job(
                            kind="imports",
                            importer=importer,
                            slug=slug,
                            input_path=sample_dir,
                            tax_year=tax_year,
                            raw_import=False,
                            label=f"imports/{importer}/{slug}",
                        )
                    )

    if mode in ("both", "samples"):
        used_slugs = set()
        sample_roots: list[Path] = []
        if include_repo_samples:
            repo_samples = base_worktree / "tests" / "samples"
            if repo_samples.is_dir():
                sample_roots.append(repo_samples)
        if extra_sample_dir is not None and extra_sample_dir.is_dir():
            # Avoid duplicating if EXTRA_SAMPLE_DIR already points to tests/samples
            resolved_roots = {r.resolve() for r in sample_roots}
            if extra_sample_dir.resolve() not in resolved_roots:
                sample_roots.append(extra_sample_dir)

        seen_files: set[Path] = set()
        for root in sample_roots:
            for xml_file in sorted(root.glob("*.xml")):
                resolved = xml_file.resolve()
                if not xml_file.is_file() or resolved in seen_files:
                    continue
                seen_files.add(resolved)
                slug = _unique_slug(_sanitize_slug(xml_file.stem), used_slugs)
                tax_year = _detect_tax_year((xml_file.name,), _DEFAULT_SAMPLE_YEAR)
                jobs.append(
                    Job(
                        kind="samples",
                        importer=None,
                        slug=slug,
                        input_path=xml_file,
                        tax_year=tax_year,
                        raw_import=True,
                        label=f"samples/{slug}",
                    )
                )

    return jobs


def _normalize_decimal_lexeme(value: str) -> str:
    if not _DECIMAL_LEXEME_RE.match(value):
        return value
    try:
        return format(Decimal(value).normalize(), "f")
    except (InvalidOperation, ValueError):
        return value


def _normalize_decimal_values(element: ET._Element) -> None:
    for attr_name, attr_value in list(element.attrib.items()):
        element.attrib[attr_name] = _normalize_decimal_lexeme(attr_value)
    if element.text:
        stripped = element.text.strip()
        if stripped:
            normalized = _normalize_decimal_lexeme(stripped)
            if normalized != stripped:
                element.text = normalized
    for child in element:
        _normalize_decimal_values(child)


def normalize_xml_for_diff(xml_bytes: bytes, ignore_creation_date: bool = True) -> str:
    """Canonicalize XML for readable, stable unified diffs."""
    parser = ET.XMLParser(remove_blank_text=True)
    tree = ET.fromstring(xml_bytes, parser=parser)
    if ignore_creation_date and "creationDate" in tree.attrib:
        tree.attrib["creationDate"] = "<IGNORED>"
    c14n_bytes = ET.tostring(tree, method="c14n")
    tree = ET.fromstring(c14n_bytes, parser=parser)
    _normalize_decimal_values(tree)
    return ET.tostring(tree, pretty_print=True, encoding="unicode").replace('=".', '="0.')


def compare_xml(
    base_path: Path,
    head_path: Path,
    label: str,
    ignore_creation_date: bool = True,
) -> FileComparison:
    """Compare two generated XML files."""
    if not base_path.is_file() or not head_path.is_file():
        missing = []
        if not base_path.is_file():
            missing.append("base")
        if not head_path.is_file():
            missing.append("head")
        return FileComparison(
            kind="xml", status="missing", detail=f"missing in {', '.join(missing)}"
        )

    base_bytes = base_path.read_bytes()
    head_bytes = head_path.read_bytes()
    if base_bytes == head_bytes:
        return FileComparison(kind="xml", status="exact")

    try:
        base_norm = normalize_xml_for_diff(base_bytes, ignore_creation_date=ignore_creation_date)
        head_norm = normalize_xml_for_diff(head_bytes, ignore_creation_date=ignore_creation_date)
    except ET.XMLSyntaxError as exc:
        base_text = base_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
        head_text = head_bytes.decode("utf-8", errors="replace").splitlines(keepends=True)
        diff = "".join(
            difflib.unified_diff(
                base_text,
                head_text,
                fromfile=f"base/{label}.xml",
                tofile=f"head/{label}.xml",
            )
        )
        return FileComparison(
            kind="xml", status="diff", detail=f"invalid XML: {exc}", diff_text=diff
        )

    if base_norm == head_norm:
        note = "bytes differ, normalized XML matches"
        if ignore_creation_date:
            note += " (creationDate ignored)"
        return FileComparison(kind="xml", status="normalized-match", detail=note)

    diff = "".join(
        difflib.unified_diff(
            base_norm.splitlines(keepends=True),
            head_norm.splitlines(keepends=True),
            fromfile=f"base/{label}.xml",
            tofile=f"head/{label}.xml",
        )
    )
    return FileComparison(
        kind="xml", status="diff", detail="normalized XML differs", diff_text=diff
    )


def _extract_pdf_info(pdf_path: Path) -> tuple[int, list[tuple[float, float]], list[str]]:
    reader = PdfReader(str(pdf_path))
    sizes: list[tuple[float, float]] = []
    texts: list[str] = []
    for page in reader.pages:
        box = page.mediabox
        sizes.append((round(float(box.width), 2), round(float(box.height), 2)))
        texts.append((page.extract_text() or "").strip())
    return len(reader.pages), sizes, texts


def compare_pdf(base_path: Path, head_path: Path, label: str) -> FileComparison:
    """Compare two generated PDF files by bytes, then page count/size and text."""
    if not base_path.is_file() or not head_path.is_file():
        missing = []
        if not base_path.is_file():
            missing.append("base")
        if not head_path.is_file():
            missing.append("head")
        return FileComparison(
            kind="pdf", status="missing", detail=f"missing in {', '.join(missing)}"
        )

    if base_path.read_bytes() == head_path.read_bytes():
        return FileComparison(kind="pdf", status="exact")

    try:
        base_pages, base_sizes, base_texts = _extract_pdf_info(base_path)
        head_pages, head_sizes, head_texts = _extract_pdf_info(head_path)
    except Exception as exc:
        return FileComparison(kind="pdf", status="diff", detail=f"failed to parse PDF: {exc}")

    notes: list[str] = []
    diff_chunks: list[str] = []

    if base_pages != head_pages:
        notes.append(f"page count {base_pages} -> {head_pages}")
    if base_sizes != head_sizes:
        notes.append("page sizes differ")

    max_pages = max(base_pages, head_pages)
    text_diff_pages: list[int] = []
    for idx in range(max_pages):
        b_text = base_texts[idx] if idx < base_pages else ""
        h_text = head_texts[idx] if idx < head_pages else ""
        if b_text != h_text:
            text_diff_pages.append(idx + 1)
            chunk = "".join(
                difflib.unified_diff(
                    (b_text + "\n").splitlines(keepends=True) if b_text else [],
                    (h_text + "\n").splitlines(keepends=True) if h_text else [],
                    fromfile=f"base/{label}.pdf#page{idx + 1}",
                    tofile=f"head/{label}.pdf#page{idx + 1}",
                )
            )
            diff_chunks.append(chunk)

    if not notes and not text_diff_pages:
        return FileComparison(
            kind="pdf",
            status="text-match",
            detail=f"bytes differ, {base_pages} page(s) match in size and text",
        )

    if text_diff_pages:
        pages_str = ", ".join(str(p) for p in text_diff_pages)
        notes.append(f"text differs on page(s): {pages_str}")

    return FileComparison(
        kind="pdf",
        status="diff",
        detail="; ".join(notes),
        diff_text="".join(diff_chunks),
    )


def _job_output_dir(side_dir: Path, job: Job) -> Path:
    if job.importer:
        return side_dir / job.kind / job.importer
    return side_dir / job.kind


def run_job(
    job: Job,
    worktree: Path,
    runner: Runner,
    side_dir: Path,
    env: dict[str, str],
    config_path: Optional[Path],
    kursliste_dir: Optional[Path],
    identifiers_csv: Optional[Path],
    tax_calculation_level: str,
    phases: Sequence[str],
) -> JobResult:
    """Execute one sample/import job for a single worktree."""
    out_dir = _job_output_dir(side_dir, job)
    out_dir.mkdir(parents=True, exist_ok=True)
    debug_dir = out_dir / f"debug_{job.slug}"
    xml_path = out_dir / f"{job.slug}.xml"
    pdf_path = out_dir / f"{job.slug}.pdf"
    log_path = out_dir / f"{job.slug}.log"

    cli_args: list[str] = ["process", str(job.input_path)]
    if job.raw_import:
        cli_args.append("--raw-import")
    elif job.importer:
        cli_args.extend(["--importer", job.importer])

    for phase in phases:
        cli_args.extend(["-p", phase])

    cli_args.extend(
        [
            "--tax-year",
            str(job.tax_year),
            "--tax-calculation-level",
            tax_calculation_level,
            "-o",
            str(pdf_path),
            "--xml-output",
            str(xml_path),
            "--debug-dump",
            str(debug_dir),
        ]
    )
    if config_path is not None:
        cli_args.extend(["--config", str(config_path)])
    if kursliste_dir is not None:
        cli_args.extend(["--kursliste-dir", str(kursliste_dir)])
    if identifiers_csv is not None:
        cli_args.extend(["--identifiers-csv-path", str(identifiers_csv)])

    cmd = build_steuerauszug_cmd(
        runner=runner,
        worktree=worktree,
        cli_args=cli_args,
    )

    proc = subprocess.run(
        cmd,
        cwd=str(worktree),
        env=env,
        capture_output=True,
        text=True,
    )
    log_content = (
        f"$ {shlex.join(cmd)}\n"
        f"--- exit code: {proc.returncode} ---\n"
        f"--- stdout ---\n{proc.stdout}\n"
        f"--- stderr ---\n{proc.stderr}\n"
    )
    log_path.write_text(log_content, encoding="utf-8")

    return JobResult(
        job=job,
        returncode=proc.returncode,
        xml_path=xml_path,
        pdf_path=pdf_path,
        log_path=log_path,
        command=cmd,
    )


def _tail(path: Path, max_lines: int = 25) -> str:
    if not path.is_file():
        return ""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])


def _truncate_diff(diff_text: str, max_lines: int) -> str:
    lines = diff_text.splitlines()
    if max_lines <= 0 or len(lines) <= max_lines:
        return diff_text
    omitted = len(lines) - max_lines
    return (
        "\n".join(lines[:max_lines])
        + f"\n... ({omitted} more lines omitted; see saved diff file)\n"
    )


def _resolve_optional_resource(
    explicit: Optional[str],
    relative: Path,
    search_roots: Sequence[Path],
) -> Optional[Path]:
    if explicit:
        path = _expand_path(explicit)
        if not path.exists():
            raise ValueError(f"Path does not exist: {path}")
        return path
    for root in search_roots:
        candidate = root / relative
        if candidate.exists():
            return candidate.resolve()
    return None


def _parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Compare XML and PDF outputs produced by two worktrees (or git refs) "
            "using the same EXTRA_SAMPLE_DIR / private/samples inputs."
        )
    )
    parser.add_argument("base", help="Base worktree directory path or git ref (e.g. . or main)")
    parser.add_argument("head", help="Head/PR worktree directory path or git ref")
    parser.add_argument(
        "--extra-sample-dir",
        help=(
            "Directory exported as EXTRA_SAMPLE_DIR for both runs. "
            "Defaults to existing EXTRA_SAMPLE_DIR env/.env, else base/private/samples."
        ),
    )
    parser.add_argument(
        "--mode",
        choices=("both", "imports", "samples"),
        default="both",
        help="Which inputs to run (default: both).",
    )
    parser.add_argument(
        "--importer",
        action="append",
        dest="importers",
        default=[],
        help="Limit import mode to specific importer(s) (repeatable).",
    )
    parser.add_argument(
        "--no-repo-samples",
        action="store_true",
        help="Exclude base/tests/samples/*.xml when running in samples/both mode.",
    )
    parser.add_argument(
        "--tax-calculation-level",
        choices=("none", "minimal", "kursliste", "fillin"),
        default="kursliste",
        help="Tax calculation level (default: kursliste).",
    )
    parser.add_argument(
        "--minimal",
        action="store_true",
        help="Shortcut for --tax-calculation-level minimal.",
    )
    parser.add_argument(
        "--phases",
        help="Comma-separated phases to run for raw samples (default: calculate,render).",
    )
    parser.add_argument(
        "--config", help="Path to config.toml (defaults to base/anchor config.toml)."
    )
    parser.add_argument(
        "--kursliste-dir",
        help="Path to Kursliste directory (defaults to base/anchor data/kursliste).",
    )
    parser.add_argument(
        "--identifiers-csv",
        help="Path to security_identifiers.csv (defaults to base/anchor data/security_identifiers.csv).",
    )
    parser.add_argument(
        "--output-dir",
        help="Directory for base/head outputs and saved diffs (defaults to a temporary directory).",
    )
    parser.add_argument(
        "--keep",
        action="store_true",
        help="Keep the temporary output directory even when all comparisons match.",
    )
    parser.add_argument(
        "--no-ignore-creation-date",
        action="store_true",
        help="Do not mask the root creationDate attribute when comparing XMLs.",
    )
    parser.add_argument(
        "--only-summary",
        action="store_true",
        help="Print only the summary table without inline unified diffs.",
    )
    parser.add_argument(
        "--max-diff-lines",
        type=int,
        default=200,
        help="Maximum inline diff lines per file (0 = unlimited, default: 200).",
    )
    parser.add_argument("--python-base", help="Python interpreter to use for the base worktree.")
    parser.add_argument("--python-head", help="Python interpreter to use for the head worktree.")
    parser.add_argument(
        "--no-uv",
        action="store_true",
        help="Do not use 'uv run'; fall back directly to .venv/bin/python or current Python.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show resolved paths, interpreters, and discovered jobs without running.",
    )
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _parse_args(argv)
    cwd = Path.cwd().resolve()
    repo_root = _find_git_root(cwd) or cwd

    temp_wt_dir = Path(tempfile.mkdtemp(prefix="osa-compare-wt-"))
    created_temp_output = args.output_dir is None
    out_dir = (
        _expand_path(args.output_dir)
        if args.output_dir
        else Path(tempfile.mkdtemp(prefix="osa-compare-out-"))
    )

    base_handle: Optional[WorktreeHandle] = None
    head_handle: Optional[WorktreeHandle] = None
    keep_output = args.keep or not created_temp_output

    try:
        base_handle = _resolve_worktree(args.base, "base", temp_wt_dir, repo_root)
        head_handle = _resolve_worktree(args.head, "head", temp_wt_dir, repo_root)

        extra_sample_dir = resolve_extra_sample_dir(
            args.extra_sample_dir,
            base_worktree=base_handle.path,
            anchor_dir=cwd,
        )
        if extra_sample_dir is not None and not extra_sample_dir.is_dir():
            print(f"Error: EXTRA_SAMPLE_DIR does not exist: {extra_sample_dir}", file=sys.stderr)
            return 2

        resource_roots = [base_handle.path, cwd]
        config_path = _resolve_optional_resource(args.config, Path("config.toml"), resource_roots)
        kursliste_dir = _resolve_optional_resource(
            args.kursliste_dir, Path("data/kursliste"), resource_roots
        )
        identifiers_csv = _resolve_optional_resource(
            args.identifiers_csv, Path("data/security_identifiers.csv"), resource_roots
        )

        prefer_uv = not args.no_uv
        base_runner = resolve_runner_for_worktree(
            base_handle.path, override=args.python_base, prefer_uv=prefer_uv
        )
        head_runner = resolve_runner_for_worktree(
            head_handle.path, override=args.python_head, prefer_uv=prefer_uv
        )

        tax_calc_level = "minimal" if args.minimal else args.tax_calculation_level
        sample_phases = (
            [p.strip() for p in args.phases.split(",") if p.strip()]
            if args.phases
            else ["calculate", "render"]
        )

        jobs = discover_jobs(
            extra_sample_dir=extra_sample_dir,
            base_worktree=base_handle.path,
            mode=args.mode,
            importers=args.importers,
            include_repo_samples=not args.no_repo_samples,
        )

        print(f"Base worktree:    {base_handle.path} ({args.base})")
        print(f"Head worktree:    {head_handle.path} ({args.head})")
        print(f"EXTRA_SAMPLE_DIR: {extra_sample_dir or '(not set)'}")
        print(f"Base runner:      {base_runner.describe()}")
        print(f"Head runner:      {head_runner.describe()}")
        print(f"Config:           {config_path or '(default)'}")
        print(f"Kursliste dir:    {kursliste_dir or '(default)'}")
        print(f"Identifiers CSV:  {identifiers_csv or '(default)'}")
        print(f"Calc level:       {tax_calc_level}")
        print(f"Output dir:       {out_dir}")
        print(f"Discovered jobs:  {len(jobs)}")
        for job in jobs:
            print(f"  - {job.label} (tax_year={job.tax_year}): {job.input_path}")

        if not jobs:
            print("No sample or import jobs found to compare.", file=sys.stderr)
            return 2

        if args.dry_run:
            return 0

        env = os.environ.copy()
        if extra_sample_dir is not None:
            env["EXTRA_SAMPLE_DIR"] = str(extra_sample_dir)

        base_out = out_dir / "base"
        head_out = out_dir / "head"
        diffs_dir = out_dir / "diffs"
        diffs_dir.mkdir(parents=True, exist_ok=True)

        ignore_creation_date = not args.no_ignore_creation_date
        has_failure = False
        has_diff = False

        print("\nRunning comparisons...")
        summary_rows: list[tuple[str, str, str, str]] = []
        inline_diffs: list[tuple[str, Path, str]] = []

        for job in jobs:
            print(f"  [{job.label}] running base...", flush=True)
            job_phases = sample_phases if job.raw_import else []
            base_res = run_job(
                job=job,
                worktree=base_handle.path,
                runner=base_runner,
                side_dir=base_out,
                env=env,
                config_path=config_path,
                kursliste_dir=kursliste_dir,
                identifiers_csv=identifiers_csv,
                tax_calculation_level=tax_calc_level,
                phases=job_phases,
            )
            print(f"  [{job.label}] running head...", flush=True)
            head_res = run_job(
                job=job,
                worktree=head_handle.path,
                runner=head_runner,
                side_dir=head_out,
                env=env,
                config_path=config_path,
                kursliste_dir=kursliste_dir,
                identifiers_csv=identifiers_csv,
                tax_calculation_level=tax_calc_level,
                phases=job_phases,
            )

            if base_res.returncode != 0 or head_res.returncode != 0:
                has_failure = True
                keep_output = True
                status = f"base={base_res.returncode}, head={head_res.returncode}"
                summary_rows.append((job.label, "ERROR", "ERROR", status))
                if base_res.returncode != 0:
                    print(f"    BASE FAILED (rc={base_res.returncode}), log: {base_res.log_path}")
                    print(_tail(base_res.log_path))
                if head_res.returncode != 0:
                    print(f"    HEAD FAILED (rc={head_res.returncode}), log: {head_res.log_path}")
                    print(_tail(head_res.log_path))
                continue

            xml_cmp = compare_xml(
                base_res.xml_path,
                head_res.xml_path,
                label=job.label,
                ignore_creation_date=ignore_creation_date,
            )
            pdf_cmp = compare_pdf(base_res.pdf_path, head_res.pdf_path, label=job.label)

            details = [d for d in (xml_cmp.detail, pdf_cmp.detail) if d]
            summary_rows.append((job.label, xml_cmp.status, pdf_cmp.status, "; ".join(details)))

            for cmp_res in (xml_cmp, pdf_cmp):
                if cmp_res.status in ("diff", "missing"):
                    has_diff = True
                    keep_output = True
                    if cmp_res.diff_text:
                        diff_name = f"{_sanitize_slug(job.label)}.{cmp_res.kind}.diff"
                        diff_file = diffs_dir / diff_name
                        diff_file.write_text(cmp_res.diff_text, encoding="utf-8")
                        inline_diffs.append(
                            (f"{job.label} ({cmp_res.kind})", diff_file, cmp_res.diff_text)
                        )

        print("\nSummary:")
        col_w = max((len(row[0]) for row in summary_rows), default=10)
        print(f"  {'Job':<{col_w}}  {'XML':<16}  {'PDF':<12}  Notes")
        print(f"  {'-' * col_w}  {'-' * 16}  {'-' * 12}  -----")
        for label, xml_status, pdf_status, notes in summary_rows:
            print(f"  {label:<{col_w}}  {xml_status:<16}  {pdf_status:<12}  {notes}")

        if inline_diffs and not args.only_summary:
            print("\nDiffs:")
            for title, diff_file, diff_text in inline_diffs:
                print(f"\n=== {title} (full diff: {diff_file}) ===")
                print(_truncate_diff(diff_text, args.max_diff_lines))

        if keep_output:
            print(f"\nOutputs kept in: {out_dir}")

        if has_failure:
            return 2
        if has_diff:
            return 1
        return 0
    except (ValueError, RuntimeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    finally:
        if base_handle is not None:
            _remove_temp_worktree(repo_root, base_handle)
        if head_handle is not None:
            _remove_temp_worktree(repo_root, head_handle)
        shutil.rmtree(temp_wt_dir, ignore_errors=True)
        if not keep_output and created_temp_output:
            shutil.rmtree(out_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
