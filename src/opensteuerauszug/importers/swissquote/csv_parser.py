"""Swissquote CSV parser: layout, rows, transaction labels and order.

Swissquote's German transaction export is a cp1252 file with ``;`` as the
delimiter, CRLF line ends and the rows newest-first. Its columns are ``COLUMNS``;
the two ``OPTIONAL_COLUMNS`` are missing in some exports. With them, ``Nettobetrag``
in ``Währung Nettobetrag`` is the title's own amount (trades and payments), and
``Nettobetrag in der Währung des Kontos`` in ``Währung`` is the cash amount behind
``Saldo``. Without them, the two are the same.

Any other header, an unknown label, a date other than ``DD-MM-YYYY HH:MM:SS``
or a number other than ``-1234.56`` is an error naming the file and line. An
amount of ``-`` means "no amount" (bookings that move no cash, e.g. a merger's
share leg); only such a row may leave ``Saldo`` empty.
"""

from __future__ import annotations

import csv
import datetime as _dt
import logging
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum, auto
from itertools import pairwise
from pathlib import Path

logger = logging.getLogger(__name__)

ENCODING = "cp1252"
DELIMITER = ";"
DATE_FORMAT = "%d-%m-%Y %H:%M:%S"

COLUMNS: tuple[str, ...] = (
    "Datum",
    "Auftrag #",
    "Transaktionen",
    "Symbol",
    "Name",
    "ISIN",
    "Anzahl",
    "Stückpreis",
    "Kosten",
    "Aufgelaufene Zinsen",
    "Nettobetrag",
    "Währung Nettobetrag",
    "Nettobetrag in der Währung des Kontos",
    "Saldo",
    "Währung",
)
# Present only together: the amount's own currency and the amount in the account
# currency. Without them, "Nettobetrag" is in the account currency.
OPTIONAL_COLUMNS = ("Währung Nettobetrag", "Nettobetrag in der Währung des Kontos")
_REQUIRED_COLUMNS = tuple(c for c in COLUMNS if c not in OPTIONAL_COLUMNS)


class SwissquoteKind(Enum):
    """What a booking does; one kind per behaviour of the importer."""

    BUY = auto()
    SELL = auto()
    REDEMPTION = auto()
    MERGER = auto()
    STOCK_DIVIDEND = auto()
    DIVIDEND = auto()
    CAPITAL_GAIN = auto()
    SECURITIES_LENDING = auto()
    WITHHOLDING = auto()
    INTEREST = auto()
    CUSTODY_FEE = auto()
    TAX_STATEMENT_FEE = auto()
    CASH = auto()
    OPTION_OPEN = auto()
    OPTION_CLOSE = auto()
    UNSUPPORTED = auto()


# Every label seen in an export. Any other label stops the import.
LABEL_KINDS: dict[str, SwissquoteKind] = {
    "Kauf": SwissquoteKind.BUY,
    "Verkauf": SwissquoteKind.SELL,
    "Rückzahlung": SwissquoteKind.REDEMPTION,
    # The title leg hands in shares; a separate leg without a title pays cash.
    "Fusion": SwissquoteKind.MERGER,
    "Stockdividende": SwissquoteKind.STOCK_DIVIDEND,
    "Dividende": SwissquoteKind.DIVIDEND,
    "Capital Gain": SwissquoteKind.CAPITAL_GAIN,
    "Wertpapierleihe": SwissquoteKind.SECURITIES_LENDING,
    "Verrechnungssteuer": SwissquoteKind.WITHHOLDING,
    "Quellensteuer": SwissquoteKind.WITHHOLDING,
    "Zinsen auf Einlagen": SwissquoteKind.INTEREST,
    "Zinsen auf Belastungen": SwissquoteKind.INTEREST,
    "Depotgebühren": SwissquoteKind.CUSTODY_FEE,
    "Spesen Steuerauszug": SwissquoteKind.TAX_STATEMENT_FEE,
    # Only part of the cash balance.
    "Berichtigung Börsengeb.": SwissquoteKind.CASH,
    "Forex-Belastung": SwissquoteKind.CASH,
    "Forex-Gutschrift": SwissquoteKind.CASH,
    "Fx-Gutschrift Comp.": SwissquoteKind.CASH,
    "Fx-Belastung Comp.": SwissquoteKind.CASH,
    "Auszahlung": SwissquoteKind.CASH,
    "Einzahlung": SwissquoteKind.CASH,
    "Twint": SwissquoteKind.CASH,
    "Zahlung": SwissquoteKind.CASH,
    # Options: tracked so the history checks hold, never put on the statement.
    "Buy-to-Open": SwissquoteKind.OPTION_OPEN,
    "Sell-to-Open": SwissquoteKind.OPTION_OPEN,
    "Ausübung": SwissquoteKind.OPTION_CLOSE,
    "Expiration": SwissquoteKind.OPTION_CLOSE,
    # Change holdings in ways the importer does not handle yet.
    "Interne Titelumbuchung": SwissquoteKind.UNSUPPORTED,
    "Reverse Split": SwissquoteKind.UNSUPPORTED,
    "Ausgabe von Anrechten": SwissquoteKind.UNSUPPORTED,
    "Vorrechtszeichungsangebot": SwissquoteKind.UNSUPPORTED,
    "Crypto Deposit": SwissquoteKind.UNSUPPORTED,
}

