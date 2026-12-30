import os
import unittest
from unittest.mock import patch
from datetime import date, timedelta
from decimal import Decimal

from opensteuerauszug.importers.schwab.schwab_importer import (
    SchwabImporter,
    _get_configured_account_info,
    _pick_primary_client_number,
    _resolve_cash_account_identity,
    _resolve_security_depot_display_name,
    _schwab_security_display_name,
    next_business_day,
    settlement_date,
    split_unsettled_cash,
)
from opensteuerauszug.model.ech0196 import (
    SecurityPayment,
    SecurityStock,
)
from opensteuerauszug.model.position import CashPosition, SecurityPosition
from opensteuerauszug.config.models import SchwabAccountSettings


class TestGetConfiguredAccountInfo(unittest.TestCase):
    def test_awards_depot(self):
        acc_num, display_id = _get_configured_account_info(
            depot_short_id="XYZ123", account_settings_list=[], is_awards_depot=True
        )
        self.assertIsNone(acc_num)
        self.assertEqual(display_id, "Equity Awards XYZ123")

    def test_non_awards_unique_match(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH123456789",
                account_name_alias="main",
                broker_name="schwab",
                canton="ZH",
                full_name="Test User",
            )
        ]
        acc_num, display_id = _get_configured_account_info(
            depot_short_id="789", account_settings_list=settings, is_awards_depot=False
        )
        self.assertEqual(acc_num, "CH123456789")
        self.assertEqual(display_id, "CH123456789")

    def test_non_awards_no_match(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH123456789",
                account_name_alias="main",
                broker_name="schwab",
                canton="ZH",
                full_name="Test User",
            )
        ]
        acc_num, display_id = _get_configured_account_info(
            depot_short_id="000", account_settings_list=settings, is_awards_depot=False
        )
        self.assertIsNone(acc_num)
        self.assertEqual(display_id, "...000")

    def test_non_awards_multiple_matches_uses_first(self):
        settings = [
            SchwabAccountSettings(
                account_number="FR987654321",
                account_name_alias="secondary",
                broker_name="schwab",
                canton="ZH",
                full_name="Test User",
            ),
            SchwabAccountSettings(
                account_number="CH123454321",
                account_name_alias="primary",
                broker_name="schwab",
                canton="ZH",
                full_name="Test User",
            ),
        ]
        acc_num, display_id = _get_configured_account_info(
            depot_short_id="321", account_settings_list=settings, is_awards_depot=False
        )
        self.assertEqual(acc_num, "FR987654321")
        self.assertEqual(display_id, "FR987654321")

        # Check if a warning was logged
        with self.assertLogs(
            'opensteuerauszug.importers.schwab.schwab_importer', level='WARNING'
        ) as cm:
            _get_configured_account_info(
                depot_short_id="321", account_settings_list=settings, is_awards_depot=False
            )
            self.assertEqual(len(cm.output), 1)
            self.assertIn("Multiple configured Schwab accounts end with '...321'", cm.output[0])
            self.assertIn("'FR987654321' (alias: 'secondary')", cm.output[0])

    def test_non_awards_empty_settings(self):
        acc_num, display_id = _get_configured_account_info(
            depot_short_id="123", account_settings_list=[], is_awards_depot=False
        )
        self.assertIsNone(acc_num)
        self.assertEqual(display_id, "...123")

    # The case for non_awards_match_with_no_alias_in_setting is implicitly covered
    # by test_non_awards_unique_match, as account_name_alias is mandatory.
    # The warning message for multiple matches also correctly references the alias.


class TestSchwabImporterAccountResolution(unittest.TestCase):
    """Exercise the Schwab-specific display-name / client resolution helpers.

    These helpers back the ``DepotNumber`` / ``BankAccountName`` /
    ``BankAccountNumber`` / ``TaxStatement.client`` fields that the shared
    post-processing stage in ``importers.common.postprocess`` writes to the
    TaxStatement.  The shared stage itself is covered by tests in
    ``tests/importers/common/test_postprocess.py``; here we only verify
    Schwab's "awards" special case and the ``...<short_id>`` fallback.
    """

    def setUp(self):
        self.default_settings_args = {
            "broker_name": "schwab",
            "canton": "ZH",
            "full_name": "Test User",
        }

    # --- _resolve_cash_account_identity ---

    def test_cash_identity_unique_match(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH123-789",
                account_name_alias="main",
                **self.default_settings_args,
            )
        ]
        pos = CashPosition(depot="789", currentCy="USD", cash_account_id="cash789", type="cash")
        name, number = _resolve_cash_account_identity(pos, settings)
        self.assertEqual(name, "CH123-789")
        self.assertEqual(number, "CH123-789")

    def test_cash_identity_no_match_uses_currency_prefix(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH123-000",
                account_name_alias="other",
                **self.default_settings_args,
            )
        ]
        pos = CashPosition(depot="789", currentCy="USD", cash_account_id="cash789", type="cash")
        name, number = _resolve_cash_account_identity(pos, settings)
        self.assertEqual(name, "USD Account ...789")
        self.assertIsNone(number)

    def test_cash_identity_awards_ignores_settings(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH123-IGNORE",
                account_name_alias="main_ignore",
                **self.default_settings_args,
            )
        ]
        pos = CashPosition(
            depot="AWARDS",
            cash_account_id="AWARD123",
            currentCy="USD",
            type="cash",
        )
        name, number = _resolve_cash_account_identity(pos, settings)
        self.assertEqual(name, "Equity Awards AWARD123")
        self.assertIsNone(number)

    def test_cash_identity_empty_settings(self):
        pos = CashPosition(depot="789", currentCy="USD", cash_account_id="cash789", type="cash")
        name, number = _resolve_cash_account_identity(pos, [])
        self.assertEqual(name, "USD Account ...789")
        self.assertIsNone(number)

    def test_cash_identity_unsettled_suffix_truncates_to_40_chars(self):
        pos = CashPosition(
            depot="AWARDS",
            cash_account_id="VERYLONGAWARDACCOUNTIDENTIFIER",
            currentCy="USD",
            is_unsettled_balance=True,
            type="cash",
        )
        name, _ = _resolve_cash_account_identity(pos, [])
        self.assertLessEqual(len(name), 40)
        self.assertTrue(name.endswith(" (Unsettled)"))

    # --- _resolve_security_depot_display_name ---

    def test_security_depot_unique_match(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH999-123",
                account_name_alias="sec_main",
                **self.default_settings_args,
            )
        ]
        self.assertEqual(_resolve_security_depot_display_name("123", settings), "CH999-123")

    def test_security_depot_no_match_falls_back_to_dots(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH999-000",
                account_name_alias="sec_other",
                **self.default_settings_args,
            )
        ]
        self.assertEqual(_resolve_security_depot_display_name("123", settings), "...123")

    def test_security_depot_awards_stays_verbatim(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH999-IGNORE",
                account_name_alias="sec_ignore",
                **self.default_settings_args,
            )
        ]
        self.assertEqual(_resolve_security_depot_display_name("AWARDS", settings), "AWARDS")

    # --- _pick_primary_client_number ---

    def test_pick_primary_skips_awards(self):
        settings = [
            SchwabAccountSettings(
                account_number="AWARDS-NUM",
                account_name_alias="awards",
                **self.default_settings_args,
            ),
            SchwabAccountSettings(
                account_number="CH123-FIRST",
                account_name_alias="main",
                **self.default_settings_args,
            ),
            SchwabAccountSettings(
                account_number="CH456-SECOND",
                account_name_alias="secondary",
                **self.default_settings_args,
            ),
        ]
        self.assertEqual(_pick_primary_client_number(settings), "CH123-FIRST")

    def test_pick_primary_all_awards_returns_none(self):
        settings = [
            SchwabAccountSettings(
                account_number="AWARDS-NUM1",
                account_name_alias="awards",
                **self.default_settings_args,
            ),
            SchwabAccountSettings(
                account_number="AWARDS-NUM2",
                account_name_alias="awards",
                **self.default_settings_args,
            ),
        ]
        self.assertIsNone(_pick_primary_client_number(settings))

    def test_pick_primary_empty_settings_returns_none(self):
        self.assertIsNone(_pick_primary_client_number([]))

    def test_pick_primary_no_awards_returns_first(self):
        settings = [
            SchwabAccountSettings(
                account_number="CH123-MAIN",
                account_name_alias="main",
                **self.default_settings_args,
            ),
            SchwabAccountSettings(
                account_number="CH456-ALT",
                account_name_alias="alternative",
                **self.default_settings_args,
            ),
        ]
        self.assertEqual(_pick_primary_client_number(settings), "CH123-MAIN")


