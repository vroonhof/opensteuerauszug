"""Hard checks on a Swissquote history before any statement is built.

They make an incomplete, reordered or unsupported export fail instead of
producing wrong figures:

1. per currency, each row's ``Saldo`` equals the previous ``Saldo`` plus the
   row's account amount, exactly (rows that move no cash and leave ``Saldo``
   empty are skipped);
2. the first row of each currency starts from zero, so the export reaches back
   to account opening;
3. no title's (or option's) quantity ever goes below zero;
4. only the shapes of mergers, stock dividends and options seen in real exports
   are accepted, and no option may be open during the tax period.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from .csv_parser import OPTION_KINDS, SwissquoteKind, SwissquoteRow

EXPORT_ADVICE = (
    "Export the transactions from account opening up to at least 10 January of the "
    "year after the tax period (a directory with one file per year is fine)."
)
REPORT_ADVICE = "Please report it, with the row's amounts and names made anonymous."


class SwissquoteHistoryError(ValueError):
    """The export's history is incomplete or out of order."""


class SwissquoteUnsupportedError(NotImplementedError):
    """The export contains a booking the importer cannot turn into a statement."""


def title_key(row: SwissquoteRow) -> str:
    """Identify a title across rows: its ISIN, else its symbol."""
    return row.isin or row.symbol


def quantity_change(row: SwissquoteRow) -> Decimal:
    """Signed change of the title's (or option's) quantity caused by *row*.

    Swissquote's sign in ``Anzahl`` is not reliable across labels (a written put
    is +1 when opened and -1 when it expires; an exercised call is +2 on both
    legs), so the direction comes from the label. Only a merger leg keeps the
    sign Swissquote writes (-n for the shares handed in).
    """
    quantity = abs(row.quantity)
    if row.kind in (SwissquoteKind.BUY, SwissquoteKind.STOCK_DIVIDEND, SwissquoteKind.OPTION_OPEN):
        return quantity
    if row.kind in (SwissquoteKind.SELL, SwissquoteKind.REDEMPTION, SwissquoteKind.OPTION_CLOSE):
        return -quantity
    if row.kind == SwissquoteKind.MERGER and title_key(row):
        return row.quantity
    return Decimal("0")


def _moves_cash(row: SwissquoteRow) -> bool:
    return row.account_amount != 0 or row.net_amount != 0


def check_supported(rows: Sequence[SwissquoteRow]) -> None:
    """Refuse bookings outside the shapes the importer was built and tested on."""
    for row in rows:
        what = f"{row.where}: {row.label!r} ({row.name or row.symbol or 'no title'})"
        if row.kind == SwissquoteKind.UNSUPPORTED:
            raise SwissquoteUnsupportedError(
                f"{what} changes holdings in a way the Swissquote importer does not support "
                f"yet. {REPORT_ADVICE}"
            )
        if (
            row.kind == SwissquoteKind.MERGER
            and title_key(row)
            and (row.quantity >= 0 or _moves_cash(row))
        ):
            raise SwissquoteUnsupportedError(
                f"{what}: only a merger leg that hands in shares (negative Anzahl, no "
                f"amount) is supported. {REPORT_ADVICE}"
            )
        if row.kind == SwissquoteKind.MERGER and not title_key(row) and not _moves_cash(row):
            raise SwissquoteUnsupportedError(
                f"{what}: a merger leg without a title must be a cash payment. {REPORT_ADVICE}"
            )
        if row.kind == SwissquoteKind.STOCK_DIVIDEND and _moves_cash(row):
            raise SwissquoteUnsupportedError(
                f"{what}: only a stock dividend that delivers units without cash is supported. "
                f"{REPORT_ADVICE}"
            )
        if row.kind in OPTION_KINDS | {SwissquoteKind.STOCK_DIVIDEND} and not title_key(row):
            raise SwissquoteUnsupportedError(f"{what} has no ISIN or symbol. {REPORT_ADVICE}")


def check_saldo_chain(rows: Sequence[SwissquoteRow]) -> None:
    previous: dict[str, SwissquoteRow] = {}
    for row in rows:
        if row.balance is None:
            continue
        before = previous.get(row.currency)
        if before is None:
            opening = row.balance - row.account_amount
            if opening != 0:
                raise SwissquoteHistoryError(
                    f"{row.where}: the first {row.currency} row starts from a balance of "
                    f"{opening} {row.currency}, not 0, so the export does not start at account "
                    f"opening. {EXPORT_ADVICE}"
                )
        else:
            assert before.balance is not None
            expected = before.balance + row.account_amount
            if row.balance != expected:
                raise SwissquoteHistoryError(
                    f"{row.where}: {row.currency} Saldo {row.balance} does not follow from the "
                    f"previous row ({before.where}, Saldo {before.balance}) plus "
                    f"{row.account_amount}; expected {expected}. Rows are missing or out of "
                    f"order between these two lines. {EXPORT_ADVICE}"
                )
        previous[row.currency] = row


def check_quantities(rows: Sequence[SwissquoteRow]) -> None:
    held: dict[str, Decimal] = {}
    for row in rows:
        change = quantity_change(row)
        if change == 0:
            continue
        key = title_key(row)
        quantity = held.get(key, Decimal("0")) + change
        if quantity < 0:
            raise SwissquoteHistoryError(
                f"{row.where}: {row.label} of {abs(row.quantity)} {row.name or key} ({key}) "
                f"brings the quantity to {quantity}, below zero. Earlier buys of this title "
                f"are missing. {EXPORT_ADVICE}"
            )
        held[key] = quantity


def check_no_open_options(
    rows: Sequence[SwissquoteRow], period_from: date, period_to: date
) -> None:
    """Options are left off the statement, so none may be open in the period."""
    open_at_start: dict[str, Decimal] = {}
    for row in rows:
        if row.kind not in OPTION_KINDS:
            continue
        key = title_key(row)
        if row.date < period_from:
            open_at_start[key] = open_at_start.get(key, Decimal("0")) + quantity_change(row)
        elif row.date <= period_to:
            raise SwissquoteUnsupportedError(
                f"{row.where}: option {row.symbol or key} is traded in the tax period. Options "
                f"open during the tax period are not supported yet. {REPORT_ADVICE}"
            )
    for key, quantity in open_at_start.items():
        if quantity != 0:
            raise SwissquoteUnsupportedError(
                f"Option {key} is still open at {period_from}. Options open during the tax "
                f"period are not supported yet. {REPORT_ADVICE}"
            )


def check_history(rows: Sequence[SwissquoteRow], period_from: date, period_to: date) -> None:
    """Run every check; the first failure raises."""
    check_supported(rows)
    check_saldo_chain(rows)
    check_quantities(rows)
    check_no_open_options(rows, period_from, period_to)
