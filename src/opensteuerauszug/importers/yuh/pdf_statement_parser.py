"""Parsers for optional Yuh account and withholding-tax PDF statements.

Yuh exports activity CSV files without balance snapshots and omits certain
internal fees (e.g. annual tax-statement charges). It also books ADR dividends
in CSV exports on cash settlement dates with withholding tax and ADR fees
combined. When the free official Yuh PDF statements are placed alongside the
CSV files, this module extracts authoritative closing cash balances, client
number, IBAN, and dividend/withholding-tax dates and amounts.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Sequence

from pypdf import PdfReader, errors as pypdf_errors

_ACCOUNT_PERIOD_RE = re.compile(
    r"Account statement from (\d{2}\.\d{2}\.\d{4}) to (\d{2}\.\d{2}\.\d{4})"
)
_WITHHOLDING_PERIOD_RE = re.compile(
    r"Coupon/[Dd]ividend and withholding tax statement from (\d{2}\.\d{2}\.\d{4}) to (\d{2}\.\d{2}\.\d{4})"
)
_CLIENT_RE = re.compile(r"(?:^|\n)Client\s*:?\s*(\d+)\b")
_IBAN_ACCOUNT_RE = re.compile(r"(?:^|\n)IBAN\s*:?\s*([A-Z]{2}[0-9]{2}(?: ?[0-9A-Z]{1,4}){3,7})")
_IBAN_WITHHOLDING_RE = re.compile(r"(?:IBAN\s*:?\s*|Account\s+)([A-Z]{2}[0-9]{2}[0-9A-Z ]{11,30})")
_ACCOUNT_SECTION_RE = re.compile(r"^Account statement in ([A-Z]{3})\s*$")
_SPLIT_BALANCE_LINE_RE = re.compile(r"^\s*([\d'’\u2019\u2018.,-]+)\s+([A-Z]{3})\s*$")

_NUM = r"[\d'’\u2019\u2018.,-]+"
_POS_NUM = r"[\d'’\u2019\u2018.,]+"
_ISIN = r"[A-Z]{2}[A-Z0-9]{9}[0-9]"
_EVENT = r"DIVIDENDS|CGT\.DISTRIB"
_DATE_SHORT = r"\d{2}\.\d{2}\.\d{2,4}"

_ISO_CCY_RE = re.compile(r"^[A-Z]{3}$")

_WH_CHF_NEW_RE = re.compile(
    rf"^(.+?)\s+({_ISIN})\s+({_EVENT})\s+({_POS_NUM})\s+({_POS_NUM})\s+({_DATE_SHORT})"
    rf"\s+({_POS_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})$"
)
_WH_CHF_CONT_RE = re.compile(
    rf"^({_EVENT})\s+({_POS_NUM})\s+({_POS_NUM})\s+({_DATE_SHORT})"
    rf"\s+({_POS_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})\s+({_NUM})$"
)
_WH_FX_NEW_RE = re.compile(
    rf"^(.+?)\s+({_ISIN})\s+({_EVENT})\s+({_POS_NUM})\s+({_POS_NUM})\s+({_DATE_SHORT})"
    rf"(?:\s+([A-Z]{{3}}))?$"
)
_WH_FX_CONT_RE = re.compile(
    rf"^({_EVENT})\s+({_POS_NUM})\s+({_POS_NUM})\s+({_DATE_SHORT})(?:\s+([A-Z]{{3}}))?$"
)

_SKIP_EXACT_LINES = {
    "Recorded entries",
    "Rate",
    "Gross",
    "Revenue",
    "Withholding",
    "Tax",
    "Add.",
    "Deductions",
    "Net",
    "S.E. & O.",
}
_SKIP_PREFIXES = (
    "Coupon/Dividend",
    "Account ",
    "Yuh banking services",
    "a bank regulated",
    "Swissquote Bank",
    "Printed on ",
    "Security ISIN Event",
    "Total entries in CHF",
)
_PAGE_FOOTER_RE = re.compile(r"^Page \d+ / \d+$")


@dataclass(frozen=True)
class YuhAccountStatement:
    """Authoritative period-end metadata parsed from a Yuh account statement PDF."""

    period_from: date
    period_to: date
    closing_balances: Dict[str, Decimal] = field(default_factory=dict)
    client_number: Optional[str] = None
    iban: Optional[str] = None
    source_file: str = ""


@dataclass(frozen=True)
class YuhWithholdingEntry:
    """One recorded distribution entry parsed from a Yuh withholding-tax PDF."""

    security_name: str
    isin: str
    event: str
    quantity: Decimal
    rate_per_unit: Decimal
    payment_date: date
    is_chf: bool
    original_currency: Optional[str]
    exchange_rate: Decimal
    gross_orig: Decimal
    gross_chf: Decimal
    wht_orig: Decimal
    wht_chf: Decimal
    add_ded_orig: Decimal
    add_ded_chf: Decimal
    net_orig: Decimal
    net_chf: Decimal


@dataclass(frozen=True)
class YuhWithholdingStatement:
    """Authoritative dividend/WHT data parsed from a Yuh withholding-tax PDF."""

    period_from: date
    period_to: date
    entries: List[YuhWithholdingEntry] = field(default_factory=list)
    client_number: Optional[str] = None
    iban: Optional[str] = None
    source_file: str = ""


def _parse_pdf_decimal(raw: str) -> Decimal:
    cleaned = (
        raw.replace("'", "")
        .replace("\u2019", "")
        .replace("\u2018", "")
        .replace(",", "")
        .replace(" ", "")
        .strip()
    )
    return Decimal(cleaned)


def _parse_yuh_date(raw: str) -> date:
    fmt = "%d.%m.%Y" if len(raw.split(".")[-1]) == 4 else "%d.%m.%y"
    return datetime.strptime(raw.strip(), fmt).date()


def _normalize_iban(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    normalized = re.sub(r"\s+", "", raw).upper()
    if 15 <= len(normalized) <= 30:
        return normalized
    return None


def _normalize_cash_balance(currency: str, amount: Decimal) -> Decimal:
    if currency == "JPY":
        return amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if amount == 0:
        return Decimal("0.00")
    return amount


def _extract_pdf_pages_text(path: str) -> List[str]:
    """Extract text per page from *path*, suppressing noisy pypdf CFF font warnings."""
    pypdf_logger = logging.getLogger("pypdf")
    prev_level = pypdf_logger.level
    pypdf_logger.setLevel(logging.ERROR)
    try:
        reader = PdfReader(path)
        return [page.extract_text() or "" for page in reader.pages]
    except (OSError, pypdf_errors.PyPdfError):
        return []
    finally:
        pypdf_logger.setLevel(prev_level)


def parse_yuh_account_statement_text(
    pages_text: Sequence[str], source_file: str = ""
) -> Optional[YuhAccountStatement]:
    """Parse a Yuh account statement from extracted per-page text."""
    if not pages_text:
        return None
    full_text = "\n".join(pages_text)
    period_match = _ACCOUNT_PERIOD_RE.search(full_text)
    if not period_match:
        return None

    period_from_str, period_to_str = period_match.group(1), period_match.group(2)
    period_from = _parse_yuh_date(period_from_str)
    period_to = _parse_yuh_date(period_to_str)

    client_match = _CLIENT_RE.search(full_text)
    client_number = client_match.group(1) if client_match else None

    iban_match = _IBAN_ACCOUNT_RE.search(full_text)
    iban = _normalize_iban(iban_match.group(1)) if iban_match else None

    closing_balances: Dict[str, Decimal] = {}
    balance_line_re = re.compile(
        rf"^Balance at {re.escape(period_to_str)}\s+({_NUM})\s+([A-Z]{{3}})\s*$"
    )
    current_ccy: Optional[str] = None
    for raw_line in full_text.splitlines():
        line = raw_line.strip()
        sec_match = _ACCOUNT_SECTION_RE.match(line)
        if sec_match:
            current_ccy = sec_match.group(1)
            continue
        bal_match = balance_line_re.match(line)
        if bal_match:
            ccy = bal_match.group(2)
            if current_ccy is None or ccy == current_ccy:
                closing_balances[ccy] = _normalize_cash_balance(
                    ccy, _parse_pdf_decimal(bal_match.group(1))
                )

    # Fallback: parse Page 1 "Closing balance split across all currencies" section.
    split_marker = "Closing balance split across all currencies"
    first_page = pages_text[0]
    marker_idx = first_page.find(split_marker)
    if marker_idx != -1:
        after_marker = first_page[marker_idx + len(split_marker) :]
        for raw_line in after_marker.splitlines():
            m = _SPLIT_BALANCE_LINE_RE.match(raw_line)
            if m:
                ccy = m.group(2)
                if ccy not in closing_balances:
                    closing_balances[ccy] = _normalize_cash_balance(
                        ccy, _parse_pdf_decimal(m.group(1))
                    )

    return YuhAccountStatement(
        period_from=period_from,
        period_to=period_to,
        closing_balances=closing_balances,
        client_number=client_number,
        iban=iban,
        source_file=source_file,
    )


def parse_yuh_account_statement_pdf(path: str) -> Optional[YuhAccountStatement]:
    """Read and parse a Yuh account statement PDF file, returning None if not one."""
    pages_text = _extract_pdf_pages_text(path)
    return parse_yuh_account_statement_text(pages_text, source_file=os.path.basename(path))


def _should_skip_withholding_line(line: str) -> bool:
    if not line or line in _SKIP_EXACT_LINES:
        return True
    if line.startswith(_SKIP_PREFIXES):
        return True
    if _PAGE_FOOTER_RE.match(line):
        return True
    return False


def _try_parse_fx_tail(
    lines: Sequence[str],
    header_end_idx: int,
    *,
    security_name: str,
    isin: str,
    event: str,
    quantity: Decimal,
    rate_per_unit: Decimal,
    payment_date: date,
    inline_currency: Optional[str],
) -> Optional[tuple[YuhWithholdingEntry, int]]:
    """Parse the multi-line FX tail following a foreign-currency withholding header line."""
    total = len(lines)
    orig_currency = inline_currency
    offset = header_end_idx

    if (
        offset + 10 < total
        and _ISO_CCY_RE.match(lines[offset])
        and lines[offset] != "CHF"
        and lines[offset + 1] == "CHF"
        and lines[offset + 2] == "-"
    ):
        if orig_currency is None:
            orig_currency = lines[offset]
        offset += 1

    if offset + 10 < total and lines[offset] == "CHF" and lines[offset + 1] == "-":
        entry = YuhWithholdingEntry(
            security_name=security_name,
            isin=isin,
            event=event,
            quantity=quantity,
            rate_per_unit=rate_per_unit,
            payment_date=payment_date,
            is_chf=False,
            original_currency=orig_currency,
            exchange_rate=_parse_pdf_decimal(lines[offset + 2]),
            gross_orig=_parse_pdf_decimal(lines[offset + 3]),
            gross_chf=_parse_pdf_decimal(lines[offset + 4]),
            wht_orig=_parse_pdf_decimal(lines[offset + 5]),
            wht_chf=_parse_pdf_decimal(lines[offset + 6]),
            add_ded_orig=_parse_pdf_decimal(lines[offset + 7]),
            add_ded_chf=_parse_pdf_decimal(lines[offset + 8]),
            net_orig=_parse_pdf_decimal(lines[offset + 9]),
            net_chf=_parse_pdf_decimal(lines[offset + 10]),
        )
        return entry, offset + 11
    return None


def _try_parse_chf_new_entry(line: str) -> Optional[YuhWithholdingEntry]:
    m = _WH_CHF_NEW_RE.match(line)
    if not m:
        return None
    gross = _parse_pdf_decimal(m.group(8))
    wht = _parse_pdf_decimal(m.group(9))
    add_ded = _parse_pdf_decimal(m.group(10))
    net = _parse_pdf_decimal(m.group(11))
    return YuhWithholdingEntry(
        security_name=m.group(1).strip(),
        isin=m.group(2),
        event=m.group(3),
        quantity=_parse_pdf_decimal(m.group(4)),
        rate_per_unit=_parse_pdf_decimal(m.group(5)),
        payment_date=_parse_yuh_date(m.group(6)),
        is_chf=True,
        original_currency="CHF",
        exchange_rate=Decimal("1"),
        gross_orig=gross,
        gross_chf=gross,
        wht_orig=wht,
        wht_chf=wht,
        add_ded_orig=add_ded,
        add_ded_chf=add_ded,
        net_orig=net,
        net_chf=net,
    )


def parse_yuh_withholding_statement_text(
    pages_text: Sequence[str], source_file: str = ""
) -> Optional[YuhWithholdingStatement]:
    """Parse a Yuh coupon/dividend and withholding-tax statement from per-page text."""
    if not pages_text:
        return None
    full_text = "\n".join(pages_text)
    period_match = _WITHHOLDING_PERIOD_RE.search(full_text)
    if not period_match:
        return None

    period_from = _parse_yuh_date(period_match.group(1))
    period_to = _parse_yuh_date(period_match.group(2))

    client_match = _CLIENT_RE.search(full_text)
    client_number = client_match.group(1) if client_match else None

    iban_match = _IBAN_WITHHOLDING_RE.search(full_text)
    iban = _normalize_iban(iban_match.group(1)) if iban_match else None

    lines: List[str] = []
    for page_text in pages_text:
        if "Recorded entries" not in page_text:
            continue
        for raw_line in page_text.splitlines():
            line = raw_line.strip()
            if not _should_skip_withholding_line(line):
                lines.append(line)

    entries: List[YuhWithholdingEntry] = []
    current_name: Optional[str] = None
    current_isin: Optional[str] = None
    idx = 0
    total = len(lines)
    label = source_file or "withholding PDF"

    while idx < total:
        line = lines[idx]

        chf_entry = _try_parse_chf_new_entry(line)
        if chf_entry is not None:
            current_name = chf_entry.security_name
            current_isin = chf_entry.isin
            entries.append(chf_entry)
            idx += 1
            continue

        m = _WH_CHF_CONT_RE.match(line)
        if m and current_name and current_isin:
            gross = _parse_pdf_decimal(m.group(6))
            wht = _parse_pdf_decimal(m.group(7))
            add_ded = _parse_pdf_decimal(m.group(8))
            net = _parse_pdf_decimal(m.group(9))
            entries.append(
                YuhWithholdingEntry(
                    security_name=current_name,
                    isin=current_isin,
                    event=m.group(1),
                    quantity=_parse_pdf_decimal(m.group(2)),
                    rate_per_unit=_parse_pdf_decimal(m.group(3)),
                    payment_date=_parse_yuh_date(m.group(4)),
                    is_chf=True,
                    original_currency="CHF",
                    exchange_rate=Decimal("1"),
                    gross_orig=gross,
                    gross_chf=gross,
                    wht_orig=wht,
                    wht_chf=wht,
                    add_ded_orig=add_ded,
                    add_ded_chf=add_ded,
                    net_orig=net,
                    net_chf=net,
                )
            )
            idx += 1
            continue

        m = _WH_FX_NEW_RE.match(line)
        if m:
            parsed_fx = _try_parse_fx_tail(
                lines,
                idx + 1,
                security_name=m.group(1).strip(),
                isin=m.group(2),
                event=m.group(3),
                quantity=_parse_pdf_decimal(m.group(4)),
                rate_per_unit=_parse_pdf_decimal(m.group(5)),
                payment_date=_parse_yuh_date(m.group(6)),
                inline_currency=m.group(7),
            )
            if parsed_fx is not None:
                entry, idx = parsed_fx
                current_name = entry.security_name
                current_isin = entry.isin
                entries.append(entry)
                continue

        m = _WH_FX_CONT_RE.match(line)
        if m and current_name and current_isin:
            parsed_fx = _try_parse_fx_tail(
                lines,
                idx + 1,
                security_name=current_name,
                isin=current_isin,
                event=m.group(1),
                quantity=_parse_pdf_decimal(m.group(2)),
                rate_per_unit=_parse_pdf_decimal(m.group(3)),
                payment_date=_parse_yuh_date(m.group(4)),
                inline_currency=m.group(5),
            )
            if parsed_fx is not None:
                entry, idx = parsed_fx
                entries.append(entry)
                continue

        # Handle a security name wrapped onto the line immediately preceding the entry.
        if idx + 1 < total:
            combined = f"{line} {lines[idx + 1]}"
            chf_wrapped = _try_parse_chf_new_entry(combined)
            if chf_wrapped is not None:
                current_name = chf_wrapped.security_name
                current_isin = chf_wrapped.isin
                entries.append(chf_wrapped)
                idx += 2
                continue
            m = _WH_FX_NEW_RE.match(combined)
            if m:
                parsed_fx = _try_parse_fx_tail(
                    lines,
                    idx + 2,
                    security_name=m.group(1).strip(),
                    isin=m.group(2),
                    event=m.group(3),
                    quantity=_parse_pdf_decimal(m.group(4)),
                    rate_per_unit=_parse_pdf_decimal(m.group(5)),
                    payment_date=_parse_yuh_date(m.group(6)),
                    inline_currency=m.group(7),
                )
                if parsed_fx is not None:
                    entry, idx = parsed_fx
                    current_name = entry.security_name
                    current_isin = entry.isin
                    entries.append(entry)
                    continue

        raise ValueError(f"{label}: unrecognized line in Recorded entries: {line!r}")

    return YuhWithholdingStatement(
        period_from=period_from,
        period_to=period_to,
        entries=entries,
        client_number=client_number,
        iban=iban,
        source_file=source_file,
    )


def parse_yuh_withholding_statement_pdf(path: str) -> Optional[YuhWithholdingStatement]:
    """Read and parse a Yuh withholding-tax PDF file, returning None if not one."""
    pages_text = _extract_pdf_pages_text(path)
    return parse_yuh_withholding_statement_text(pages_text, source_file=os.path.basename(path))