class TestSchwabImporterProcessing(unittest.TestCase):

    def test_security_display_name_description_plus_symbol(self):
        pos = SecurityPosition(
            depot="DEPOT1", symbol="MOCKSYM1", description="DESC1", type="security"
        )
        self.assertEqual(_schwab_security_display_name(pos), "DESC1 (MOCKSYM1)")

    def test_security_display_name_symbol_only(self):
        pos = SecurityPosition(depot="DEPOT1", symbol="MOCKSYM2", description=None, type="security")
        self.assertEqual(_schwab_security_display_name(pos), "MOCKSYM2")

    def test_transaction_with_multiple_stock_items_does_not_duplicate_payments(self):
        """
        Tests that if TransactionExtractor returns a single transaction with multiple
        SecurityStock items but a single list of SecurityPayment items, these payments
        are not duplicated in the final TaxStatement for the security.
        """
        # 1. Setup mock data
        test_depot_str = "DP1"
        test_symbol = "TESTETF"
        period_from_date = date(2023, 1, 1)
        period_to_date = date(2023, 12, 31)

        # Mock SecurityPosition
        mock_position = SecurityPosition(depot=test_depot_str, symbol=test_symbol, type="security")

        # Mock SecurityStock items (multiple)
        mock_stock_item_1_balance = SecurityStock(
            referenceDate=period_from_date,
            mutation=False,  # This is a balance
            balanceCurrency="CHF",
            quotationType="PIECE",
            quantity=Decimal('10'),
            name="Opening Balance Lot",
        )
        # This item from the transaction should represent a change or a different lot
        # If it's a different lot existing at the same time, the total starting balance would be sum.
        # For simplicity and consistency, let's make the second item a mutation.
        mock_stock_item_2_mutation = SecurityStock(
            referenceDate=period_from_date,  # Same day as balance, but mutation
            mutation=True,  # This is a mutation
            balanceCurrency="CHF",
            quotationType="PIECE",
            quantity=Decimal('20'),  # e.g., an acquisition of 20 more
            name="Acquired Lot on same day",
        )
        # TransactionExtractor returns a list of stocks related to the transaction.
        # Let's assume the transaction resulted in the acquisition.
        # The initial_stocks list for PositionReconciler will combine this with StatementExtractor's data.
        mock_transaction_stocks_list = [mock_stock_item_2_mutation]

        # Mock SecurityPayment items (a list of unique payments)
        # Ensure all required fields for SecurityPayment are present.
        # Required: paymentDate, quotationType, quantity, amountCurrency
        mock_payment_1 = SecurityPayment(
            name="Dividend Payment 1",
            paymentDate=date(2023, 6, 15),
            amountCurrency="CHF",
            quotationType="PIECE",
            quantity=Decimal('1'),  # Example quantity for payment
            amount=Decimal("50.00"),  # Optional, but good for testing
            grossRevenueB=Decimal("50.00"),  # Optional
        )
        mock_payment_2 = SecurityPayment(
            name="Interest Payment 1",
            paymentDate=date(2023, 7, 20),
            amountCurrency="CHF",
            quotationType="PIECE",
            quantity=Decimal('1'),  # Example
            amount=Decimal("25.00"),  # Optional
            grossRevenueB=Decimal("25.00"),  # Optional
        )
        mock_payments_list = [mock_payment_1, mock_payment_2]

        # Mock return value for TransactionExtractor.extract_transactions
        # (position, stocks, payments, depot, (start_date, end_date))
        mock_transaction_data = [
            (
                mock_position,
                mock_transaction_stocks_list,
                mock_payments_list,
                test_depot_str,
                (period_from_date, period_to_date),
            )
        ]

        # 2. Patch TransactionExtractor and depot_position_dates
        with patch(
            'opensteuerauszug.importers.schwab.schwab_importer.TransactionExtractor'
        ) as MockTransactionExtractor:
            mock_extractor_instance = MockTransactionExtractor.return_value
            mock_extractor_instance.extract_transactions.return_value = mock_transaction_data

            # Patch StatementExtractor.extract_positions to return a dummy statement for the same depot and date
            # This should be the starting balance before the transaction's effects.
            dummy_positions_pdf = [(mock_position, mock_stock_item_1_balance)]
            dummy_depot_pdf = test_depot_str
            dummy_open_date_pdf = period_from_date
            # Use a date that ensures this statement is considered for initial balance
            dummy_close_date_plus1_pdf = period_from_date
            with patch(
                'opensteuerauszug.importers.schwab.schwab_importer.StatementExtractor'
            ) as MockStatementExtractor:
                mock_statement_instance = MockStatementExtractor.return_value
                mock_statement_instance.extract_positions.return_value = (
                    dummy_positions_pdf,
                    dummy_open_date_pdf,
                    dummy_close_date_plus1_pdf,
                    dummy_depot_pdf,
                )

                # Provide a setting for DP1 to resolve correctly
                importer_settings = [
                    SchwabAccountSettings(
                        account_number="DP1",
                        account_name_alias="dp1_alias",
                        broker_name="schwab",
                        canton="ZH",
                        full_name="Test User",
                    )
                ]
                importer = SchwabImporter(
                    period_from=period_from_date,
                    period_to=period_to_date,
                    account_settings_list=importer_settings,
                )
                tax_statement = importer.import_files(['dummy.json', 'dummy.pdf'])

                # 4. Assertions
                self.assertIsNotNone(tax_statement)
                self.assertIsNotNone(
                    tax_statement.listOfSecurities, "listOfSecurities should not be None"
                )

                # Explicit if check to help linter with type narrowing
                if tax_statement.listOfSecurities is not None:
                    list_of_securities = tax_statement.listOfSecurities
                    self.assertEqual(len(list_of_securities.depot), 1, "Should be one depot")  # type: ignore

                    depot_data = list_of_securities.depot[0]  # type: ignore
                    self.assertIsNotNone(depot_data.depotNumber, "Depot number should not be None")
                    # DepotNumber is a str subclass, can be compared directly or cast to str
                    self.assertEqual(depot_data.depotNumber, test_depot_str)

                    self.assertEqual(
                        len(depot_data.security), 1, "Should be one security entry for TESTETF"
                    )

                    security_entry = depot_data.security[0]
                    self.assertEqual(security_entry.symbol, test_symbol)  # Test symbol is populated
                    self.assertEqual(
                        security_entry.securityName, test_symbol
                    )  # Assuming no description for this mock

                    # Key Assertion: Check the number of payments
                    self.assertIsNotNone(security_entry.payment, "Payments list should not be None")
                    self.assertEqual(
                        len(security_entry.payment),
                        len(mock_payments_list),
                        f"Expected {len(mock_payments_list)} payments, but got {len(security_entry.payment)}. Payments found: {security_entry.payment}",
                    )
                else:
                    # This else block should not be reached if the assertIsNotNone above works
                    self.fail("tax_statement.listOfSecurities was None after assertIsNotNone, which is unexpected.")  # type: ignore

    def test_statement_date_one_day_after_range_is_accepted(self):
        """
        Tests that a statement date exactly one day after the covered range is accepted.
        """
        test_depot_str = "DP2"
        test_symbol = "TESTETF2"
        period_from_date = date(2023, 1, 1)
        period_to_date = date(2023, 12, 31)
        covered_range_end = period_to_date
        statement_date = covered_range_end + timedelta(days=1)

        # Mock SecurityPosition
        mock_position = SecurityPosition(depot=test_depot_str, symbol=test_symbol, type="security")
        mock_stock_item = SecurityStock(
            referenceDate=period_from_date,
            mutation=False,
            balanceCurrency="CHF",
            quotationType="PIECE",
            quantity=Decimal('10'),
            name="Test Stock Lot",
        )
        mock_stocks_list = [mock_stock_item]
        mock_payments_list = []
        mock_transaction_data = [
            (
                mock_position,
                mock_stocks_list,
                mock_payments_list,
                test_depot_str,
                (period_from_date, period_to_date),
            )
        ]
        with patch(
            'opensteuerauszug.importers.schwab.schwab_importer.TransactionExtractor'
        ) as MockTransactionExtractor:
            mock_extractor_instance = MockTransactionExtractor.return_value
            mock_extractor_instance.extract_transactions.return_value = mock_transaction_data
            # Patch StatementExtractor.extract_positions to return a statement date one day after the range
            dummy_positions = [(mock_position, mock_stock_item)]
            dummy_depot = test_depot_str
            dummy_open_date = period_from_date
            dummy_close_date_plus1 = statement_date
            with patch(
                'opensteuerauszug.importers.schwab.schwab_importer.StatementExtractor'
            ) as MockStatementExtractor:
                mock_statement_instance = MockStatementExtractor.return_value
                mock_statement_instance.extract_positions.return_value = (
                    dummy_positions,
                    dummy_open_date,
                    dummy_close_date_plus1,
                    dummy_depot,
                )
                # Provide a setting for DP2 to resolve correctly, though this test isn't about the name itself
                importer_settings = [
                    SchwabAccountSettings(
                        account_number="DP2",
                        account_name_alias="dp2_alias",
                        broker_name="schwab",
                        canton="ZH",
                        full_name="Test User",
                    )
                ]
                importer = SchwabImporter(
                    period_from=period_from_date,
                    period_to=period_to_date,
                    account_settings_list=importer_settings,
                )
                # Should not raise
                tax_statement = importer.import_files(['dummy.json', 'dummy.pdf'])
                self.assertIsNotNone(tax_statement)

    def test_mutation_only_security_history_does_not_fail_initial_reconciliation(self):
        test_depot_str = "DP3"
        period_from_date = date(2025, 1, 1)
        period_to_date = date(2025, 12, 31)

        vt_pos = SecurityPosition(depot=test_depot_str, symbol="VT", type="security")
        vt_buy = SecurityStock(
            referenceDate=date(2025, 11, 19),
            mutation=True,
            balanceCurrency="USD",
            quotationType="PIECE",
            quantity=Decimal("10"),
            name="Buy",
        )
        vt_transfer_out = SecurityStock(
            referenceDate=date(2025, 12, 1),
            mutation=True,
            balanceCurrency="USD",
            quotationType="PIECE",
            quantity=Decimal("-10"),
            name="Transfer (Shares)",
        )
        mock_transaction_data = [
            (
                vt_pos,
                [vt_buy, vt_transfer_out],
                None,
                test_depot_str,
                (period_from_date, period_to_date),
            )
        ]

        # Provide at least one statement date in range for depot coverage validation,
        # without providing a VT balance snapshot.
        statement_pos = SecurityPosition(depot=test_depot_str, symbol="QQQ", type="security")
        statement_stock = SecurityStock(
            referenceDate=period_from_date,
            mutation=False,
            balanceCurrency="USD",
            quotationType="PIECE",
            quantity=Decimal("1"),
            name="Opening Balance",
        )
        statement_result = (
            [(statement_pos, statement_stock)],
            period_from_date,
            period_from_date,
            test_depot_str,
        )

        with patch(
            'opensteuerauszug.importers.schwab.schwab_importer.TransactionExtractor'
        ) as MockTransactionExtractor:
            mock_extractor_instance = MockTransactionExtractor.return_value
            mock_extractor_instance.extract_transactions.return_value = mock_transaction_data

            with patch(
                'opensteuerauszug.importers.schwab.schwab_importer.StatementExtractor'
            ) as MockStatementExtractor:
                mock_statement_instance = MockStatementExtractor.return_value
                mock_statement_instance.extract_positions.return_value = statement_result

                importer_settings = [
                    SchwabAccountSettings(
                        account_number="DP3",
                        account_name_alias="dp3_alias",
                        broker_name="schwab",
                        canton="ZH",
                        full_name="Test User",
                    )
                ]
                importer = SchwabImporter(
                    period_from=period_from_date,
                    period_to=period_to_date,
                    account_settings_list=importer_settings,
                    strict_consistency=True,
                )
                tax_statement = importer.import_files(['dummy.json', 'dummy.pdf'])

        self.assertIsNotNone(tax_statement)
        self.assertIsNotNone(tax_statement.listOfSecurities)
        assert tax_statement.listOfSecurities is not None

        vt_securities = [
            sec
            for depot in tax_statement.listOfSecurities.depot
            for sec in depot.security
            if sec.symbol == "VT"
        ]
        self.assertEqual(len(vt_securities), 1)
        vt_stock_quantities = [stock.quantity for stock in vt_securities[0].stock]
        self.assertIn(Decimal("-10"), vt_stock_quantities)


