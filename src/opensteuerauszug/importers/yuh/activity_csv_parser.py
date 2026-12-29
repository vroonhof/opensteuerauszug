"""Parser for Yuh activity CSV exports.

Yuh exports semicolon-delimited UTF-8 (with BOM) CSV files whose string fields
are often triple-quoted (e.g. ``\"\"\"10x Twitter \"\"\"``). Multiple exports
may cover overlapping or non-chronological filename order, so multi-file
loading deduplicates identical files by SHA-256 and sorts rows chronologically.
"""

from __future__ import annotations

import csv
import hashlib
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import List, Optional, Sequence, Set, Tuple

REQUIRED_COLUMNS: Set[str] = {
    "DATE",
    "ACTIVITY TYPE",
    "ACTIVITY NAME",
    "DEBIT",
    "DEBIT CURRENCY",
    "CREDIT",
    "CREDIT CURRENCY",
    "FEES/COMMISSION",
    "BUY/SELL",
    "QUANTITY",
    "ASSET",
    "PRICE PER UNIT",
}

_WHITESPACE_RE = re.compile(r"\s+")


class YuhActivityType(str, Enum):
    """Known Yuh CSV ``ACTIVITY TYPE`` values."""

    PAYMENT_TRANSACTION_IN = "PAYMENT_TRANSACTION_IN"
    PAYMENT_TRANSACTION_OUT = "PAYMENT_TRANSACTION_OUT"
    CARD_TRANSACTION_OUT = "CARD_TRANSACTION_OUT"
    CARD_TRANSACTION_IN = "CARD_TRANSACTION_IN"
    BANK_AUTO_ORDER_EXECUTED = "BANK_AUTO_ORDER_EXECUTED"
    BANK_ORDER_EXECUTED = "BANK_ORDER_EXECUTED"
    INVEST_ORDER_EXECUTED = "INVEST_ORDER_EXECUTED"
    INVEST_ORDER_CANCELLED = "INVEST_ORDER_CANCELLED"
    CASH_TRANSACTION_OTHER = "CASH_TRANSACTION_OTHER"
    CASH_TRANSACTION_RELATED_OTHER = "CASH_TRANSACTION_RELATED_OTHER"
    SECURITIES_TRANSACTION_OTHER = "SECURITIES_TRANSACTION_OTHER"
    REWARD_RECEIVED = "REWARD_RECEIVED"


@dataclass(frozen=True)
class YuhRow:
    """One parsed row from a Yuh activity CSV export."""

    date: date
    activity_type: YuhActivityType
    activity_name: str
    debit: Optional[Decimal]
    debit_currency: str
    credit: Optional[Decimal]
    credit_currency: str
    fees_commission: Decimal
    buy_sell: str
    quantity: Optional[Decimal]
    asset: str
    price_per_unit: Optional[Decimal]
    source_file: str
    row_num: int


def clean_yuh_text(value: Optional[str]) -> str:
    """Strip surrounding quotes/whitespace and collapse internal whitespace."""
    if not value:
        return ""
    stripped = value.strip().strip('"').strip()
    return _WHITESPACE_RE.sub(" ", stripped)


def _parse_decimal(
    value: Optional[str], column: str, source_file: str, row_num: int
) -> Optional[Decimal]:
    cleaned = clean_yuh_text(value)
    if not cleaned:
        return None
    normalized = cleaned.replace(",", "")
    try:
        return Decimal(normalized)
    except InvalidOperation as exc:
        raise ValueError(
            f"{source_file} row {row_num}: invalid decimal in '{column}': {value!r}"
        ) from exc


def _parse_date(value: Optional[str], source_file: str, row_num: int) -> date:
    cleaned = clean_yuh_text(value)
    try:
        return datetime.strptime(cleaned, "%d/%m/%Y").date()
    except ValueError as exc:
        raise ValueError(
            f"{source_file} row {row_num}: invalid date in 'DATE': {value!r} (expected DD/MM/YYYY)"
        ) from exc


def is_yuh_activity_csv(path: str) -> bool:
    """Return True if *path* starts with a semicolon-delimited Yuh activity header."""
    try:
        with open(path, "r", encoding="utf-8-sig", newline="") as handle:
            for line in handle:
                if line.strip():
                    header = {clean_yuh_text(col).upper() for col in line.split(";")}
                    return REQUIRED_COLUMNS.issubset(header)
    except OSError:
        return False
    return False


def load_yuh_activity_csv(path: str) -> List[YuhRow]:
    """Load and parse all rows from a single Yuh activity CSV file."""
    rows: List[YuhRow] = []
    source_name = os.path.basename(path)
    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle, delimiter=";")
        if reader.fieldnames is None:
            raise ValueError(f"{source_name}: CSV file has no header row.")
        normalized_fields = [clean_yuh_text(name).upper() for name in reader.fieldnames]
        missing = REQUIRED_COLUMNS - set(normalized_fields)
        if missing:
            raise ValueError(f"{source_name}: missing required Yuh CSV columns: {sorted(missing)}")
        reader.fieldnames = normalized_fields

        for row_num, raw in enumerate(reader, start=2):
            if not any(v and v.strip() for v in raw.values() if isinstance(v, str)):
                continue
            activity_type_raw = clean_yuh_text(raw.get("ACTIVITY TYPE"))
            try:
                activity_type = YuhActivityType(activity_type_raw)
            except ValueError as exc:
                raise NotImplementedError(
                    f"{source_name} row {row_num}: unknown Yuh ACTIVITY TYPE {activity_type_raw!r}."
                ) from exc

            fees = _parse_decimal(
                raw.get("FEES/COMMISSION"), "FEES/COMMISSION", source_name, row_num
            )
            rows.append(
                YuhRow(
                    date=_parse_date(raw.get("DATE"), source_name, row_num),
                    activity_type=activity_type,
                    activity_name=clean_yuh_text(raw.get("ACTIVITY NAME")),
                    debit=_parse_decimal(raw.get("DEBIT"), "DEBIT", source_name, row_num),
                    debit_currency=clean_yuh_text(raw.get("DEBIT CURRENCY")).upper(),
                    credit=_parse_decimal(raw.get("CREDIT"), "CREDIT", source_name, row_num),
                    credit_currency=clean_yuh_text(raw.get("CREDIT CURRENCY")).upper(),
                    fees_commission=fees if fees is not None else Decimal("0"),
                    buy_sell=clean_yuh_text(raw.get("BUY/SELL")).upper(),
                    quantity=_parse_decimal(raw.get("QUANTITY"), "QUANTITY", source_name, row_num),
                    asset=clean_yuh_text(raw.get("ASSET")),
                    price_per_unit=_parse_decimal(
                        raw.get("PRICE PER UNIT"), "PRICE PER UNIT", source_name, row_num
                    ),
                    source_file=source_name,
                    row_num=row_num,
                )
            )
    return rows


def load_yuh_activity_files(paths: Sequence[str]) -> List[YuhRow]:
    """Load multiple Yuh activity CSV files, deduplicating identical files and sorting chronologically."""
    seen_hashes: Set[str] = set()
    tagged_rows: List[Tuple[date, date, str, int, YuhRow]] = []

    for path in paths:
        with open(path, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)

        file_rows = load_yuh_activity_csv(path)
        if not file_rows:
            continue
        first_date = min(r.date for r in file_rows)
        basename = os.path.basename(path)
        for row in file_rows:
            tagged_rows.append((row.date, first_date, basename, row.row_num, row))

    tagged_rows.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    return [item[4] for item in tagged_rows]
