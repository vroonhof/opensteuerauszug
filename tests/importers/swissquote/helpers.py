"""Builders for made-up Swissquote export files used by the tests."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from opensteuerauszug.importers.swissquote.csv_parser import COLUMNS, OPTIONAL_COLUMNS


@dataclass
class Row:
    """One made-up export row; amounts are strings as Swissquote writes them."""

    date: str
    label: str
    net: str = ""
    balance: str = "0.00"
    currency: str = "CHF"
    symbol: str = ""
    name: str = ""
    isin: str = ""
    quantity: str = ""
    price: str = ""
    costs: str = ""
    accrued: str = ""
    order: str = ""
    # Only written with the optional columns
    net_currency: str = ""
    account_amount: str = ""

    def cells(self, optional_columns: bool) -> list[str]:
        values = {
            "Datum": self.date,
            "Auftrag #": self.order,
            "Transaktionen": self.label,
            "Symbol": self.symbol,
            "Name": self.name,
            "ISIN": self.isin,
            "Anzahl": self.quantity,
            "Stückpreis": self.price,
            "Kosten": self.costs,
            "Aufgelaufene Zinsen": self.accrued,
            "Nettobetrag": self.net,
            "Währung Nettobetrag": self.net_currency or self.currency,
            "Nettobetrag in der Währung des Kontos": self.account_amount or self.net,
            "Saldo": self.balance,
            "Währung": self.currency,
        }
        return [values[column] for column in header(optional_columns)]


def header(optional_columns: bool = False) -> list[str]:
    return [c for c in COLUMNS if optional_columns or c not in OPTIONAL_COLUMNS]


def export_text(rows_oldest_first: Sequence[Row], optional_columns: bool = False) -> str:
    """Render rows as Swissquote does: header first, then rows newest-first, CRLF."""
    lines = [";".join(header(optional_columns))]
    for row in reversed(list(rows_oldest_first)):
        lines.append(";".join(row.cells(optional_columns)))
    return "\r\n".join(lines) + "\r\n"


def write_export(
    path: Path, rows_oldest_first: Iterable[Row], optional_columns: bool = False
) -> Path:
    path.write_bytes(export_text(list(rows_oldest_first), optional_columns).encode("cp1252"))
    return path