class TestNextBusinessDay(unittest.TestCase):
    """Unit tests for the next_business_day / settlement_date helpers."""

    def test_monday_to_tuesday(self):
        self.assertEqual(next_business_day(date(2025, 12, 29)), date(2025, 12, 30))  # Mon → Tue

    def test_friday_to_monday(self):
        self.assertEqual(next_business_day(date(2025, 12, 26)), date(2025, 12, 29))  # Fri → Mon

    def test_saturday_to_monday(self):
        self.assertEqual(next_business_day(date(2025, 12, 27)), date(2025, 12, 29))  # Sat → Mon

    def test_sunday_to_monday(self):
        self.assertEqual(next_business_day(date(2025, 12, 28)), date(2025, 12, 29))  # Sun → Mon

    def test_wednesday_before_new_years_skips_holiday(self):
        # Dec 31 2025 is a Wednesday; Jan 1 2026 is a NYSE holiday (New Year's Day)
        # so the next trading day is Jan 2 2026 (Friday)
        self.assertEqual(
            next_business_day(date(2025, 12, 31)), date(2026, 1, 2)
        )  # Wed → Fri (skip holiday)

    def test_christmas_eve_skips_christmas(self):
        # Dec 24 2025 is a Wednesday; Dec 25 is a NYSE holiday (Christmas)
        # so the next trading day is Dec 26 2025 (Friday)
        self.assertEqual(
            next_business_day(date(2025, 12, 24)), date(2025, 12, 26)
        )  # Wed → Fri (skip holiday)

    def test_day_before_thanksgiving_skips_holiday(self):
        # Thanksgiving 2025 is Nov 27 (Thursday); next trading day after Nov 26 is Nov 28 (Friday)
        self.assertEqual(
            next_business_day(date(2025, 11, 26)), date(2025, 11, 28)
        )  # Wed → Fri (skip holiday)

    def test_regular_trading_day_not_affected(self):
        # Jan 2 2025 is a regular Thursday trading day
        self.assertEqual(next_business_day(date(2025, 1, 2)), date(2025, 1, 3))  # Thu → Fri

    def test_settlement_date_aliases_next_business_day(self):
        d = date(2025, 12, 30)
        self.assertEqual(settlement_date(d), next_business_day(d))