# Bookings that change a title's quantity. A stock dividend must deliver units
# without cash; one with cash is refused.
TRADE_KINDS = {
    SwissquoteKind.BUY,
    SwissquoteKind.SELL,
    SwissquoteKind.REDEMPTION,
    SwissquoteKind.MERGER,
    SwissquoteKind.STOCK_DIVIDEND,
}
OPTION_KINDS = {
    SwissquoteKind.OPTION_OPEN,
    SwissquoteKind.OPTION_CLOSE,
}
INCOME_KINDS = {
    SwissquoteKind.DIVIDEND,
    SwissquoteKind.CAPITAL_GAIN,
    SwissquoteKind.SECURITIES_LENDING,
}
EXPENSE_KINDS = {
    SwissquoteKind.CUSTODY_FEE,
    SwissquoteKind.TAX_STATEMENT_FEE,
}
SECURITY_KINDS = TRADE_KINDS | INCOME_KINDS | {SwissquoteKind.WITHHOLDING}

_NUMBER_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


class SwissquoteFormatError(ValueError):
    """The export does not have the format the importer expects."""


@dataclass(frozen=True)
class SwissquoteRow:
    """One row of a Swissquote export, parsed.

    ``net_amount`` / ``net_currency`` are the title's own amount; ``account_amount``
    / ``currency`` are the cash amount behind ``balance`` (``Saldo``).
    """

    source: str
    line: int
    timestamp: datetime
    label: str
    kind: SwissquoteKind
    order_nr: str
    symbol: str
    name: str
    isin: str
    quantity: Decimal
    unit_price: Decimal
    costs: Decimal
    accrued_interest: Decimal
    net_amount: Decimal
    net_currency: str
    account_amount: Decimal
    currency: str
    # None when the row moves no cash and Swissquote leaves Saldo empty.
    balance: Decimal | None

    @property
    def date(self) -> _dt.date:
        return self.timestamp.date()

    @property
    def where(self) -> str:
        return f"{self.source}, line {self.line}"


def _number(cells: dict[str, str], column: str, where: str) -> Decimal:
    """The column's number; empty or ``-`` (no amount) is 0."""
    text = cells[column].strip()
    if not text or text == "-":
        return Decimal("0")
    if not _NUMBER_RE.match(text):
        raise SwissquoteFormatError(
            f"{where}: column {column!r} has {text!r}, expected a number like -1234.56"
        )
    return Decimal(text)


def _timestamp(cells: dict[str, str], where: str) -> datetime:
    text = cells["Datum"].strip()
    try:
        return datetime.strptime(text, DATE_FORMAT)
    except ValueError:
        raise SwissquoteFormatError(
            f"{where}: column 'Datum' has {text!r}, expected DD-MM-YYYY HH:MM:SS"
        ) from None


def _check_header(header: Sequence[str], source: str) -> tuple[str, ...]:
    cells = tuple(cell.strip() for cell in header)
    if cells in (COLUMNS, _REQUIRED_COLUMNS):
        return cells
    raise SwissquoteFormatError(
        f"{source}, line 1: unknown header {DELIMITER.join(cells)!r}. Expected the German "
        f"Swissquote transaction export with the columns {DELIMITER.join(COLUMNS)} "
        f"(the columns {' and '.join(OPTIONAL_COLUMNS)} may both be missing)."
    )


def _kind(cells: dict[str, str], where: str) -> SwissquoteKind:
    label = cells["Transaktionen"].strip()
    kind = LABEL_KINDS.get(label)
    if kind is None:
        raise SwissquoteFormatError(
            f"{where}: unknown transaction label {label!r}. Add it to LABEL_KINDS "
            "in importers/swissquote/csv_parser.py (with a test) or report it."
        )
    return kind


def _currency(cells: dict[str, str], where: str) -> str:
    currency = cells["Währung"].strip()
    if not currency:
        raise SwissquoteFormatError(f"{where}: column 'Währung' is empty")
    return currency


