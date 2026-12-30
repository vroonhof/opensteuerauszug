"""Yuh broker importer.

Converts one or more Yuh activity CSV exports into an eCH-0196 ``TaxStatement``.
"""

from __future__ import annotations

import logging
import os
import re
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from itertools import groupby
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from opensteuerauszug.config.models import YuhAccountSettings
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
from opensteuerauszug.model.critical_warning import CriticalWarning, CriticalWarningCategory
from opensteuerauszug.model.ech0196 import (
    BankAccountPayment,
    Institution,
    ISINType,
    SecurityCategory,
    SecurityStock,
    TaxStatement,
    ValorNumber,
)
from opensteuerauszug.model.position import SecurityPosition
from opensteuerauszug.render.translations import DEFAULT_LANGUAGE, Language, get_text

from .activity_csv_parser import (
    YuhActivityType,
    YuhRow,
    is_yuh_activity_csv,
    load_yuh_activity_files,
)
from .pdf_statement_parser import (
    YuhAccountStatement,
    YuhWithholdingStatement,
    parse_yuh_account_statement_pdf,
    parse_yuh_withholding_statement_pdf,
)

logger = logging.getLogger(__name__)

_IMPORTER_SOURCE = "YuhImporter"
_MAX_SECURITY_NAME_LEN = 60

_TRADE_NAME_RE = re.compile(r"^([\d,]+(?:\.\d+)?)x\s+(.+)$")
_CORP_ACTION_RE = re.compile(r"^(-?[\d,]+(?:\.\d+)?)\s+(.+?)\s+Securities Corporate Action$")
_DIVIDEND_NAME_RE = re.compile(r"^(.+?)\s+(Dividend|Capital Gain)$")
_ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_SYNTH_SYMBOL_RE = re.compile(r"[^A-Z0-9./_-]")

_FUND_KEYWORDS: Tuple[str, ...] = (
    "etf",
    "ucits",
    "sicav",
    "ishares",
    "xtrackers",
    "vanguard",
    "spdr",
    "invesco",
    "amundi",
    "swisscanto",
    "index",
)

_CURRENCY_NAME_MAP: Dict[str, str] = {
    "swiss francs": "CHF",
    "euro": "EUR",
    "euros": "EUR",
    "united states dollars": "USD",
    "british pounds": "GBP",
    "japanese yens": "JPY",
}

_CURRENCY_TO_COUNTRY: Dict[str, str] = {
    "CHF": "CH",
    "GBP": "GB",
    "JPY": "JP",
    "USD": "US",
    "EUR": "DE",
}


def _valid_isin(value: Optional[str]) -> Optional[ISINType]:
    if value and _ISIN_RE.match(value):
        return ISINType(value)
    return None


def _currency_from_activity_name(name: str) -> Optional[str]:
    lowered = name.lower()
    for word, code in _CURRENCY_NAME_MAP.items():
        if word in lowered:
            return code
    return None


def _infer_category(product_name: str) -> SecurityCategory:
    lowered = product_name.lower()
    if any(keyword in lowered for keyword in _FUND_KEYWORDS):
        return "FUND"
    return "SHARE"


def _round_cash_delta(currency: str, amount: Decimal) -> Decimal:
    if currency == "JPY":
        return amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return amount


def _normalize_autoexchange_legs(row: YuhRow) -> List[Tuple[str, Decimal]]:
    """Return signed ``(currency, delta)`` cash legs for a ``BANK_AUTO_ORDER_EXECUTED`` row.

    Yuh occasionally exports both ``DEBIT`` and ``CREDIT`` as positive numbers
    with swapped currencies (e.g. ``2023-03-16 Autoexchange Swiss francs``).
    """
    legs: List[Tuple[str, Decimal]] = []
    debit = row.debit
    credit = row.credit

    if (
        debit is not None
        and credit is not None
        and debit > 0
        and credit > 0
        and row.debit_currency
        and row.credit_currency
    ):
        src_currency = _currency_from_activity_name(row.activity_name)
        if src_currency == row.credit_currency:
            legs.append((row.credit_currency, _round_cash_delta(row.credit_currency, -credit)))
            legs.append((row.debit_currency, _round_cash_delta(row.debit_currency, debit)))
            return legs
        legs.append((row.debit_currency, _round_cash_delta(row.debit_currency, -debit)))
        legs.append((row.credit_currency, _round_cash_delta(row.credit_currency, credit)))
        return legs

    if debit is not None and row.debit_currency:
        legs.append((row.debit_currency, _round_cash_delta(row.debit_currency, debit)))
    if credit is not None and row.credit_currency:
        legs.append((row.credit_currency, _round_cash_delta(row.credit_currency, credit)))
    return legs