class TestSplitUnsettledCash(unittest.TestCase):
    """Unit tests for split_unsettled_cash."""

    def _bal(self, d: str, qty: str) -> SecurityStock:
        return SecurityStock(
            referenceDate=date.fromisoformat(d),
            mutation=False,
            quantity=Decimal(qty),
            balanceCurrency="USD",
            quotationType="PIECE",
        )

    def _mut(self, d: str, qty: str, requires_settlement: bool = True) -> SecurityStock:
        """Create a trade cash mutation (requires_settlement=True by default)."""
        return SecurityStock(
            referenceDate=date.fromisoformat(d),
            mutation=True,
            quantity=Decimal(qty),
            balanceCurrency="USD",
            quotationType="PIECE",
            requires_settlement=requires_settlement,
        )

    def test_no_mutations(self):
        stocks = [self._bal("2025-01-01", "0"), self._bal("2026-01-01", "0")]
        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))
        self.assertEqual(len(settled), 2)
        self.assertEqual(len(unsettled), 0)

    def test_settled_trade_before_period_end(self):
        # Dec 29 (Mon) trade settles Dec 30 (Tue) ≤ Dec 31 → settled
        stocks = [
            self._bal("2025-01-01", "0"),
            self._mut("2025-12-29", "500"),
            self._bal("2026-01-01", "500"),
        ]
        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))
        self.assertEqual(len(unsettled), 0)
        self.assertEqual(len(settled), 3)

    def test_unsettled_trade_on_period_end_weekday(self):
        # Dec 31 2025 is a Wednesday; settlement is Jan 2 2026 (skip Jan 1 NYSE holiday) > Dec 31 → unsettled
        stocks = [
            self._bal("2025-01-01", "0"),
            self._mut("2025-12-31", "1000"),
            self._bal("2026-01-01", "0"),
        ]
        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))
        self.assertEqual(len(unsettled), 1)
        self.assertEqual(unsettled[0].quantity, Decimal("1000"))

    def test_future_trade_after_period_end_is_not_unsettled_for_period_end(self):
        # A Schwab export can include transactions after the requested tax year.
        # Those future trades must remain in the main cash timeline for backward
        # reconciliation from a later balance snapshot; they are not unsettled
        # cash at the previous year end.
        stocks = [self._bal("2026-05-12", "48712.34"), self._mut("2026-02-24", "48109.87")]
        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))
        self.assertEqual(unsettled, [])
        self.assertEqual(len(settled), 2)
        self.assertEqual(settled[1].referenceDate, date(2026, 2, 25))

    def test_split_mixed(self):
        stocks = [
            self._bal("2025-01-01", "0"),
            self._mut("2025-12-29", "500"),  # settles Dec 30 — settled
            self._mut("2025-12-31", "1000"),  # settles Jan 2 2026 (skip Jan 1 holiday) — unsettled
            self._bal("2026-01-01", "500"),
        ]
        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))
        self.assertEqual(len(settled), 3)  # opening bal + Dec29 mutation + closing bal
        self.assertEqual(len(unsettled), 1)  # Dec31 mutation
        self.assertEqual(unsettled[0].referenceDate, date(2025, 12, 31))

    def test_non_trade_mutation_never_unsettled(self):
        """A mutation without requires_settlement=True (e.g. dividend, interest) is
        always placed in the settled bucket even if it occurs on the last day."""
        dividend = self._mut("2025-12-31", "50", requires_settlement=False)
        stocks = [self._bal("2025-01-01", "0"), dividend, self._bal("2026-01-01", "50")]
        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))
        self.assertEqual(len(unsettled), 0)
        self.assertEqual(len(settled), 3)

    def test_balance_entries_always_settled(self):
        """Balance (non-mutation) entries always go to the settled bucket."""
        stocks = [self._bal("2025-12-31", "999")]
        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))
        self.assertEqual(len(settled), 1)
        self.assertEqual(len(unsettled), 0)

    def test_intra_period_checkpoint_shifts_date(self):
        """A trade on the last day of a quarterly period (Sep 30) settles Oct 1.
        The Oct 1 balance snapshot (Q3 close_date_plus1) does NOT yet include it,
        so split_unsettled_cash must shift the mutation's referenceDate to Oct 1
        (settlement date) so it appears AFTER the Oct 1 balance checkpoint in the
        reconciler's sorted sequence.  The trade is NOT put in the unsettled bucket."""
        # Q3 close: Oct 1 balance present; period ends Dec 31
        q3_close = self._bal("2025-10-01", "1000")  # Q3 settled balance (no T+1)
        q4_close = self._bal("2026-01-01", "1500")  # year-end balance (includes settlement)
        trade = self._mut("2025-09-30", "500")  # settles Oct 1 — intra-period unsettled
        stocks = [q3_close, trade, q4_close]

        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))

        self.assertEqual(
            len(unsettled), 0, "Intra-period unsettled trade must NOT go to separate account"
        )
        self.assertEqual(len(settled), 3)
        # The trade's referenceDate must have been shifted to the settlement date (Oct 1)
        mutations = [s for s in settled if s.mutation]
        self.assertEqual(len(mutations), 1)
        self.assertEqual(
            mutations[0].referenceDate,
            date(2025, 10, 1),
            "Trade referenceDate must be shifted to settlement date (Oct 1)",
        )

    def test_settled_trade_always_shifted_to_settlement_date(self):
        """ALL T+1 mutations are unconditionally re-dated to settlement_date.
        A Sep 29 trade settles Sep 30; even though Sep 30 < Oct 1 checkpoint,
        the referenceDate is still shifted to Sep 30 (cash moves on settlement day)."""
        q3_close = self._bal("2025-10-01", "1500")
        trade = self._mut("2025-09-29", "500")  # settles Sep 30
        stocks = [q3_close, trade]

        settled, unsettled = split_unsettled_cash(stocks, date(2025, 12, 31))

        self.assertEqual(len(unsettled), 0)
        mutations = [s for s in settled if s.mutation]
        self.assertEqual(
            mutations[0].referenceDate,
            date(2025, 9, 30),
            "referenceDate must be shifted to settlement date (Sep 30)",
        )