def _amounts(cells: dict[str, str], currency: str, where: str) -> tuple[Decimal, str, Decimal]:
    """The title's amount and currency, and the cash amount in the account currency."""
    net_amount = _number(cells, "Nettobetrag", where)
    if "Nettobetrag in der Währung des Kontos" not in cells:
        return net_amount, currency, net_amount

    net_currency = cells["Währung Nettobetrag"].strip() or currency
    if cells["Nettobetrag in der Währung des Kontos"].strip():
        account_amount = _number(cells, "Nettobetrag in der Währung des Kontos", where)
        return net_amount, net_currency, account_amount
    if net_currency == currency:
        return net_amount, net_currency, net_amount
    raise SwissquoteFormatError(
        f"{where}: column 'Nettobetrag in der Währung des Kontos' is empty although "
        f"'Währung Nettobetrag' ({net_currency}) differs from 'Währung' ({currency})"
    )


def _balance(
    cells: dict[str, str], account_amount: Decimal, currency: str, where: str
) -> Decimal | None:
    """The Saldo; None only on a row that moves no cash, where Swissquote may omit it."""
    if cells["Saldo"].strip():
        return _number(cells, "Saldo", where)
    if account_amount == 0:
        return None
    raise SwissquoteFormatError(
        f"{where}: column 'Saldo' is empty although the row moves {account_amount} {currency}"
    )


def _parse_row(cells: dict[str, str], source: str, line: int) -> SwissquoteRow:
    where = f"{source}, line {line}"
    kind = _kind(cells, where)
    currency = _currency(cells, where)
    net_amount, net_currency, account_amount = _amounts(cells, currency, where)
    return SwissquoteRow(
        source=source,
        line=line,
        timestamp=_timestamp(cells, where),
        label=cells["Transaktionen"].strip(),
        kind=kind,
        order_nr=cells["Auftrag #"].strip(),
        symbol=cells["Symbol"].strip(),
        name=cells["Name"].strip(),
        isin=cells["ISIN"].strip(),
        quantity=_number(cells, "Anzahl", where),
        unit_price=_number(cells, "Stückpreis", where),
        costs=_number(cells, "Kosten", where),
        accrued_interest=_number(cells, "Aufgelaufene Zinsen", where),
        net_amount=net_amount,
        net_currency=net_currency,
        account_amount=account_amount,
        currency=currency,
        balance=_balance(cells, account_amount, currency, where),
    )


def load_csv(path: str | os.PathLike[str]) -> list[SwissquoteRow]:
    """Parse one export file and return its rows oldest-first.

    The file lists rows newest-first. The order is reversed rather than sorted,
    so rows booked in the same second keep their true order.
    """
    filepath = Path(path)
    source = filepath.name
    with filepath.open(encoding=ENCODING, newline="") as handle:
        reader = csv.reader(handle, delimiter=DELIMITER)
        try:
            header = next(reader)
        except StopIteration:
            raise SwissquoteFormatError(f"{source}: the file is empty") from None
        columns = _check_header(header, source)
        rows: list[SwissquoteRow] = []
        for line, cells in enumerate(reader, start=2):
            if not any(cell.strip() for cell in cells):
                continue
            if len(cells) != len(columns):
                raise SwissquoteFormatError(
                    f"{source}, line {line}: {len(cells)} columns, expected {len(columns)}"
                )
            rows.append(_parse_row(dict(zip(columns, cells, strict=True)), source, line))
    rows.reverse()
    logger.info("Read %d rows from %s", len(rows), filepath)
    return rows


def load_path(path: str | os.PathLike[str]) -> list[SwissquoteRow]:
    """Parse one export file, or every ``*.csv`` in a directory, oldest-first.

    Files in a directory are combined in date order. Two files whose rows
    overlap in time are an error naming both, because the combined history
    would count those rows twice.
    """
    target = Path(path)
    if target.is_file():
        return load_csv(target)
    if not target.is_dir():
        raise FileNotFoundError(f"Swissquote input not found: {target}")

    files = sorted(
        p
        for p in target.iterdir()
        if p.is_file() and p.suffix.lower() == ".csv" and not p.name.startswith(".")
    )
    if not files:
        raise FileNotFoundError(f"No .csv files in Swissquote input directory {target}")

    per_file: list[tuple[Path, list[SwissquoteRow]]] = []
    for file in files:
        rows = load_csv(file)
        if not rows:
            logger.warning("%s has no transaction rows; ignoring it.", file.name)
            continue
        per_file.append((file, rows))
    per_file.sort(key=lambda item: (item[1][0].timestamp, item[1][-1].timestamp))

    for (before, before_rows), (after, after_rows) in pairwise(per_file):
        if after_rows[0].timestamp <= before_rows[-1].timestamp:
            raise SwissquoteFormatError(
                f"{before.name} ({before_rows[0].date} to {before_rows[-1].date}) and "
                f"{after.name} ({after_rows[0].date} to {after_rows[-1].date}) overlap. "
                "Export each period once, e.g. one file per calendar year."
            )
    return [row for _, rows in per_file for row in rows]