def _cash_legs_for_row(row: YuhRow) -> List[Tuple[str, Decimal]]:
    """Return signed ``(currency, delta)`` cash legs for one non-cancelled Yuh row."""
    if row.activity_type == YuhActivityType.INVEST_ORDER_CANCELLED:
        return []
    if row.activity_type == YuhActivityType.BANK_AUTO_ORDER_EXECUTED:
        return _normalize_autoexchange_legs(row)

    legs: List[Tuple[str, Decimal]] = []
    if row.debit is not None and row.debit_currency:
        legs.append((row.debit_currency, _round_cash_delta(row.debit_currency, row.debit)))
    if row.credit is not None and row.credit_currency:
        legs.append((row.credit_currency, _round_cash_delta(row.credit_currency, row.credit)))
    if row.activity_type == YuhActivityType.BANK_ORDER_EXECUTED and row.asset and row.quantity:
        legs.append((row.asset.upper(), _round_cash_delta(row.asset.upper(), -abs(row.quantity))))
    return legs


def _synthesize_symbol(product_name: str) -> str:
    candidate = _SYNTH_SYMBOL_RE.sub("_", product_name.upper()).strip("_")[:16]
    return candidate or "UNKNOWN"


class YuhImporter:
    """Import Yuh activity CSV export(s) for a given tax period."""

    def __init__(
        self,
        period_from: date,
        period_to: date,
        account_settings_list: List[YuhAccountSettings],
        identifier_map: Optional[Mapping[str, Mapping[str, Any]]] = None,
        render_language: Language = DEFAULT_LANGUAGE,
    ) -> None:
        if len(account_settings_list) > 1:
            raise ValueError(
                "Only one Yuh account is supported per run, but "
                f"{len(account_settings_list)} are configured. Use a separate --config file "
                "with a single [brokers.yuh.accounts.*] section per account."
            )
        self.period_from = period_from
        self.period_to = period_to
        self.account_settings_list = account_settings_list
        self.identifier_map: Mapping[str, Mapping[str, Any]] = identifier_map or {}
        self.render_language = render_language
        self._depot_id: str = (
            account_settings_list[0].account_number if account_settings_list else "YUH"
        )

    def import_dir(self, directory: str) -> TaxStatement:
        """Discover and import all Yuh activity CSV files (and optional PDF statements) in *directory*."""
        csv_paths: List[str] = []
        pdf_paths: List[str] = []
        for entry in sorted(os.listdir(directory)):
            full_path = os.path.join(directory, entry)
            if not os.path.isfile(full_path):
                continue
            lower = entry.lower()
            if lower.endswith(".csv") and is_yuh_activity_csv(full_path):
                csv_paths.append(full_path)
            elif lower.endswith(".pdf"):
                pdf_paths.append(full_path)
        if not csv_paths:
            raise FileNotFoundError(f"No Yuh activity CSV files found in {directory}")
        return self.import_files([*csv_paths, *pdf_paths])

    def _discover_pdf_statements(
        self, pdf_files: Sequence[str]
    ) -> Tuple[
        Optional[YuhAccountStatement], Optional[YuhWithholdingStatement], List[CriticalWarning]
    ]:
        """Find matching Yuh account and withholding-tax PDF statements for the tax period."""
        account_stmt: Optional[YuhAccountStatement] = None
        withholding_stmt: Optional[YuhWithholdingStatement] = None
        mismatched_account_pdfs: List[YuhAccountStatement] = []
        mismatched_withholding_pdfs: List[YuhWithholdingStatement] = []
        warnings: List[CriticalWarning] = []

        for pdf_path in pdf_files:
            filename = os.path.basename(pdf_path)
            acc = parse_yuh_account_statement_pdf(pdf_path)
            if acc is not None:
                if acc.period_to == self.period_to:
                    if account_stmt is None or (
                        acc.period_from == self.period_from
                        and account_stmt.period_from != self.period_from
                    ):
                        account_stmt = acc
                else:
                    mismatched_account_pdfs.append(acc)
                continue

            wh = parse_yuh_withholding_statement_pdf(pdf_path)
            if wh is not None:
                if wh.period_from == self.period_from and wh.period_to == self.period_to:
                    if withholding_stmt is None:
                        withholding_stmt = wh
                else:
                    mismatched_withholding_pdfs.append(wh)
                continue

            msg = (
                f"PDF file '{filename}' could not be recognized as an English Yuh account or "
                "withholding-tax statement and was ignored. If this is a Yuh statement exported "
                "in DE/FR/IT, re-export it with the app language set to English."
            )
            logger.warning(msg)
            warnings.append(
                CriticalWarning(
                    category=CriticalWarningCategory.OTHER,
                    message=msg,
                    source=_IMPORTER_SOURCE,
                    identifier=filename,
                )
            )

        if account_stmt is None:
            for acc in mismatched_account_pdfs:
                warnings.append(
                    CriticalWarning(
                        category=CriticalWarningCategory.OTHER,
                        message=(
                            f"Yuh account statement PDF '{acc.source_file}' covers period "
                            f"{acc.period_from} to {acc.period_to}, which does not end on "
                            f"{self.period_to}, so it was not used for closing balances."
                        ),
                        source=_IMPORTER_SOURCE,
                        identifier=acc.source_file,
                    )
                )

        if withholding_stmt is None:
            for wh in mismatched_withholding_pdfs:
                warnings.append(
                    CriticalWarning(
                        category=CriticalWarningCategory.OTHER,
                        message=(
                            f"Yuh withholding-tax PDF '{wh.source_file}' covers period "
                            f"{wh.period_from} to {wh.period_to}, which does not match "
                            f"{self.period_from} to {self.period_to}, so it was not used."
                        ),
                        source=_IMPORTER_SOURCE,
                        identifier=wh.source_file,
                    )
                )

        return account_stmt, withholding_stmt, warnings

    def import_files(self, files: Sequence[str]) -> TaxStatement:
        """Import explicit Yuh activity CSV (and optional PDF statement) file path(s)."""
        csv_files = [f for f in files if not f.lower().endswith(".pdf")]
        pdf_files = [f for f in files if f.lower().endswith(".pdf")]

        pdf_account, pdf_withholding, pdf_warnings = self._discover_pdf_statements(pdf_files)
        raw_depot_id = self._depot_id
        if raw_depot_id == "YUH":
            pdf_client = (pdf_account.client_number if pdf_account else None) or (
                pdf_withholding.client_number if pdf_withholding else None
            )
            if pdf_client:
                raw_depot_id = pdf_client
        depot_id = raw_depot_id[:32]
        client_number = raw_depot_id[:40]

        settings = self.account_settings_list[0] if self.account_settings_list else None

        rows = load_yuh_activity_files(csv_files)

        product_to_symbol = self._build_product_symbol_map(rows)
        name_registry = SecurityNameRegistry()
        positions: Dict[SecurityPosition, SecurityPositionData] = defaultdict(
            lambda: SecurityPositionData({"stocks": [], "payments": []})
        )
        has_period_mutations: Set[SecurityPosition] = set()
        has_period_payments: Set[SecurityPosition] = set()
        position_currencies: Dict[SecurityPosition, str] = {}
        position_names: Dict[SecurityPosition, str] = {}
        cash_payments: Dict[str, List[BankAccountPayment]] = defaultdict(list)
        unmapped_rewards: Dict[str, Decimal] = defaultdict(Decimal)
        critical_warnings: List[CriticalWarning] = list(pdf_warnings)

        # Process rows chronologically up to period_to so future-period events
        # never contaminate period-end balances or inject inactive securities.
        period_and_prior_rows = [
            r
            for r in rows
            if r.date <= self.period_to
            and r.activity_type != YuhActivityType.INVEST_ORDER_CANCELLED
        ]

        for row in period_and_prior_rows:
            in_period = self.period_from <= row.date <= self.period_to

            if row.activity_type == YuhActivityType.INVEST_ORDER_EXECUTED:
                self._process_trade(
                    row=row,
                    in_period=in_period,
                    depot_id=depot_id,
                    positions=positions,
                    name_registry=name_registry,
                    has_period_mutations=has_period_mutations,
                    position_currencies=position_currencies,
                    position_names=position_names,
                )

            elif row.activity_type == YuhActivityType.SECURITIES_TRANSACTION_OTHER:
                self._process_corporate_action(
                    row=row,
                    in_period=in_period,
                    depot_id=depot_id,
                    product_to_symbol=product_to_symbol,
                    positions=positions,
                    name_registry=name_registry,
                    has_period_mutations=has_period_mutations,
                    position_currencies=position_currencies,
                    position_names=position_names,
                )

            elif row.activity_type == YuhActivityType.CASH_TRANSACTION_RELATED_OTHER:
                self._process_related_cash(
                    row=row,
                    in_period=in_period,
                    depot_id=depot_id,
                    product_to_symbol=product_to_symbol,
                    positions=positions,
                    name_registry=name_registry,
                    has_period_payments=has_period_payments,
                    position_currencies=position_currencies,
                    position_names=position_names,
                )

            elif row.activity_type == YuhActivityType.CASH_TRANSACTION_OTHER:
                if in_period:
                    if (
                        row.activity_name.lower() == "interest on deposits"
                        and row.credit is not None
                        and row.credit_currency
                    ):
                        gross_interest = row.credit + row.fees_commission
                        wht_claim = (
                            row.fees_commission
                            if row.fees_commission > 0 and row.credit_currency == "CHF"
                            else None
                        )
                        cash_payments[row.credit_currency].append(
                            BankAccountPayment(
                                paymentDate=row.date,
                                name=get_text("credit_interest", self.render_language),
                                amountCurrency=row.credit_currency,
                                amount=gross_interest,
                                withHoldingTaxClaim=wht_claim,
                            )
                        )
                    elif row.credit is not None and row.credit > 0:
                        critical_warnings.append(
                            CriticalWarning(
                                category=CriticalWarningCategory.OTHER,
                                message=(
                                    f"Unclassified CASH_TRANSACTION_OTHER credit of {row.credit} "
                                    f"{row.credit_currency} ({row.activity_name!r} on {row.date}) "
                                    "was included in the cash balance but not classified as "
                                    "taxable interest. Verify manually (especially if the CSV "
                                    "was exported in a non-English language)."
                                ),
                                source=_IMPORTER_SOURCE,
                            )
                        )

            elif row.activity_type == YuhActivityType.REWARD_RECEIVED:
                self._process_reward(
                    row=row,
                    in_period=in_period,
                    depot_id=depot_id,
                    positions=positions,
                    name_registry=name_registry,
                    has_period_mutations=has_period_mutations,
                    position_currencies=position_currencies,
                    position_names=position_names,
                    unmapped_rewards=unmapped_rewards,
                )

        # When an authoritative Yuh withholding-tax PDF covers the exact tax period,
        # replace CSV-derived payments so tax dates and WHT (excluding ADR fees) match.
        if pdf_withholding is not None:
            isin_to_pos: Dict[str, SecurityPosition] = {
                str(pos.isin): pos for pos in positions if pos.isin
            }
            for data in positions.values():
                data["payments"] = []
            has_period_payments.clear()

            for entry in pdf_withholding.entries:
                if entry.event == "CGT.DISTRIB":
                    continue
                sec_pos = isin_to_pos.get(entry.isin)
                if sec_pos is None:
                    symbol = _synthesize_symbol(entry.security_name)
                    sec_pos = self._make_sec_pos(
                        symbol,
                        entry.security_name,
                        depot_id=depot_id,
                        isin_override=ISINType(entry.isin),
                    )
                    isin_to_pos[entry.isin] = sec_pos
                    name_registry.update(sec_pos, entry.security_name[:_MAX_SECURITY_NAME_LEN], 0)
                    position_names.setdefault(sec_pos, entry.security_name)

                if entry.is_chf:
                    currency = "CHF"
                    gross_raw = entry.gross_chf
                    wht_raw = entry.wht_chf
                else:
                    known_fx_ccy = entry.original_currency or position_currencies.get(sec_pos)
                    if known_fx_ccy and known_fx_ccy != "CHF":
                        currency = known_fx_ccy
                        gross_raw = entry.gross_orig
                        wht_raw = entry.wht_orig
                    else:
                        currency = "CHF"
                        gross_raw = entry.gross_chf
                        wht_raw = entry.wht_chf

                position_currencies.setdefault(sec_pos, currency)
                gross_amount = _round_cash_delta(currency, gross_raw)
                wht_amount = _round_cash_delta(currency, wht_raw)
                description = position_names.get(sec_pos, entry.security_name)[
                    :_MAX_SECURITY_NAME_LEN
                ]
                has_period_payments.add(sec_pos)
                positions[sec_pos]["payments"].append(
                    build_security_payment(
                        payment_date=entry.payment_date,
                        description=description,
                        currency=currency,
                        amount=gross_amount,
                        broker_label="Dividend",
                    )
                )
                if wht_amount > 0:
                    positions[sec_pos]["payments"].append(
                        build_security_payment(
                            payment_date=entry.payment_date,
                            description=description,
                            currency=currency,
                            amount=-wht_amount,
                            broker_label="Dividend Tax",
                            is_withholding=True,
                        )
                    )

                if entry.gross_orig > 0 and entry.add_ded_orig / entry.gross_orig >= Decimal(
                    "0.10"
                ):
                    if not entry.is_chf and currency == "CHF":
                        ded_desc = f"{entry.add_ded_chf} CHF"
                    else:
                        ded_desc = f"{entry.add_ded_orig} {currency} ({entry.add_ded_chf} CHF)"
                    critical_warnings.append(
                        CriticalWarning(
                            category=CriticalWarningCategory.OTHER,
                            message=(
                                f"Yuh withholding statement reported additional deductions of "
                                f"{ded_desc} for {entry.security_name} ({entry.isin}) on "
                                f"{entry.payment_date}. These deductions are not claimed "
                                "automatically; verify whether they represent recoverable US "
                                "tax retention (e.g. Form R-US 164) or fees."
                            ),
                            source=_IMPORTER_SOURCE,
                            identifier=entry.isin,
                            payment_date=entry.payment_date,
                        )
                    )

        # Ensure running share counts never go negative when history starts mid-stream.
        for sec_pos, data in positions.items():
            stocks = sorted(data["stocks"], key=lambda s: (s.referenceDate, s.mutation))
            running = Decimal("0")
            min_running = Decimal("0")
            for stock in stocks:
                if stock.mutation:
                    running += stock.quantity
                    if running < min_running:
                        min_running = running
            if min_running < 0 and stocks:
                earliest = stocks[0]
                inferred_qty = -min_running
                data["stocks"].append(
                    SecurityStock(
                        referenceDate=earliest.referenceDate,
                        mutation=False,
                        quantity=inferred_qty,
                        balanceCurrency=earliest.balanceCurrency,
                        quotationType="PIECE",
                        name="Inferred opening balance",
                    )
                )
                critical_warnings.append(
                    CriticalWarning(
                        category=CriticalWarningCategory.OTHER,
                        message=(
                            f"Inferred opening balance of {inferred_qty} for {sec_pos.symbol} "
                            f"on {earliest.referenceDate} because earlier acquisitions are missing "
                            "from the exported Yuh CSV files."
                        ),
                        source=_IMPORTER_SOURCE,
                        identifier=sec_pos.symbol,
                    )
                )

        # Reconstruct closing cash balances per currency wallet up to period_to.
        cash_balances, shortfall_adjustments = self._reconstruct_cash_balances(
            period_and_prior_rows
        )

        # Apply authoritative closing balances from Yuh account statement PDF when present.
        if pdf_account is not None:
            for ccy in list(cash_balances.keys()):
                if ccy not in pdf_account.closing_balances:
                    cash_balances[ccy] = Decimal("0") if ccy == "JPY" else Decimal("0.00")
            for ccy, balance in pdf_account.closing_balances.items():
                cash_balances[ccy] = balance

        configured_closing = (
            {k.upper(): v for k, v in settings.closing_balances.items()} if settings else {}
        )
        for ccy, balance in configured_closing.items():
            cash_balances[ccy] = balance

        for ccy in cash_payments:
            cash_balances.setdefault(ccy, Decimal("0"))

        if pdf_account is None and any(ccy not in configured_closing for ccy in cash_balances):
            adjusted_parts = [
                f"{ccy} +{amt}"
                for ccy, amt in sorted(shortfall_adjustments.items())
                if amt > Decimal("0.05")
            ]
            msg = (
                "Yuh cash balances were reconstructed from the activity CSV files because Yuh "
                "exports do not include balance snapshots. Please verify the closing cash balances "
                "against your year-end Yuh statement (or set closing_balances under "
                "[brokers.yuh.accounts.*] in config.toml)."
            )
            if adjusted_parts:
                msg += (
                    " Non-margin floor adjustments applied where historical debits exceeded "
                    f"tracked cash: {', '.join(adjusted_parts)}."
                )
            critical_warnings.append(
                CriticalWarning(
                    category=CriticalWarningCategory.OTHER,
                    message=msg,
                    source=_IMPORTER_SOURCE,
                )
            )

        for asset, qty in sorted(unmapped_rewards.items()):
            if qty != 0:
                critical_warnings.append(
                    CriticalWarning(
                        category=CriticalWarningCategory.OTHER,
                        message=(
                            f"Yuh reward token {asset} has a closing balance of {qty} on "
                            f"{self.period_to} but is not listed as a security because it has no "
                            "ISIN/Valor mapping. Check its CHF tax value in the Yuh app and "
                            "declare it separately as crypto/movable assets if required."
                        ),
                        source=_IMPORTER_SOURCE,
                        identifier=asset,
                    )
                )

        # Build the TaxStatement scaffold.
        statement = TaxStatement(
            minorVersion=22,
            periodFrom=self.period_from,
            periodTo=self.period_to,
            taxPeriod=self.period_to.year,
            listOfSecurities=None,
            listOfBankAccounts=None,
        )
        statement.institution = Institution(name="Yuh")

        if settings:
            first_name, last_name = resolve_first_last_name(full_name=settings.full_name)
            canton = parse_swiss_canton(settings.canton)
            if canton:
                statement.canton = canton
            client_obj = build_client(
                client_number=client_number,
                first_name=first_name,
                last_name=last_name,
            )
            if client_obj is not None:
                statement.client = [client_obj]

        def _hints_for(sec_pos: SecurityPosition) -> PositionHints:
            product_name = position_names.get(sec_pos, sec_pos.description or sec_pos.symbol)
            lowered = product_name.lower()
            currency = position_currencies.get(sec_pos, "CHF")
            is_active_in_period = sec_pos in has_period_mutations or sec_pos in has_period_payments
            if sec_pos.isin:
                country = str(sec_pos.isin)[:2].upper()
            else:
                country = _CURRENCY_TO_COUNTRY.get(currency, "CH")
            is_rights = "rights" in lowered or "corporate action" in lowered
            return PositionHints(
                security_category=_infer_category(product_name),
                country=country,
                is_rights_issue=is_rights,
                skip_if_zero=not is_active_in_period,
            )

        augment_list_of_securities(
            statement,
            positions,
            name_registry=name_registry,
            hints_for=_hints_for,
            strict_consistency=False,
            assume_zero_if_no_balances=True,
        )

        cash_entries = [
            CashAccountEntry(
                account_id=depot_id,
                currency=currency,
                closing_balance=balance,
                payments=cash_payments.get(currency, []),
                country="CH",
                name=f"{depot_id} {currency}"[:40],
                number=f"{depot_id}-{currency}"[:32],
            )
            for currency, balance in sorted(cash_balances.items())
        ]
        augment_list_of_bank_accounts(statement, cash_entries)

        pdf_iban = (pdf_account.iban if pdf_account and pdf_account.iban else None) or (
            pdf_withholding.iban if pdf_withholding and pdf_withholding.iban else None
        )
        if pdf_iban and statement.listOfBankAccounts:
            for acct in statement.listOfBankAccounts.bankAccount:
                acct.iban = pdf_iban

        statement.critical_warnings.extend(critical_warnings)
        return statement

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_product_symbol_map(rows: Sequence[YuhRow]) -> Dict[str, str]:
        mapping: Dict[str, str] = {}
        for row in rows:
            if row.activity_type != YuhActivityType.INVEST_ORDER_EXECUTED or not row.asset:
                continue
            match = _TRADE_NAME_RE.match(row.activity_name)
            if match:
                product_name = match.group(2).strip()
                mapping[product_name.lower()] = row.asset.strip()
        return mapping

    def _lookup_identifiers(
        self, symbol: str, product_name: str
    ) -> Tuple[Optional[ISINType], Optional[ValorNumber]]:
        entry = self.identifier_map.get(symbol) or self.identifier_map.get(product_name)
        if not entry:
            return None, None
        isin = _valid_isin(entry.get("isin"))
        raw_valor = entry.get("valor")
        valor: Optional[ValorNumber] = None
        if raw_valor is not None and raw_valor != "":
            valor = ValorNumber(int(raw_valor))
        return isin, valor

    def _make_sec_pos(
        self,
        symbol: str,
        product_name: str,
        depot_id: Optional[str] = None,
        isin_override: Optional[ISINType] = None,
    ) -> SecurityPosition:
        clean_symbol = symbol.strip().replace(" ", "_")
        isin, valor = self._lookup_identifiers(clean_symbol, product_name)
        if isin is None and isin_override is not None:
            isin = isin_override
        return SecurityPosition(
            depot=depot_id or self._depot_id,
            isin=isin,
            valor=valor,
            symbol=clean_symbol,
            description=product_name[:_MAX_SECURITY_NAME_LEN],
        )

    def _process_trade(
        self,
        *,
        row: YuhRow,
        in_period: bool,
        depot_id: str,
        positions: Dict[SecurityPosition, SecurityPositionData],
        name_registry: SecurityNameRegistry,
        has_period_mutations: Set[SecurityPosition],
        position_currencies: Dict[SecurityPosition, str],
        position_names: Dict[SecurityPosition, str],
    ) -> None:
        match = _TRADE_NAME_RE.match(row.activity_name)
        product_name = match.group(2).strip() if match else row.asset
        symbol = row.asset or _synthesize_symbol(product_name)
        if row.quantity is not None:
            qty = row.quantity
        elif match:
            qty = Decimal(match.group(1).replace(",", ""))
        else:
            raise ValueError(
                f"{row.source_file} row {row.row_num}: INVEST_ORDER_EXECUTED missing quantity."
            )

        if row.buy_sell == "SELL":
            signed_qty = -abs(qty)
            currency = row.credit_currency or row.debit_currency or "CHF"
            label = get_text("sell", self.render_language)
        elif row.buy_sell == "BUY":
            signed_qty = abs(qty)
            currency = row.debit_currency or row.credit_currency or "CHF"
            label = get_text("buy", self.render_language)
        else:
            raise ValueError(
                f"{row.source_file} row {row.row_num}: unexpected BUY/SELL value {row.buy_sell!r}."
            )

        sec_pos = self._make_sec_pos(symbol, product_name, depot_id=depot_id)
        name_registry.update(sec_pos, product_name[:_MAX_SECURITY_NAME_LEN], 8)
        position_currencies[sec_pos] = currency
        position_names[sec_pos] = product_name
        positions[sec_pos]["stocks"].append(
            SecurityStock(
                referenceDate=row.date,
                mutation=True,
                quantity=signed_qty,
                unitPrice=row.price_per_unit,
                balanceCurrency=currency,
                quotationType="PIECE",
                name=label,
            )
        )
        if in_period:
            has_period_mutations.add(sec_pos)

    def _process_corporate_action(
        self,
        *,
        row: YuhRow,
        in_period: bool,
        depot_id: str,
        product_to_symbol: Mapping[str, str],
        positions: Dict[SecurityPosition, SecurityPositionData],
        name_registry: SecurityNameRegistry,
        has_period_mutations: Set[SecurityPosition],
        position_currencies: Dict[SecurityPosition, str],
        position_names: Dict[SecurityPosition, str],
    ) -> None:
        match = _CORP_ACTION_RE.match(row.activity_name)
        if not match:
            raise ValueError(
                f"{row.source_file} row {row.row_num}: cannot parse corporate action "
                f"{row.activity_name!r}."
            )
        qty = Decimal(match.group(1).replace(",", ""))
        product_name = match.group(2).strip()
        symbol = (
            row.asset
            or product_to_symbol.get(product_name.lower())
            or _synthesize_symbol(product_name)
        )
        currency = row.credit_currency or row.debit_currency or "CHF"

        sec_pos = self._make_sec_pos(symbol, product_name, depot_id=depot_id)
        name_registry.update(sec_pos, product_name[:_MAX_SECURITY_NAME_LEN], 5)
        position_currencies.setdefault(sec_pos, currency)
        position_names.setdefault(sec_pos, product_name)
        positions[sec_pos]["stocks"].append(
            SecurityStock(
                referenceDate=row.date,
                mutation=True,
                quantity=qty,
                balanceCurrency=currency,
                quotationType="PIECE",
                name="Corporate Action",
            )
        )
        if in_period:
            has_period_mutations.add(sec_pos)

    def _process_related_cash(
        self,
        *,
        row: YuhRow,
        in_period: bool,
        depot_id: str,
        product_to_symbol: Mapping[str, str],
        positions: Dict[SecurityPosition, SecurityPositionData],
        name_registry: SecurityNameRegistry,
        has_period_payments: Set[SecurityPosition],
        position_currencies: Dict[SecurityPosition, str],
        position_names: Dict[SecurityPosition, str],
    ) -> None:
        match = _DIVIDEND_NAME_RE.match(row.activity_name)
        if not match:
            raise NotImplementedError(
                f"{row.source_file} row {row.row_num}: unrecognized "
                f"CASH_TRANSACTION_RELATED_OTHER {row.activity_name!r}."
            )

        product_name, kind = match.group(1).strip(), match.group(2)
        if kind == "Capital Gain":
            # Swiss KEP/capital-gain distributions are tax-free; Kursliste
            # omits capitalGain payments, so skip broker_payment to keep
            # reconciliation aligned while still crediting cash.
            return

        symbol = (
            row.asset
            or product_to_symbol.get(product_name.lower())
            or _synthesize_symbol(product_name)
        )
        currency = row.credit_currency or row.debit_currency or "CHF"
        net_amount = row.credit if row.credit is not None else Decimal("0")
        wht_amount = row.fees_commission
        gross_amount = net_amount + wht_amount

        sec_pos = self._make_sec_pos(symbol, product_name, depot_id=depot_id)
        name_registry.update(sec_pos, product_name[:_MAX_SECURITY_NAME_LEN], 0)
        position_currencies.setdefault(sec_pos, currency)
        position_names.setdefault(sec_pos, product_name)

        if in_period:
            has_period_payments.add(sec_pos)
            positions[sec_pos]["payments"].append(
                build_security_payment(
                    payment_date=row.date,
                    description=product_name[:_MAX_SECURITY_NAME_LEN],
                    currency=currency,
                    amount=gross_amount,
                    broker_label="Dividend",
                )
            )
            if wht_amount > 0:
                positions[sec_pos]["payments"].append(
                    build_security_payment(
                        payment_date=row.date,
                        description=product_name[:_MAX_SECURITY_NAME_LEN],
                        currency=currency,
                        amount=-wht_amount,
                        broker_label="Dividend Tax",
                        is_withholding=True,
                    )
                )

    def _process_reward(
        self,
        *,
        row: YuhRow,
        in_period: bool,
        depot_id: str,
        positions: Dict[SecurityPosition, SecurityPositionData],
        name_registry: SecurityNameRegistry,
        has_period_mutations: Set[SecurityPosition],
        position_currencies: Dict[SecurityPosition, str],
        position_names: Dict[SecurityPosition, str],
        unmapped_rewards: Dict[str, Decimal],
    ) -> None:
        if not row.asset or row.quantity is None:
            return
        asset = row.asset.strip()
        if asset in self.identifier_map:
            sec_pos = self._make_sec_pos(asset, asset, depot_id=depot_id)
            name_registry.update(sec_pos, asset[:_MAX_SECURITY_NAME_LEN], 1)
            position_currencies.setdefault(sec_pos, "CHF")
            position_names.setdefault(sec_pos, asset)
            positions[sec_pos]["stocks"].append(
                SecurityStock(
                    referenceDate=row.date,
                    mutation=True,
                    quantity=row.quantity,
                    balanceCurrency="CHF",
                    quotationType="PIECE",
                    name=row.activity_name[:_MAX_SECURITY_NAME_LEN] or "Reward",
                )
            )
            if in_period:
                has_period_mutations.add(sec_pos)
        else:
            unmapped_rewards[asset] += row.quantity

    @staticmethod
    def _reconstruct_cash_balances(
        rows: Sequence[YuhRow],
    ) -> Tuple[Dict[str, Decimal], Dict[str, Decimal]]:
        """Walk cash deltas up to ``period_to``, applying a non-margin post-settlement floor."""
        auto_credit_dates: Dict[str, List[date]] = defaultdict(list)
        for row in rows:
            if row.activity_type == YuhActivityType.BANK_AUTO_ORDER_EXECUTED:
                for ccy, delta in _normalize_autoexchange_legs(row):
                    if delta > 0:
                        auto_credit_dates[ccy].append(row.date)

        cash: Dict[str, Decimal] = defaultdict(Decimal)
        shortfall_adjustments: Dict[str, Decimal] = defaultdict(Decimal)

        for current_date, day_rows in groupby(rows, key=lambda r: r.date):
            for row in day_rows:
                for ccy, delta in _cash_legs_for_row(row):
                    cash[ccy] += delta

            settlement_window_end = current_date + timedelta(days=5)
            for ccy in list(cash.keys()):
                if cash[ccy] < 0:
                    has_upcoming_auto_fx = any(
                        current_date < fx_date <= settlement_window_end
                        for fx_date in auto_credit_dates.get(ccy, [])
                    )
                    if not has_upcoming_auto_fx:
                        shortfall_adjustments[ccy] += -cash[ccy]
                        cash[ccy] = Decimal("0")

        # Normalize -0.00 to clean 0 / 0.00
        cleaned_cash: Dict[str, Decimal] = {}
        for ccy, amount in cash.items():
            if amount == 0:
                cleaned_cash[ccy] = Decimal("0") if ccy == "JPY" else Decimal("0.00")
            else:
                cleaned_cash[ccy] = amount
        return cleaned_cash, dict(shortfall_adjustments)
