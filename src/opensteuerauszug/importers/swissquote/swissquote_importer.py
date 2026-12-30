"""Swissquote importer: German transaction export -> eCH-0196 TaxStatement.

The importer reads the whole account history (see ``csv_parser``), checks it
(see ``safety``) and builds the statement for one period:

* one depot (number = ``account_number`` from the config, else ``SQ``) with, per
  title, an opening stock at ``periodFrom``, the trades inside the period and a
  closing stock at ``periodTo + 1``; quantities come from the whole history;
* per title, a gross ``SecurityPayment`` for each income row inside the period
  (``Nettobetrag + Kosten``), plus a withholding payment for ``Kosten``;
* crypto (fake ``EX0X`` ISIN) as ``CURRNOTE`` titles keyed by their ticker, which
  the Kursliste calculator looks up among the Kursliste's tokens;
* one bank account per currency, closing balance = ``Saldo`` of the last row on
  or before ``periodTo``, with interest as ``BankAccountPayment``s. Interest
  credited 1-10 January counts for 31 December of the year before (balance and
  payment) and not for its own year.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from opensteuerauszug.config.models import SwissquoteAccountSettings
from opensteuerauszug.importers.common import (
    CashAccountEntry,
    PositionHints,
    SecurityNameRegistry,
    SecurityPositionData,
    augment_list_of_bank_accounts,
    augment_list_of_securities,
    build_client,
    build_security_payment,
    parse_swiss_canton,
    resolve_first_last_name,
)
from opensteuerauszug.model.ech0196 import (
    BankAccountPayment,
    DepotNumber,
    Expense,
    ExpenseType,
    Institution,
    ISINType,
    ListOfExpenses,
    SecurityCategory,
    SecurityPayment,
    SecurityStock,
    TaxStatement,
)
from opensteuerauszug.model.position import SecurityPosition

from .csv_parser import (
    EXPENSE_KINDS,
    INCOME_KINDS,
    SECURITY_KINDS,
    TRADE_KINDS,
    SwissquoteFormatError,
    SwissquoteKind,
    SwissquoteRow,
    load_path,
)
from .safety import (
    SwissquoteUnsupportedError,
    check_history,
    quantity_change,
    title_key,
)

logger = logging.getLogger(__name__)

INSTITUTION_NAME = "Swissquote Bank AG"
DEFAULT_ACCOUNT_ID = "SQ"
_FUND_MARKERS = ("ETF", "UCITS", "FUND", "FONDS")
# Swissquote books crypto with a made-up ISIN starting with this prefix.
_CRYPTO_ISIN_PREFIX = "EX0X"
# Interest credited up to this day of January counts for 31 December before.
_YEAR_END_INTEREST_LAST_DAY = 10
_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
# eCH-0196 expenseType: 22 = Depotgebühren, 10 = fee for the tax statement.
_EXPENSE_TYPE: dict[SwissquoteKind, ExpenseType] = {
    SwissquoteKind.CUSTODY_FEE: "22",
    SwissquoteKind.TAX_STATEMENT_FEE: "10",
}


@dataclass
class _Title:
    """Everything the history says about one title."""

    key: str
    isin: str | None
    symbol: str
    name: str
    currency: str
    is_crypto: bool = False
    opening: Decimal = Decimal("0")
    closing: Decimal = Decimal("0")
    mutations: list[SecurityStock] = field(default_factory=list)
    payments: list[SecurityPayment] = field(default_factory=list)

    @property
    def country(self) -> str:
        if self.is_crypto:
            # As the Kursliste lists tokens.
            return "XV"
        return _country_from_isin(self.isin)

    @property
    def category(self) -> SecurityCategory:
        if self.is_crypto:
            return "CURRNOTE"
        return _infer_category(self.name)


def _infer_category(name: str) -> SecurityCategory:
    upper = name.upper()
    if any(marker in upper for marker in _FUND_MARKERS):
        return "FUND"
    return "SHARE"


def _country_from_isin(isin: str | None) -> str:
    return isin[:2].upper() if isin else "CH"


class SwissquoteImporter:
    """Import Swissquote German transaction exports for a given tax period.

    ``import_path`` takes one export file or a directory of exports (e.g. one
    file per year), combined in date order.
    """

    def __init__(
        self,
        period_from: date,
        period_to: date,
        account_settings_list: list[SwissquoteAccountSettings] | None = None,
    ) -> None:
        if period_from is None or period_to is None:
            raise ValueError(
                "The Swissquote importer needs a period: --period-from and --period-to, "
                "or --tax-year."
            )
        self.period_from = period_from
        self.period_to = period_to
        self.account_settings_list = account_settings_list or []
        self._account_id = (
            self.account_settings_list[0].account_number
            if self.account_settings_list
            else DEFAULT_ACCOUNT_ID
        )

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    def import_path(self, path: str) -> TaxStatement:
        """Parse the export file or directory at *path* and return a TaxStatement."""
        rows = load_path(path)
        logger.info("Loaded %d Swissquote rows from %s", len(rows), path)
        check_history(rows, self.period_from, self.period_to)
        return self.build_statement(rows)

    def build_statement(self, rows: list[SwissquoteRow]) -> TaxStatement:
        """Build the statement from checked rows (oldest-first)."""
        statement = TaxStatement(
            minorVersion=1,
            periodFrom=self.period_from,
            periodTo=self.period_to,
            taxPeriod=self.period_from.year,
            listOfSecurities=None,
            listOfBankAccounts=None,
        )
        statement.institution = Institution(name=INSTITUTION_NAME)
        self._add_client(statement)
        self._add_securities(statement, rows)
        self._add_bank_accounts(statement, rows)
        self._add_expenses(statement, rows)
        return statement

    def _add_client(self, statement: TaxStatement) -> None:
        if not self.account_settings_list:
            return
        settings = self.account_settings_list[0]
        first_name, last_name = resolve_first_last_name(full_name=settings.full_name)
        canton = parse_swiss_canton(settings.canton)
        if canton:
            statement.canton = canton
        client = build_client(
            client_number=settings.account_number, first_name=first_name, last_name=last_name
        )
        if client is not None:
            statement.client = [client]

    # ------------------------------------------------------------------
    # Securities
    # ------------------------------------------------------------------

    def _new_title(self, row: SwissquoteRow) -> _Title:
        if row.isin.upper().startswith(_CRYPTO_ISIN_PREFIX):
            ticker = row.symbol or row.isin
            return _Title(
                key=title_key(row),
                isin=None,
                symbol=ticker,
                name=row.name or ticker,
                currency=row.net_currency,
                is_crypto=True,
            )
        key = title_key(row)
        if row.isin and not _ISIN_RE.match(row.isin):
            raise SwissquoteFormatError(f"{row.where}: {row.isin!r} is not a valid ISIN")
        return _Title(
            key=key,
            isin=row.isin or None,
            symbol=row.isin or row.symbol,
            name=row.name or row.symbol or key,
            currency=row.net_currency,
        )

    def _collect_titles(self, rows: list[SwissquoteRow]) -> dict[str, _Title]:
        titles: dict[str, _Title] = {}
        for row in rows:
            if row.kind not in SECURITY_KINDS:
                continue
            key = title_key(row)
            if not key and row.kind == SwissquoteKind.MERGER:
                continue  # the merger's cash leg: cash only
            if not key:
                logger.warning(
                    "%s: %s without ISIN or symbol is not on the statement; enter it by hand.",
                    row.where,
                    row.label,
                )
                continue
            title = titles.get(key)
            if title is None:
                title = self._new_title(row)
                titles[key] = title
            if row.name:
                title.name = row.name

            if row.kind in TRADE_KINDS:
                self._add_trade(title, row)
            elif self.period_from <= row.date <= self.period_to:
                title.payments.extend(self._payments(title, row))
        return titles

    def _add_trade(self, title: _Title, row: SwissquoteRow) -> None:
        if row.date <= self.period_to:
            title.currency = row.net_currency
        change = quantity_change(row)
        if row.date < self.period_from:
            title.opening += change
        if row.date <= self.period_to:
            title.closing += change
        if self.period_from <= row.date <= self.period_to:
            title.mutations.append(
                SecurityStock(
                    referenceDate=row.date,
                    mutation=True,
                    quantity=change,
                    unitPrice=(
                        row.unit_price
                        if row.kind in (SwissquoteKind.BUY, SwissquoteKind.SELL)
                        else None
                    ),
                    balanceCurrency=row.net_currency,
                    quotationType="PIECE",
                    orderId=row.order_nr or None,
                    name=row.label,
                )
            )

    def _payments(self, title: _Title, row: SwissquoteRow) -> list[SecurityPayment]:
        """Income row -> gross payment (+ withholding); withholding row -> withholding."""
        if row.kind == SwissquoteKind.WITHHOLDING:
            return [self._withholding(title, row, row.net_amount)]
        gross = row.net_amount + row.costs
        payments = [
            build_security_payment(
                payment_date=row.date,
                description=title.name,
                currency=row.net_currency,
                amount=gross,
                broker_label=row.label,
                is_securities_lending=row.kind == SwissquoteKind.SECURITIES_LENDING,
            )
        ]
        if row.costs > 0:
            payments.append(self._withholding(title, row, -row.costs))
        return payments

    @staticmethod
    def _withholding(title: _Title, row: SwissquoteRow, amount: Decimal) -> SecurityPayment:
        """Withholding of *amount* (negative = retained).

        Only CHF retained on a Swiss title is Verrechnungssteuer (a claim); any other
        retention is reported as non-recoverable, to be split by the calculators.
        """
        payment = build_security_payment(
            payment_date=row.date,
            description=title.name,
            currency=row.net_currency,
            amount=amount,
            broker_label=(f"{row.label} (Kosten)" if row.kind in INCOME_KINDS else row.label),
            is_withholding=True,
        )
        if payment.withHoldingTaxClaim is not None and title.country != "CH":
            payment.nonRecoverableTaxAmountOriginal = payment.withHoldingTaxClaim
            payment.withHoldingTaxClaim = None
        return payment

    def _add_securities(self, statement: TaxStatement, rows: list[SwissquoteRow]) -> None:
        titles = self._collect_titles(rows)
        end_plus_one = self.period_to + timedelta(days=1)

        name_registry = SecurityNameRegistry()
        positions: dict[SecurityPosition, SecurityPositionData] = defaultdict(
            lambda: SecurityPositionData({"stocks": [], "payments": []})
        )
        hints: dict[SecurityPosition, PositionHints] = {}

        for title in titles.values():
            if (
                title.opening == 0
                and title.closing == 0
                and not title.mutations
                and not title.payments
            ):
                logger.debug("Leaving out %s: nothing held or traded in the period", title.key)
                continue
            sec_pos = SecurityPosition(
                depot=self._account_id,
                isin=ISINType(title.isin) if title.isin else None,
                symbol=title.symbol.replace(" ", "_"),
                description=title.name,
            )
            name_registry.update(sec_pos, title.name, 8)
            hints[sec_pos] = PositionHints(
                security_category=title.category,
                country=title.country,
            )
            positions[sec_pos]["payments"].extend(title.payments)
            stocks = positions[sec_pos]["stocks"]
            stocks.append(
                SecurityStock(
                    referenceDate=self.period_from,
                    mutation=False,
                    quantity=title.opening,
                    balanceCurrency=title.currency,
                    quotationType="PIECE",
                )
            )
            stocks.extend(title.mutations)
            stocks.append(
                SecurityStock(
                    referenceDate=end_plus_one,
                    mutation=False,
                    quantity=title.closing,
                    balanceCurrency=title.currency,
                    quotationType="PIECE",
                )
            )

        augment_list_of_securities(
            statement,
            positions,
            name_registry=name_registry,
            hints_for=lambda sec_pos: hints[sec_pos],
            strict_consistency=True,
        )

    # ------------------------------------------------------------------
    # Cash
    # ------------------------------------------------------------------

    @staticmethod
    def _booking_date(row: SwissquoteRow) -> date:
        """Date a row counts on: interest of 1-10 January counts on 31 December before.

        Swissquote credits year-end interest in the first days of January with a
        value date of 31 December, and its statements report it for the old year.
        """
        if (
            row.kind == SwissquoteKind.INTEREST
            and row.date.month == 1
            and row.date.day <= _YEAR_END_INTEREST_LAST_DAY
        ):
            return date(row.date.year - 1, 12, 31)
        return row.date

    def _interest_payment(self, row: SwissquoteRow, booking_date: date) -> BankAccountPayment:
        """Gross interest; ``withHoldingTaxClaim`` reports what Swissquote retained.

        A claim of 0 tells the calculators that no Verrechnungssteuer was withheld
        (e.g. interest under the CHF 200 exemption). A claim above 0 is the retention
        in the payment's currency; the calculators restate it as 35% in CHF.
        """
        return BankAccountPayment(
            paymentDate=booking_date,
            name=row.label,
            amountCurrency=row.currency,
            amount=row.account_amount + row.costs,
            withHoldingTaxClaim=row.costs if row.costs > 0 else Decimal("0"),
        )

    def _add_bank_accounts(self, statement: TaxStatement, rows: list[SwissquoteRow]) -> None:
        closing: dict[str, Decimal] = {}
        active: dict[str, bool] = defaultdict(bool)
        payments: dict[str, list[BankAccountPayment]] = defaultdict(list)
        for row in rows:
            if row.date <= self.period_to:
                # The history starts at zero (checked), so the sum is the Saldo at
                # periodTo even when a later-dated row comes earlier in the file.
                closing[row.currency] = closing.get(row.currency, Decimal("0")) + row.account_amount
                if row.date >= self.period_from:
                    active[row.currency] = True
            if row.kind != SwissquoteKind.INTEREST:
                continue
            booking_date = self._booking_date(row)
            if not self.period_from <= booking_date <= self.period_to:
                continue
            if row.date > self.period_to:
                # Credited after the period for the period: part of its closing balance.
                closing[row.currency] = closing.get(row.currency, Decimal("0")) + row.account_amount
            payments[row.currency].append(self._interest_payment(row, booking_date))
            active[row.currency] = True

        if not any(row.date > self.period_to for row in rows):
            logger.warning(
                "The Swissquote export has no row after %s, so interest credited in early "
                "January for the period cannot be seen. Export up to at least 10 January of "
                "the following year.",
                self.period_to,
            )

        entries = [
            CashAccountEntry(
                account_id=self._account_id,
                currency=currency,
                closing_balance=balance,
                payments=payments[currency],
                country="CH",
                name=f"{self._account_id} {currency}",
                number=f"{self._account_id}-{currency}",
            )
            for currency, balance in closing.items()
            if balance != 0 or active[currency]
        ]
        augment_list_of_bank_accounts(statement, entries)

    # ------------------------------------------------------------------
    # Expenses
    # ------------------------------------------------------------------

    def _add_expenses(self, statement: TaxStatement, rows: list[SwissquoteRow]) -> None:
        """Fees in the period -> listOfExpenses; deductibility is left to the canton."""
        expenses: list[Expense] = []
        for row in rows:
            if row.kind not in EXPENSE_KINDS:
                continue
            if not self.period_from <= row.date <= self.period_to:
                continue
            amount = -row.account_amount
            if amount <= 0:
                raise SwissquoteUnsupportedError(
                    f"{row.where}: {row.label} of {row.account_amount} {row.currency} is not a "
                    "charge (a refund or reversal). Fee refunds are not supported yet; please "
                    "report it."
                )
            if row.currency != "CHF":
                logger.warning(
                    "%s: %s of %s %s is not in CHF and is not listed as an expense; "
                    "enter it by hand.",
                    row.where,
                    row.label,
                    amount,
                    row.currency,
                )
                continue
            expenses.append(
                Expense(
                    referenceDate=row.date,
                    name=row.label,
                    depotNumber=DepotNumber(self._account_id),
                    amountCurrency=row.currency,
                    amount=amount,
                    expenses=amount,
                    expenseType=_EXPENSE_TYPE[row.kind],
                )
            )
        if expenses:
            statement.listOfExpenses = ListOfExpenses(
                expense=expenses,
                totalExpenses=sum((e.expenses or Decimal("0") for e in expenses), Decimal("0")),
            )