class TestUnsettledCashAccountGeneration(unittest.TestCase):
    """End-to-end tests for the unsettled cash account generation."""

    def _make_importer_with_mocks(self, mock_tx, mock_stmt, settings=None):
        """Helper that sets up the mock patching and returns the tax statement."""
        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)
        if settings is None:
            settings = [
                SchwabAccountSettings(
                    account_number="AWARDS",
                    account_name_alias="awards_alias",
                    broker_name="schwab",
                    canton="ZH",
                    full_name="Test User",
                )
            ]
        with patch(
            'opensteuerauszug.importers.schwab.schwab_importer.TransactionExtractor'
        ) as MockTX:
            MockTX.return_value.extract_transactions.return_value = mock_tx
            with patch(
                'opensteuerauszug.importers.schwab.schwab_importer.StatementExtractor'
            ) as MockStmt:
                MockStmt.return_value.extract_positions.return_value = mock_stmt
                importer = SchwabImporter(
                    period_from=period_from,
                    period_to=period_to,
                    account_settings_list=settings,
                    strict_consistency=True,
                )
                return importer.import_files(['dummy.json', 'dummy.pdf'])

    def test_unsettled_trade_creates_separate_account(self):
        """A trade on Dec 31 (settles Jan 1) should produce two accounts:
        one settled (PDF balance = $0) and one unsettled ($1000)."""
        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)
        depot = "AWARDS"
        cash_pos = CashPosition(depot=depot, currentCy="USD", cash_account_id="GOOG")

        opening = SecurityStock(
            referenceDate=period_from,
            mutation=False,
            quantity=Decimal("0"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )
        sale = SecurityStock(
            referenceDate=period_to,
            mutation=True,
            quantity=Decimal("1000"),
            balanceCurrency="USD",
            quotationType="PIECE",
            name="Sale proceeds",
            requires_settlement=True,
        )
        # PDF reports $0 because trade hasn't settled
        closing_pdf = SecurityStock(
            referenceDate=period_to + timedelta(days=1),
            mutation=False,
            quantity=Decimal("0"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )

        mock_tx = [(cash_pos, [sale], [], depot, (period_from, period_to))]
        mock_stmt = (
            [(cash_pos, opening), (cash_pos, closing_pdf)],
            period_from,
            period_to + timedelta(days=1),
            depot,
        )

        tax_stmt = self._make_importer_with_mocks(mock_tx, mock_stmt)
        accounts = tax_stmt.listOfBankAccounts.bankAccount

        self.assertEqual(len(accounts), 2, "Expected main + unsettled account")

        # Identify settled vs unsettled account by balance
        balances = {a.taxValue.balance for a in accounts if a.taxValue}
        self.assertIn(Decimal("0"), balances)  # settled (PDF) account
        self.assertIn(Decimal("1000"), balances)  # unsettled account

        # The unsettled account name should contain "(Unsettled)"
        names = [str(a.bankAccountName) for a in accounts]
        self.assertTrue(
            any("Unsettled" in n for n in names),
            f"Expected one name to contain 'Unsettled', got: {names}",
        )

    def test_fully_settled_trade_no_unsettled_account(self):
        """A trade on Dec 29 (settles Dec 30) should NOT produce an unsettled account."""
        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)
        depot = "AWARDS"
        cash_pos = CashPosition(depot=depot, currentCy="USD", cash_account_id="GOOG")

        opening = SecurityStock(
            referenceDate=period_from,
            mutation=False,
            quantity=Decimal("0"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )
        # Dec 29 is a Monday; settlement = Dec 30 ≤ Dec 31 → fully settled
        sale = SecurityStock(
            referenceDate=date(2025, 12, 29),
            mutation=True,
            quantity=Decimal("500"),
            balanceCurrency="USD",
            quotationType="PIECE",
            requires_settlement=True,
        )
        # PDF correctly shows $500 (trade settled by year-end)
        closing_pdf = SecurityStock(
            referenceDate=period_to + timedelta(days=1),
            mutation=False,
            quantity=Decimal("500"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )

        mock_tx = [(cash_pos, [sale], [], depot, (period_from, period_to))]
        mock_stmt = (
            [(cash_pos, opening), (cash_pos, closing_pdf)],
            period_from,
            period_to + timedelta(days=1),
            depot,
        )

        tax_stmt = self._make_importer_with_mocks(mock_tx, mock_stmt)
        accounts = tax_stmt.listOfBankAccounts.bankAccount

        self.assertEqual(len(accounts), 1, "Expected only the main account (no unsettled)")
        self.assertFalse(any("Unsettled" in str(a.bankAccountName) for a in accounts))

    def test_unsettled_account_name_for_awards(self):
        """The unsettled account for an awards position is named 'Equity Awards X (Unsettled)'."""
        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)
        depot = "AWARDS"
        cash_pos = CashPosition(depot=depot, currentCy="USD", cash_account_id="MSFT")

        opening = SecurityStock(
            referenceDate=period_from,
            mutation=False,
            quantity=Decimal("0"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )
        # Dec 31 trade (Wed) settles Jan 1 → unsettled
        sale = SecurityStock(
            referenceDate=date(2025, 12, 31),
            mutation=True,
            quantity=Decimal("200"),
            balanceCurrency="USD",
            quotationType="PIECE",
            requires_settlement=True,
        )
        closing_pdf = SecurityStock(
            referenceDate=period_to + timedelta(days=1),
            mutation=False,
            quantity=Decimal("0"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )

        mock_tx = [(cash_pos, [sale], [], depot, (period_from, period_to))]
        mock_stmt = (
            [(cash_pos, opening), (cash_pos, closing_pdf)],
            period_from,
            period_to + timedelta(days=1),
            depot,
        )

        tax_stmt = self._make_importer_with_mocks(mock_tx, mock_stmt)
        accounts = tax_stmt.listOfBankAccounts.bankAccount

        unsettled_names = [
            str(a.bankAccountName) for a in accounts if "Unsettled" in str(a.bankAccountName)
        ]
        self.assertEqual(len(unsettled_names), 1)
        self.assertIn("Equity Awards MSFT", unsettled_names[0])
        self.assertIn("Unsettled", unsettled_names[0])

    def test_multiple_unsettled_trades_merged_into_one_account(self):
        """Multiple unsettled trades at period end → one unsettled account with summed balance."""
        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)
        depot = "AWARDS"
        cash_pos = CashPosition(depot=depot, currentCy="USD", cash_account_id="GOOG")

        opening = SecurityStock(
            referenceDate=period_from,
            mutation=False,
            quantity=Decimal("0"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )
        # Two unsettled trades on Dec 31 (Wed → settles Jan 1)
        sale1 = SecurityStock(
            referenceDate=date(2025, 12, 31),
            mutation=True,
            quantity=Decimal("600"),
            balanceCurrency="USD",
            quotationType="PIECE",
            requires_settlement=True,
        )
        sale2 = SecurityStock(
            referenceDate=date(2025, 12, 31),
            mutation=True,
            quantity=Decimal("400"),
            balanceCurrency="USD",
            quotationType="PIECE",
            requires_settlement=True,
        )
        closing_pdf = SecurityStock(
            referenceDate=period_to + timedelta(days=1),
            mutation=False,
            quantity=Decimal("0"),
            balanceCurrency="USD",
            quotationType="PIECE",
        )

        mock_tx = [(cash_pos, [sale1, sale2], [], depot, (period_from, period_to))]
        mock_stmt = (
            [(cash_pos, opening), (cash_pos, closing_pdf)],
            period_from,
            period_to + timedelta(days=1),
            depot,
        )

        tax_stmt = self._make_importer_with_mocks(mock_tx, mock_stmt)
        accounts = tax_stmt.listOfBankAccounts.bankAccount

        self.assertEqual(len(accounts), 2)
        unsettled_accounts = [
            a for a in accounts if a.taxValue and a.taxValue.balance == Decimal("1000")
        ]
        self.assertEqual(
            len(unsettled_accounts), 1, "Both unsettled trades should sum to 1000 in one account"
        )


class TestSchwabImporterRealWorldRegressions(unittest.TestCase):
    """Anonymized regression tests for joint brokerage headers, closed positions, and reverse splits."""

    def test_closed_brokerage_position_inferred_zero_at_positions_csv_snapshot(self):
        """A brokerage security held at start/end of 2025 and fully sold in 2026 is absent
        from a Dec 2026 Positions CSV; the importer must infer 0 at the CSV date and walk
        backward cleanly under strict_consistency=True."""
        import json
        import tempfile

        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)

        tx_json = {
            "FromDate": "01/01/2025",
            "ToDate": "12/16/2026",
            "BrokerageTransactions": [
                {
                    "Date": "02/10/2026",
                    "Action": "Sell",
                    "Symbol": "HOLD",
                    "Description": "HOLDINGS CORP",
                    "Quantity": "170",
                    "Price": "$12.00",
                    "Fees & Comm": "",
                    "Amount": "$2,040.00",
                },
                {
                    "Date": "03/15/2025",
                    "Action": "Sell",
                    "Symbol": "HOLD",
                    "Description": "HOLDINGS CORP",
                    "Quantity": "30",
                    "Price": "$10.00",
                    "Fees & Comm": "",
                    "Amount": "$300.00",
                },
            ],
        }
        positions_csv = (
            '"Positions for account Joint Tenant ...432 as of 06:44 PM ET, 2026/12/16"\n'
            '\n'
            '"Symbol","Description","Qty (Quantity)","Price","Mkt Val (Market Value)","Asset Type"\n'
            '"OPEN","OPEN CORP","100","50.00","$5,000.00","Equity"\n'
            '"Cash & Cash Investments","--","--","--","$3,040.00","Cash and Money Market"\n'
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            p_json = os.path.join(tmpdir, "Joint_Tenant_XXX432_Transactions_20261216-180000.json")
            p_csv = os.path.join(tmpdir, "Joint Tenant-Positions-2026-12-16-180000.csv")
            with open(p_json, "w", encoding="utf-8") as f:
                json.dump(tx_json, f)
            with open(p_csv, "w", encoding="utf-8") as f:
                f.write(positions_csv)

            settings = [
                SchwabAccountSettings(
                    canton="ZH",
                    full_name="Alice Example & Bob Example",
                    account_number="9876-5432",
                    broker_name="schwab",
                    account_name_alias="joint_432",
                )
            ]
            importer = SchwabImporter(period_from, period_to, settings, strict_consistency=True)
            tax_stmt = importer.import_dir(tmpdir)

        depot = tax_stmt.listOfSecurities.depot[0]
        by_symbol = {s.symbol: s for s in depot.security}
        self.assertIn("HOLD", by_symbol)
        balances = {s.referenceDate: s.quantity for s in by_symbol["HOLD"].stock if not s.mutation}
        self.assertEqual(balances[date(2025, 1, 1)], Decimal("200"))
        self.assertEqual(balances[date(2026, 1, 1)], Decimal("170"))
        self.assertEqual(balances[date(2026, 12, 17)], Decimal("0"))

        # Cash also walks backward from $3,040 on 2026-12-16 across 2026 sale of $2,040 -> $1,000
        cash_acct = tax_stmt.listOfBankAccounts.bankAccount[0]
        self.assertEqual(cash_acct.taxValue.balance, Decimal("1000.00"))

    def test_post_period_reverse_split_backward_reconciliation(self):
        """A 2026 Reverse Split with CUSIP change reconciles backward cleanly to 2025-12-31."""
        import json
        import tempfile

        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)

        tx_json = {
            "FromDate": "01/01/2025",
            "ToDate": "12/16/2026",
            "BrokerageTransactions": [
                {
                    "Date": "08/14/2026",
                    "Action": "Reverse Split",
                    "Symbol": "ACME",
                    "Description": "ACME WIDGETS INC",
                    "Quantity": "10",
                    "Price": "",
                    "Fees & Comm": "",
                    "Amount": "",
                },
                {
                    "Date": "08/14/2026",
                    "Action": "Reverse Split",
                    "Symbol": "12345A109",
                    "Description": "ACME WIDGETS INC XXXREVERSE SPLIT EFF: 08/14/26",
                    "Quantity": "-300",
                    "Price": "",
                    "Fees & Comm": "",
                    "Amount": "",
                },
                {
                    "Date": "10/15/2025",
                    "Action": "Buy",
                    "Symbol": "ACME",
                    "Description": "ACME WIDGETS INC",
                    "Quantity": "300",
                    "Price": "$2.00",
                    "Fees & Comm": "",
                    "Amount": "-$600.00",
                },
            ],
        }
        positions_csv = (
            '"Positions for account Joint Tenant ...432 as of 06:44 PM ET, 2026/12/16"\n'
            '\n'
            '"Symbol","Description","Qty (Quantity)","Price","Mkt Val (Market Value)","Asset Type"\n'
            '"ACME","ACME WIDGETS INC","10","50.00","$500.00","Equity"\n'
            '"Cash & Cash Investments","--","--","--","$400.00","Cash and Money Market"\n'
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            p_json = os.path.join(tmpdir, "Joint_Tenant_XXX432_Transactions_20261216-180000.json")
            p_csv = os.path.join(tmpdir, "Joint Tenant-Positions-2026-12-16-180000.csv")
            with open(p_json, "w", encoding="utf-8") as f:
                json.dump(tx_json, f)
            with open(p_csv, "w", encoding="utf-8") as f:
                f.write(positions_csv)

            settings = [
                SchwabAccountSettings(
                    canton="ZH",
                    full_name="Alice Example",
                    account_number="9876-5432",
                    broker_name="schwab",
                    account_name_alias="joint_432",
                )
            ]
            importer = SchwabImporter(period_from, period_to, settings, strict_consistency=True)
            tax_stmt = importer.import_dir(tmpdir)

        depot = tax_stmt.listOfSecurities.depot[0]
        by_symbol = {s.symbol: s for s in depot.security}
        self.assertEqual(set(by_symbol.keys()), {"ACME"})
        balances = {s.referenceDate: s.quantity for s in by_symbol["ACME"].stock if not s.mutation}
        self.assertEqual(balances[date(2026, 1, 1)], Decimal("300"))
        self.assertEqual(balances[date(2026, 12, 17)], Decimal("10"))


class TestSchwabImporterOverlapValidation(unittest.TestCase):
    """Tests that overlapping Schwab JSON exports verify consistency instead of silently dropping data."""

    def _default_awards_settings(self):
        return [
            SchwabAccountSettings(
                canton="ZH",
                full_name="Alice Example",
                account_number="AWARDS",
                broker_name="schwab",
                account_name_alias="awards",
            )
        ]

    def test_conflicting_eac_json_exports_covering_same_date_range_raises_error(self):
        """Two separate EAC JSON exports for different stocks covering the same date range
        must raise ValueError rather than silently skipping the second file."""
        import json
        import tempfile

        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)

        eac_acme = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "03/15/2025",
                    "Action": "Deposit",
                    "Symbol": "ACME",
                    "Quantity": "25",
                    "Description": "RS",
                    "Amount": None,
                    "TransactionDetails": [],
                },
                {
                    "Date": "06/15/2025",
                    "Action": "Dividend",
                    "Symbol": "ACME",
                    "Quantity": None,
                    "Description": "Credit",
                    "Amount": "$10.00",
                    "TransactionDetails": [],
                },
                {
                    "Date": "06/15/2025",
                    "Action": "Tax Withholding",
                    "Symbol": "ACME",
                    "Quantity": None,
                    "Description": "Debit",
                    "Amount": "-$1.50",
                    "TransactionDetails": [],
                },
            ],
        }
        eac_beta = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "04/10/2025",
                    "Action": "Deposit",
                    "Symbol": "BETA",
                    "Quantity": "50",
                    "Description": "RS",
                    "Amount": None,
                    "TransactionDetails": [],
                },
                {
                    "Date": "09/10/2025",
                    "Action": "Journal",
                    "Symbol": "BETA",
                    "Quantity": "50",
                    "Description": "Share Transfer",
                    "Amount": None,
                    "TransactionDetails": [],
                },
            ],
        }
        fallback_csv = (
            "Depot,Date,Symbol,Quantity,Currency\n"
            "AWARDS ACME,2026-01-01,ACME,25,USD\n"
            "AWARDS ACME,2026-01-01,CASH,8.50,USD\n"
            "AWARDS BETA,2026-01-01,BETA,0,USD\n"
            "AWARDS BETA,2026-01-01,CASH,0,USD\n"
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            p_acme = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20251231000001.json")
            p_beta = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20251231000002.json")
            p_csv = os.path.join(tmpdir, "fallback.csv")
            with open(p_acme, "w", encoding="utf-8") as f:
                json.dump(eac_acme, f)
            with open(p_beta, "w", encoding="utf-8") as f:
                json.dump(eac_beta, f)
            with open(p_csv, "w", encoding="utf-8") as f:
                f.write(fallback_csv)

            importer = SchwabImporter(
                period_from, period_to, self._default_awards_settings(), strict_consistency=True
            )
            with self.assertRaises(ValueError) as ctx:
                importer.import_dir(tmpdir)

        msg = str(ctx.exception)
        self.assertIn("Depot AWARDS", msg)
        self.assertIn("conflicts with previously imported transactions", msg)
        self.assertIn("2025-01-01..2025-12-31", msg)
        self.assertIn("separate directory/run", msg)

    def test_conflicting_eac_json_exports_for_same_symbol_raises_error(self):
        """Two spouses' EAC exports for the same symbol with different vests raise ValueError."""
        import json
        import tempfile

        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)

        spouse1 = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "03/15/2025",
                    "Action": "Deposit",
                    "Symbol": "ACME",
                    "Quantity": "25",
                    "Description": "RS",
                    "Amount": None,
                    "TransactionDetails": [],
                }
            ],
        }
        spouse2 = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "05/20/2025",
                    "Action": "Deposit",
                    "Symbol": "ACME",
                    "Quantity": "40",
                    "Description": "RS",
                    "Amount": None,
                    "TransactionDetails": [],
                }
            ],
        }
        fallback_csv = "Depot,Date,Symbol,Quantity,Currency\nAWARDS ACME,2026-01-01,ACME,65,USD\n"

        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20251231000001.json")
            p2 = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20251231000002.json")
            p_csv = os.path.join(tmpdir, "fallback.csv")
            with open(p1, "w", encoding="utf-8") as f:
                json.dump(spouse1, f)
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(spouse2, f)
            with open(p_csv, "w", encoding="utf-8") as f:
                f.write(fallback_csv)

            importer = SchwabImporter(
                period_from, period_to, self._default_awards_settings(), strict_consistency=True
            )
            with self.assertRaises(ValueError) as ctx:
                importer.import_dir(tmpdir)

        self.assertIn("AWARDS-ACME", str(ctx.exception))

    def test_identical_overlapping_json_exports_deduplicated_cleanly(self):
        """Valid overlapping exports of the same account (including 3-way overlaps)
        deduplicate cleanly without errors or duplicate mutations."""
        import json
        import tempfile

        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)

        tx_q1 = {
            "Date": "03/15/2025",
            "Action": "Deposit",
            "Symbol": "ACME",
            "Quantity": "25",
            "Description": "RS",
            "Amount": None,
            "TransactionDetails": [],
        }
        tx_q2 = {
            "Date": "06/15/2025",
            "Action": "Deposit",
            "Symbol": "ACME",
            "Quantity": "10",
            "Description": "RS",
            "Amount": None,
            "TransactionDetails": [],
        }
        tx_q4 = {
            "Date": "10/15/2025",
            "Action": "Deposit",
            "Symbol": "ACME",
            "Quantity": "15",
            "Description": "RS",
            "Amount": None,
            "TransactionDetails": [],
        }

        file_h1 = {
            "FromDate": "01/01/2025",
            "ToDate": "08/31/2025",
            "Transactions": [tx_q1, tx_q2],
        }
        file_h2 = {
            "FromDate": "06/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [tx_q2, tx_q4],
        }
        file_full = {
            "FromDate": "01/01/2025",
            "ToDate": "12/31/2025",
            "Transactions": [tx_q4, tx_q1, tx_q2],  # reversed order still matches
        }
        fallback_csv = "Depot,Date,Symbol,Quantity,Currency\nAWARDS ACME,2026-01-01,ACME,50,USD\n"

        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20250831000001.json")
            p2 = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20251231000001.json")
            p3 = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20251231000002.json")
            p_csv = os.path.join(tmpdir, "fallback.csv")
            for path, payload in [(p1, file_h1), (p2, file_h2), (p3, file_full)]:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(payload, f)
            with open(p_csv, "w", encoding="utf-8") as f:
                f.write(fallback_csv)

            importer = SchwabImporter(
                period_from, period_to, self._default_awards_settings(), strict_consistency=True
            )
            tax_stmt = importer.import_dir(tmpdir)

        depot = tax_stmt.listOfSecurities.depot[0]
        acme = depot.security[0]
        mutations = sorted((s.referenceDate, s.quantity) for s in acme.stock if s.mutation)
        self.assertEqual(
            mutations,
            [
                (date(2025, 3, 15), Decimal("25")),
                (date(2025, 6, 15), Decimal("10")),
                (date(2025, 10, 15), Decimal("15")),
            ],
        )

    def test_boundary_day_missing_transaction_in_overlapping_export_raises_error(self):
        """If a second export includes a transaction on File 1's ToDate that was missing
        from File 1, overlap validation raises ValueError instead of silently dropping it."""
        import json
        import tempfile

        period_from = date(2025, 1, 1)
        period_to = date(2025, 12, 31)

        file_h1 = {
            "FromDate": "01/01/2025",
            "ToDate": "06/30/2025",
            "Transactions": [
                {
                    "Date": "03/15/2025",
                    "Action": "Deposit",
                    "Symbol": "ACME",
                    "Quantity": "25",
                    "Description": "RS",
                    "Amount": None,
                    "TransactionDetails": [],
                }
            ],
        }
        file_h2 = {
            "FromDate": "06/30/2025",
            "ToDate": "12/31/2025",
            "Transactions": [
                {
                    "Date": "06/30/2025",
                    "Action": "Deposit",
                    "Symbol": "ACME",
                    "Quantity": "10",
                    "Description": "RS",
                    "Amount": None,
                    "TransactionDetails": [],
                }
            ],
        }
        fallback_csv = "Depot,Date,Symbol,Quantity,Currency\nAWARDS ACME,2026-01-01,ACME,35,USD\n"

        with tempfile.TemporaryDirectory() as tmpdir:
            p1 = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20250630000001.json")
            p2 = os.path.join(tmpdir, "EquityAwardsCenter_Transactions_20251231000001.json")
            p_csv = os.path.join(tmpdir, "fallback.csv")
            with open(p1, "w", encoding="utf-8") as f:
                json.dump(file_h1, f)
            with open(p2, "w", encoding="utf-8") as f:
                json.dump(file_h2, f)
            with open(p_csv, "w", encoding="utf-8") as f:
                f.write(fallback_csv)

            importer = SchwabImporter(
                period_from, period_to, self._default_awards_settings(), strict_consistency=True
            )
            with self.assertRaises(ValueError) as ctx:
                importer.import_dir(tmpdir)

        self.assertIn("2025-06-30..2025-06-30", str(ctx.exception))


if __name__ == '__main__':
    unittest.main()
